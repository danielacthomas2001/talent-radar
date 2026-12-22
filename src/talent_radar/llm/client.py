"""Logged LLM client used by every pipeline stage.

Callers pass a prompt and, for structured calls, a Pydantic schema. The client picks the
per-stage model, uses the provider's native structured output, retries once on validation
failure, and logs every attempt. Budget limits and prompt caching arrive in S3.4.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from typing import Any, TypeVar

from pydantic import BaseModel, ValidationError

from talent_radar.config import ConfigError, Settings, Stage
from talent_radar.llm.call_log import CallLogger, CallRecord
from talent_radar.llm.cost import ModelPrice, PriceTable, compute_cost, load_price_table
from talent_radar.llm.providers import LLMProvider, TokenUsage, build_provider

logger = logging.getLogger(__name__)

# Tests replace this via the `fake_llm` fixture. Production code leaves it unset.
_build_override: Callable[..., Any] | None = None

T = TypeVar("T", bound=BaseModel)

_RETRY_INSTRUCTION = (
    "The previous response failed validation against the required schema. "
    "Return a corrected object that matches the schema exactly.\n"
    "Validation error:\n{error}"
)


class LLMOutputError(Exception):
    """The model's output is unusable: invalid after the retry, cut off, or refused."""


class LLMClient:
    """Thin wrapper: prompt in, validated result out, every attempt logged."""

    def __init__(
        self,
        *,
        settings: Settings,
        provider: LLMProvider,
        call_logger: CallLogger,
        prices: PriceTable,
        api_key: str | None = None,
    ) -> None:
        self._settings = settings
        self._provider = provider
        self._call_logger = call_logger
        self._prices = prices
        self._api_key = api_key

    def complete_structured(
        self,
        prompt: str,
        schema: type[T],
        *,
        stage: Stage,
        prompt_version: str | None = None,
        job_id: int | None = None,
        run_id: int | None = None,
    ) -> T:
        model = self._model_for(stage)
        price = self._prices.price_for(model)
        attempt_prompt = prompt
        last_error: str | None = None

        for attempt in range(2):
            started = time.perf_counter()
            usage = TokenUsage(tokens_in=0, tokens_out=0)
            try:
                result = self._provider.complete_structured(
                    model=model, prompt=attempt_prompt, schema=schema
                )
                usage = result.usage
                _require_complete(result.incomplete_reason, stage)
                parsed = schema.model_validate(result.data)
            except ValidationError as error:
                last_error = self._safe_text(str(error))
                self._log_attempt(
                    stage=stage,
                    model=model,
                    price=price,
                    usage=usage,
                    started=started,
                    success=False,
                    error=last_error,
                    prompt_version=prompt_version,
                    job_id=job_id,
                    run_id=run_id,
                )
                if attempt == 0:
                    attempt_prompt = f"{prompt}\n\n{_RETRY_INSTRUCTION.format(error=last_error)}"
                    continue
                raise LLMOutputError(
                    f"Structured output failed validation twice for stage {stage!r}: {last_error}"
                ) from error
            except Exception as error:
                safe_error = self._safe_text(str(error))
                self._log_attempt(
                    stage=stage,
                    model=model,
                    price=price,
                    usage=usage,
                    started=started,
                    success=False,
                    error=safe_error,
                    prompt_version=prompt_version,
                    job_id=job_id,
                    run_id=run_id,
                )
                raise

            self._log_attempt(
                stage=stage,
                model=model,
                price=price,
                usage=usage,
                started=started,
                success=True,
                error=None,
                prompt_version=prompt_version,
                job_id=job_id,
                run_id=run_id,
            )
            return parsed

        raise LLMOutputError(f"Structured output failed for stage {stage!r}: {last_error}")

    def complete_text(
        self,
        prompt: str,
        *,
        stage: Stage,
        prompt_version: str | None = None,
        job_id: int | None = None,
        run_id: int | None = None,
    ) -> str:
        model = self._model_for(stage)
        price = self._prices.price_for(model)
        started = time.perf_counter()
        usage = TokenUsage(tokens_in=0, tokens_out=0)
        try:
            result = self._provider.complete_text(model=model, prompt=prompt)
            usage = result.usage
            _require_complete(result.incomplete_reason, stage)
        except Exception as error:
            self._log_attempt(
                stage=stage,
                model=model,
                price=price,
                usage=usage,
                started=started,
                success=False,
                error=self._safe_text(str(error)),
                prompt_version=prompt_version,
                job_id=job_id,
                run_id=run_id,
            )
            raise

        self._log_attempt(
            stage=stage,
            model=model,
            price=price,
            usage=usage,
            started=started,
            success=True,
            error=None,
            prompt_version=prompt_version,
            job_id=job_id,
            run_id=run_id,
        )
        return result.text

    def _model_for(self, stage: Stage) -> str:
        """The stage's model. Fails if the stage needs a provider this client can't use."""
        settings = self._settings
        if stage == "verify" and (
            settings.llm_verify_provider not in (None, settings.llm_provider)
            or settings.llm_verify_api_key is not None
        ):
            raise ConfigError(
                "LLM_VERIFY_PROVIDER / LLM_VERIFY_API_KEY are not supported yet. Unset them "
                "to run the verify stage on LLM_PROVIDER; LLM_MODEL_VERIFY chooses its model."
            )
        return settings.model_for_stage(stage)

    def _log_attempt(
        self,
        *,
        stage: Stage,
        model: str,
        price: ModelPrice,
        usage: TokenUsage,
        started: float,
        success: bool,
        error: str | None,
        prompt_version: str | None,
        job_id: int | None,
        run_id: int | None,
    ) -> None:
        latency_ms = max(0, int((time.perf_counter() - started) * 1000))
        cost = compute_cost(
            price,
            tokens_in=usage.tokens_in,
            tokens_out=usage.tokens_out,
            cached_tokens=usage.cached_tokens,
        )
        record = CallRecord(
            stage=stage,
            model=model,
            tokens_in=usage.tokens_in,
            tokens_out=usage.tokens_out,
            cached_tokens=usage.cached_tokens,
            latency_ms=latency_ms,
            cost_usd=cost,
            success=success,
            error=error,
            prompt_version=prompt_version,
            job_id=job_id,
            run_id=run_id,
        )
        self._call_logger.log(record)
        logger.info(
            "llm_call",
            extra={
                "stage": stage,
                "model": model,
                "prompt_version": prompt_version,
                "tokens_in": usage.tokens_in,
                "tokens_out": usage.tokens_out,
                "cached_tokens": usage.cached_tokens,
                "latency_ms": latency_ms,
                "cost_usd": str(cost),
                "success": success,
                "job_id": job_id,
                "run_id": run_id,
            },
        )

    def _safe_text(self, text: str) -> str:
        if self._api_key:
            return text.replace(self._api_key, "[redacted]")
        return text


def _require_complete(incomplete_reason: str | None, stage: Stage) -> None:
    """Raise without retrying: the same request would most likely stop the same way."""
    if incomplete_reason is not None:
        raise LLMOutputError(f"Unusable output for stage {stage!r}: {incomplete_reason}")


def build_llm_client(
    settings: Settings,
    call_logger: CallLogger,
    *,
    provider: LLMProvider | None = None,
) -> LLMClient:
    """Build a client from settings, loading the YAML price table."""
    if _build_override is not None:
        return _build_override(settings, call_logger, provider=provider)
    prices = load_price_table(settings.llm_prices_path)
    resolved_provider = provider if provider is not None else build_provider(settings)
    api_key = settings.llm_api_key.get_secret_value() if settings.llm_api_key is not None else None
    return LLMClient(
        settings=settings,
        provider=resolved_provider,
        call_logger=call_logger,
        prices=prices,
        api_key=api_key,
    )
