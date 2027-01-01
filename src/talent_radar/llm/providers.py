"""Provider adapters behind the LLM client.

S3.1 implements Anthropic only. A second provider can be added later without changing
`complete_structured` / `complete_text`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

from pydantic import BaseModel, TypeAdapter

from talent_radar.config import ConfigError, Settings

DEFAULT_MAX_TOKENS = 4096
# What pipeline runs use. Thinking counts towards it, and fit assessments have used over 3,900.
PIPELINE_MAX_TOKENS = 8192

# Any other stop reason means the output is cut off, refused, or otherwise unusable.
_COMPLETE_STOP_REASONS = {"end_turn", "stop_sequence"}


@dataclass(frozen=True)
class TokenUsage:
    """`tokens_in` is all input, including the cache reads and writes broken out below."""

    tokens_in: int
    tokens_out: int
    cached_tokens: int = 0
    cache_write_tokens: int = 0


@dataclass(frozen=True)
class StructuredProviderResult:
    """Raw structured payload plus usage. `data` is validated by the client.

    `incomplete_reason` is set when the provider stopped before finishing its answer.
    """

    data: Any
    usage: TokenUsage
    raw_text: str | None = None
    incomplete_reason: str | None = None


@dataclass(frozen=True)
class TextProviderResult:
    text: str
    usage: TokenUsage
    incomplete_reason: str | None = None


class LLMProvider(Protocol):
    max_tokens: int  # output limit per call; the budget check assumes all of it is used

    def complete_structured(
        self, *, model: str, prompt: str, schema: type[BaseModel], system: str | None = None
    ) -> StructuredProviderResult:
        """Ask for output matching `schema` via native structured output.

        `system` is a prefix shared by many calls, cached where the provider supports it.
        """
        ...

    def complete_text(self, *, model: str, prompt: str) -> TextProviderResult:
        """Ask the provider for unconstrained text."""
        ...


class AnthropicProvider:
    """Anthropic Messages API using native JSON-schema structured output."""

    def __init__(
        self,
        *,
        api_key: str,
        client: Any | None = None,
        max_tokens: int = DEFAULT_MAX_TOKENS,
    ) -> None:
        if not api_key:
            raise ConfigError("LLM_API_KEY is required to call Anthropic.")
        self._api_key = api_key
        self.max_tokens = max_tokens
        if client is None:
            from anthropic import Anthropic

            client = Anthropic(api_key=api_key)
        self._client = client

    def complete_structured(
        self, *, model: str, prompt: str, schema: type[BaseModel], system: str | None = None
    ) -> StructuredProviderResult:
        cached_prefix: dict[str, Any] = {}
        if system:
            cached_prefix["system"] = [
                {"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}
            ]
        response = self._client.messages.create(
            model=model,
            max_tokens=self.max_tokens,
            messages=[{"role": "user", "content": prompt}],
            output_config={
                "format": {
                    "type": "json_schema",
                    "schema": json_schema_for_anthropic(schema),
                }
            },
            **cached_prefix,
        )
        raw_text = _first_text(response)
        return StructuredProviderResult(
            data=_json_or_text(raw_text),
            usage=_usage_from(response),
            raw_text=raw_text,
            incomplete_reason=self._incomplete_reason(response),
        )

    def complete_text(self, *, model: str, prompt: str) -> TextProviderResult:
        response = self._client.messages.create(
            model=model,
            max_tokens=self.max_tokens,
            messages=[{"role": "user", "content": prompt}],
        )
        return TextProviderResult(
            text=_first_text(response) or "",
            usage=_usage_from(response),
            incomplete_reason=self._incomplete_reason(response),
        )

    def _incomplete_reason(self, response: Any) -> str | None:
        """Why the response is unusable, or None if the model finished normally."""
        stop_reason = getattr(response, "stop_reason", None)
        if stop_reason is None or stop_reason in _COMPLETE_STOP_REASONS:
            return None
        if stop_reason == "max_tokens":
            return f"output was cut off at the {self.max_tokens}-token limit (max_tokens)"
        if stop_reason == "refusal":
            return "the model declined to answer (refusal)"
        return f"the model stopped early ({stop_reason})"


def json_schema_for_anthropic(schema: type[BaseModel]) -> dict[str, Any]:
    """JSON schema for `schema`, limited to the keywords Anthropic accepts.

    The SDK moves unsupported constraints (e.g. `ge` / `le`) into field descriptions. The
    client still enforces them when it validates the response.
    """
    from anthropic import transform_schema

    _reject_open_ended_objects(schema.model_json_schema(), schema.__name__)
    return transform_schema(schema)


def build_provider(settings: Settings, *, max_tokens: int = PIPELINE_MAX_TOKENS) -> LLMProvider:
    """Construct the provider named by `LLM_PROVIDER`. S3.1 supports Anthropic only."""
    if settings.llm_provider != "anthropic":
        raise ConfigError(
            f"LLM_PROVIDER={settings.llm_provider!r} is not implemented yet. "
            "S3.1 supports anthropic; set LLM_PROVIDER=anthropic."
        )
    if settings.llm_api_key is None:
        raise ConfigError("LLM_API_KEY is required to call the LLM. Set it in .env.")
    return AnthropicProvider(api_key=settings.llm_api_key.get_secret_value(), max_tokens=max_tokens)


def _usage_from(response: Any) -> TokenUsage:
    usage = getattr(response, "usage", None)
    if usage is None:
        return TokenUsage(tokens_in=0, tokens_out=0, cached_tokens=0)
    cached = int(getattr(usage, "cache_read_input_tokens", 0) or 0)
    cache_write = int(getattr(usage, "cache_creation_input_tokens", 0) or 0)
    # Anthropic's `input_tokens` excludes both cache reads and cache writes.
    tokens_in = int(getattr(usage, "input_tokens", 0) or 0) + cached + cache_write
    return TokenUsage(
        tokens_in=tokens_in,
        tokens_out=int(getattr(usage, "output_tokens", 0) or 0),
        cached_tokens=cached,
        cache_write_tokens=cache_write,
    )


def _first_text(response: Any) -> str | None:
    for block in getattr(response, "content", None) or []:
        if getattr(block, "type", None) == "text":
            text = getattr(block, "text", None)
            if isinstance(text, str):
                return text
    return None


def _json_or_text(raw_text: str | None) -> Any:
    if not raw_text:
        return None
    try:
        return TypeAdapter(dict[str, Any]).validate_json(raw_text)
    except Exception:
        return raw_text


def _reject_open_ended_objects(node: Any, schema_name: str) -> None:
    """Raise for `dict` fields, which Anthropic could only ever return as `{}`."""
    if isinstance(node, dict):
        is_open = node.get("additionalProperties") not in (None, False)
        if node.get("type") == "object" and is_open and not node.get("properties"):
            raise TypeError(
                f"{schema_name} has a dict field ({node.get('title', 'untitled')}), which "
                "structured output can't fill. Use a list of models with explicit keys instead."
            )
        for value in node.values():
            _reject_open_ended_objects(value, schema_name)
    elif isinstance(node, list):
        for item in node:
            _reject_open_ended_objects(item, schema_name)
