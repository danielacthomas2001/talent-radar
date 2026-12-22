"""LLM client: structured output, retry, logging, and secret handling."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import BaseModel, Field

from talent_radar.config import ConfigError, Settings, load_settings
from talent_radar.llm.call_log import MemoryCallLogger
from talent_radar.llm.client import LLMClient, LLMOutputError, build_llm_client
from talent_radar.llm.cost import load_price_table
from talent_radar.llm.providers import (
    AnthropicProvider,
    StructuredProviderResult,
    TextProviderResult,
    TokenUsage,
    build_provider,
    json_schema_for_anthropic,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
SECRET = "sk-test-secret-do-not-log"
USAGE = TokenUsage(tokens_in=1000, tokens_out=200)


class FitPreview(BaseModel):
    fit_score: int = Field(ge=0, le=100)
    decision: str


@dataclass
class ScriptedProvider:
    """Returns pre-written structured payloads, one per call."""

    structured: list[Any]
    text: str = "hello"
    prompts: list[str] = field(default_factory=list)
    models: list[str] = field(default_factory=list)

    def complete_structured(
        self, *, model: str, prompt: str, schema: type[BaseModel]
    ) -> StructuredProviderResult:
        self.prompts.append(prompt)
        self.models.append(model)
        payload = self.structured.pop(0)
        if isinstance(payload, Exception):
            raise payload
        return StructuredProviderResult(data=payload, usage=USAGE)

    def complete_text(self, *, model: str, prompt: str) -> TextProviderResult:
        self.prompts.append(prompt)
        self.models.append(model)
        return TextProviderResult(text=self.text, usage=USAGE)


def make_settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "database_url": "postgresql+psycopg://u:p@localhost:5432/db",
        "llm_model_default": "claude-haiku-5-5",
        "llm_model_assess": "claude-sonnet-5-6",
        "llm_api_key": SECRET,
        "project_root": REPO_ROOT,
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)  # type: ignore[arg-type]


def make_client(provider: ScriptedProvider, logger: MemoryCallLogger | None = None) -> LLMClient:
    return LLMClient(
        settings=make_settings(),
        provider=provider,
        call_logger=logger or MemoryCallLogger(),
        prices=load_price_table(REPO_ROOT / "config" / "llm_prices.yaml"),
        api_key=SECRET,
    )


def test_structured_success_returns_validated_model() -> None:
    log = MemoryCallLogger()
    provider = ScriptedProvider(structured=[{"fit_score": 81, "decision": "apply"}])
    client = make_client(provider, log)

    result = client.complete_structured(
        "score this", FitPreview, stage="assess", job_id=7, run_id=3
    )

    assert result == FitPreview(fit_score=81, decision="apply")
    assert provider.models == ["claude-sonnet-5-6"]
    assert len(log.records) == 1
    record = log.records[0]
    assert record.success is True
    assert record.stage == "assess"
    assert record.model == "claude-sonnet-5-6"
    assert record.tokens_in == 1000
    assert record.tokens_out == 200
    assert record.job_id == 7
    assert record.run_id == 3
    assert record.latency_ms >= 0
    assert record.cost_usd == Decimal("0.004000")  # sonnet: 1000*2 + 200*10 per million
    assert record.prompt_version is None


def test_one_bad_output_then_success_retries_with_validation_error() -> None:
    log = MemoryCallLogger()
    provider = ScriptedProvider(
        structured=[
            {"fit_score": "nope", "decision": "apply"},
            {"fit_score": 40, "decision": "maybe"},
        ]
    )
    client = make_client(provider, log)

    result = client.complete_structured("score this", FitPreview, stage="extract")

    assert result.fit_score == 40
    assert len(provider.prompts) == 2
    assert "failed validation" in provider.prompts[1]
    assert "fit_score" in provider.prompts[1]
    assert [record.success for record in log.records] == [False, True]
    assert all(record.tokens_in == 1000 and record.cost_usd > 0 for record in log.records)


def test_two_bad_outputs_raise_llm_output_error() -> None:
    log = MemoryCallLogger()
    provider = ScriptedProvider(
        structured=[
            {"fit_score": "nope"},
            {"decision": "apply"},
        ]
    )
    client = make_client(provider, log)

    with pytest.raises(LLMOutputError, match="failed validation twice"):
        client.complete_structured("score this", FitPreview, stage="assess")

    assert len(log.records) == 2
    assert all(record.success is False for record in log.records)
    assert all(record.error for record in log.records)


def test_complete_text_logs_usage() -> None:
    log = MemoryCallLogger()
    provider = ScriptedProvider(structured=[], text="plain answer")
    client = make_client(provider, log)

    assert client.complete_text("say hi", stage="extract") == "plain answer"
    assert log.records[0].success is True
    assert log.records[0].stage == "extract"
    assert log.records[0].model == "claude-haiku-5-5"


def test_provider_error_is_logged_and_reraised() -> None:
    log = MemoryCallLogger()
    provider = ScriptedProvider(structured=[RuntimeError(f"upstream failed {SECRET}")])
    client = make_client(provider, log)

    with pytest.raises(RuntimeError, match="upstream failed"):
        client.complete_structured("score this", FitPreview, stage="assess")

    assert len(log.records) == 1
    assert log.records[0].success is False
    assert SECRET not in (log.records[0].error or "")
    assert "[redacted]" in (log.records[0].error or "")


def test_api_key_is_never_logged(caplog: pytest.LogCaptureFixture) -> None:
    log = MemoryCallLogger()
    provider = ScriptedProvider(structured=[{"fit_score": 10, "decision": "skip"}])
    client = make_client(provider, log)

    with caplog.at_level(logging.INFO):
        client.complete_structured("score this", FitPreview, stage="assess")

    blob = caplog.text + " ".join(str(record) for record in log.records)
    assert SECRET not in blob
    assert SECRET not in repr(client)


def test_missing_api_key_is_a_clear_error() -> None:
    settings = make_settings(llm_api_key=None)
    with pytest.raises(ConfigError, match="LLM_API_KEY"):
        build_provider(settings)


def test_openai_provider_is_not_implemented_yet() -> None:
    settings = make_settings(llm_provider="openai")
    with pytest.raises(ConfigError, match="not implemented yet"):
        build_provider(settings)


def test_anthropic_schema_forbids_additional_properties() -> None:
    schema = json_schema_for_anthropic(FitPreview)
    assert schema["additionalProperties"] is False
    assert "fit_score" in schema["properties"]


class _FakeUsage:
    input_tokens = 11
    output_tokens = 4
    cache_read_input_tokens = 2


class _FakeText:
    type = "text"

    def __init__(self, text: str) -> None:
        self.text = text


class _FakeResponse:
    def __init__(self, text: str) -> None:
        self.content = [_FakeText(text)]
        self.usage = _FakeUsage()


class _FakeMessages:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def create(self, **kwargs: Any) -> _FakeResponse:
        self.calls.append(kwargs)
        if "output_config" in kwargs:
            return _FakeResponse('{"fit_score": 9, "decision": "skip"}')
        return _FakeResponse("ok")


class _FakeAnthropic:
    def __init__(self) -> None:
        self.messages = _FakeMessages()


def test_anthropic_provider_uses_native_json_schema() -> None:
    fake = _FakeAnthropic()
    provider = AnthropicProvider(api_key=SECRET, client=fake)

    result = provider.complete_structured(
        model="claude-haiku-5-5", prompt="score this", schema=FitPreview
    )

    assert result.data == {"fit_score": 9, "decision": "skip"}
    assert result.usage.tokens_in == 13
    assert result.usage.cached_tokens == 2
    call = fake.messages.calls[0]
    assert call["output_config"]["format"]["type"] == "json_schema"
    assert call["output_config"]["format"]["schema"]["additionalProperties"] is False
    assert "tools" not in call


def test_anthropic_schema_moves_numeric_limits_into_the_description() -> None:
    fit_score = json_schema_for_anthropic(FitPreview)["properties"]["fit_score"]

    assert "minimum" not in fit_score
    assert "maximum" not in fit_score
    assert "maximum: 100" in fit_score["description"]


def test_numeric_limits_are_still_enforced_on_the_response() -> None:
    provider = ScriptedProvider(structured=[{"fit_score": 101, "decision": "apply"}] * 2)

    with pytest.raises(LLMOutputError, match="less than or equal to 100"):
        make_client(provider).complete_structured("score this", FitPreview, stage="assess")


def test_anthropic_schema_rejects_dict_fields() -> None:
    class Resume(BaseModel):
        experience: dict[str, list[FitPreview]]

    with pytest.raises(TypeError, match="Resume has a dict field \\(Experience\\)"):
        json_schema_for_anthropic(Resume)


def make_anthropic_client(
    text: str | None, stop_reason: str, log: MemoryCallLogger
) -> tuple[LLMClient, list[dict[str, Any]]]:
    """A real `AnthropicProvider` whose SDK client always returns one canned response."""
    calls: list[dict[str, Any]] = []

    def create(**kwargs: Any) -> SimpleNamespace:
        calls.append(kwargs)
        return SimpleNamespace(
            content=[] if text is None else [SimpleNamespace(type="text", text=text)],
            stop_reason=stop_reason,
            usage=SimpleNamespace(input_tokens=100, output_tokens=4096),
        )

    sdk = SimpleNamespace(messages=SimpleNamespace(create=create))
    provider = AnthropicProvider(api_key=SECRET, client=sdk)
    return make_client(provider, log), calls  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("text", "stop_reason", "message"),
    [
        ('{"fit_score": 8', "max_tokens", "cut off at the 4096-token limit"),
        (None, "refusal", "declined to answer"),
        ("partial", "model_context_window_exceeded", "stopped early"),
    ],
)
@pytest.mark.parametrize("structured", [True, False])
def test_incomplete_response_fails_once_and_is_logged_with_its_cost(
    text: str | None, stop_reason: str, message: str, structured: bool
) -> None:
    log = MemoryCallLogger()
    client, calls = make_anthropic_client(text, stop_reason, log)

    with pytest.raises(LLMOutputError, match=message):
        if structured:
            client.complete_structured("score this", FitPreview, stage="assess")
        else:
            client.complete_text("say hi", stage="assess")

    assert len(calls) == 1
    assert len(log.records) == 1
    assert log.records[0].success is False
    assert log.records[0].tokens_out == 4096
    assert log.records[0].cost_usd > 0
    assert message in (log.records[0].error or "")


def test_end_turn_response_is_returned() -> None:
    client, _ = make_anthropic_client("done", "end_turn", MemoryCallLogger())
    assert client.complete_text("say hi", stage="assess") == "done"


def test_prompt_version_is_logged_on_every_attempt() -> None:
    log = MemoryCallLogger()
    provider = ScriptedProvider(
        structured=[
            {"fit_score": "nope"},
            {"fit_score": 40, "decision": "maybe"},
            RuntimeError("down"),
        ]
    )
    client = make_client(provider, log)

    client.complete_structured("p", FitPreview, stage="assess", prompt_version="assess_v2")
    with pytest.raises(RuntimeError):
        client.complete_structured("p", FitPreview, stage="assess", prompt_version="assess_v2")
    client.complete_text("p", stage="assess", prompt_version="assess_v2")

    assert [record.prompt_version for record in log.records] == ["assess_v2"] * 4


@pytest.mark.parametrize(
    "overrides", [{"llm_verify_provider": "openai"}, {"llm_verify_api_key": "sk-verify"}]
)
def test_separate_verify_provider_is_an_error_only_for_the_verify_stage(
    overrides: dict[str, object],
) -> None:
    log = MemoryCallLogger()
    provider = ScriptedProvider(structured=[])
    client = LLMClient(
        settings=make_settings(**overrides),
        provider=provider,
        call_logger=log,
        prices=load_price_table(REPO_ROOT / "config" / "llm_prices.yaml"),
    )

    with pytest.raises(ConfigError, match="LLM_VERIFY_PROVIDER"):
        client.complete_text("check this", stage="verify")
    assert provider.prompts == []

    assert client.complete_text("score this", stage="assess") == "hello"


@pytest.mark.live
def test_live_structured_output_with_numeric_limits() -> None:
    """Sends a schema with `ge` / `le` to the real API (one small, cheap call)."""
    settings = load_settings()
    if settings.llm_api_key is None:
        pytest.skip("needs LLM_API_KEY")
    settings = settings.model_copy(update={"llm_model_extract": "claude-haiku-5-5"})
    log = MemoryCallLogger()

    result = build_llm_client(settings, log).complete_structured(
        "Fit score 70, decision maybe. Return exactly these values.", FitPreview, stage="extract"
    )

    assert result.fit_score == 70
    assert log.records[-1].cost_usd > 0
