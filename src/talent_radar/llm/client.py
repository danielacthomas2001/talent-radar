"""Logged LLM client used by every pipeline stage.

Callers pass a prompt and, for structured calls, a Pydantic schema. The client picks the
per-stage model, uses the provider's native structured output, retries once on validation
failure, and logs every attempt. Before each attempt it checks today's spend and raises
`BudgetExceeded` instead of calling the provider if the limit could be passed.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import date, datetime
from datetime import time as clock_time
from decimal import Decimal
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

# Rough and slightly high for English text, so cost estimates lean towards stopping early.
_BYTES_PER_TOKEN = 3

_RETRY_INSTRUCTION = (
    "The previous response failed validation against the required schema. "
    "Return a corrected object that matches the schema exactly.\n"
    "Validation error:\n{error}"
)


class LLMOutputError(Exception):
    """The model's output is unusable: invalid after the retry, cut off, or refused."""


class BudgetExceeded(Exception):
    """The next call could pass the spending limit, so it was not made."""

    def __init__(
        self,
        *,
        spent: Decimal,
        estimate: Decimal,
        limit: Decimal,
        reserved: Decimal = Decimal(0),
    ) -> None:
        in_progress = f" (plus up to ${reserved:.4f} for calls in progress)" if reserved else ""
        super().__init__(
            f"LLM budget reached: ${spent:.4f} spent today{in_progress}, and the next call "
            f"could cost up to ${estimate:.4f}, which would pass the ${limit:.2f} limit."
        )
        self.spent = spent
        self.estimate = estimate
        self.limit = limit
        self.reserved = reserved


class LLMClient:
    """Thin wrapper: prompt in, validated result out, every attempt logged.

    `max_cost_usd` replaces `MAX_DAILY_COST_USD` for this client. Like the setting, it is
    compared with everything spent today, not only with what this client spends.

    Threads can share a client if `call_logger` is thread-safe (`DbCallLogger` is not).
    """

    def __init__(
        self,
        *,
        settings: Settings,
        provider: LLMProvider,
        call_logger: CallLogger,
        prices: PriceTable,
        api_key: str | None = None,
        max_cost_usd: float | Decimal | None = None,
    ) -> None:
        if max_cost_usd is not None and max_cost_usd < 0:
            raise ValueError("max_cost_usd must be >= 0")
        limit = settings.max_daily_cost_usd if max_cost_usd is None else max_cost_usd
        self._cost_limit = Decimal(str(limit))
        self._settings = settings
        self._provider = provider
        self._call_logger = call_logger
        self._prices = prices
        self._api_key = api_key
        self._budget_lock = threading.Lock()
        self._reserved = Decimal(0)

    def complete_structured(
        self,
        prompt: str,
        schema: type[T],
        *,
        stage: Stage,
        system: str | None = None,
        prompt_version: str | None = None,
        job_id: int | None = None,
        run_id: int | None = None,
    ) -> T:
        """Return `schema` filled in by the model.

        Put text that is identical across calls (e.g. the profile) in `system`: it is sent
        first and cached. Anything that varies per job belongs in `prompt`.
        """
        model = self._model_for(stage)
        price = self._prices.price_for(model)
        attempt_prompt = prompt
        last_error: str | None = None
        schema_text = json.dumps(schema.model_json_schema())

        for attempt in range(2):
            with self._reserve_budget(price, attempt_prompt, schema_text, system=system):
                started = time.perf_counter()
                usage = TokenUsage(tokens_in=0, tokens_out=0)
                try:
                    result = self._provider.complete_structured(
                        model=model, prompt=attempt_prompt, schema=schema, system=system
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
                        attempt_prompt = (
                            f"{prompt}\n\n{_RETRY_INSTRUCTION.format(error=last_error)}"
                        )
                        continue
                    raise LLMOutputError(
                        f"Structured output failed validation twice for stage {stage!r}: "
                        f"{last_error}"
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
        with self._reserve_budget(price, prompt):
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
        return stage_model(self._settings, stage)

    @contextmanager
    def _reserve_budget(
        self, price: ModelPrice, *texts: str, system: str | None = None
    ) -> Iterator[None]:
        """Hold this call's worst-case cost until its real cost is logged.

        Raises `BudgetExceeded` if today's spend, the calls in progress on other threads and
        this call could together pass the limit. The worst case is a full-length answer and no
        cache hit on `system`.
        """
        system_tokens = _estimate_tokens(system or "")
        estimate = compute_cost(
            price,
            tokens_in=system_tokens + sum(_estimate_tokens(text) for text in texts),
            tokens_out=self._provider.max_tokens,
            cache_write_tokens=system_tokens,
        )
        with self._budget_lock:
            spent = self._call_logger.cost_since(_start_of_today())
            if spent + self._reserved + estimate > self._cost_limit:
                raise BudgetExceeded(
                    spent=spent, estimate=estimate, limit=self._cost_limit, reserved=self._reserved
                )
            self._reserved += estimate
        try:
            yield
        finally:
            with self._budget_lock:
                self._reserved -= estimate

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
            cache_write_tokens=usage.cache_write_tokens,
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
                "cache_write_tokens": usage.cache_write_tokens,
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


def stage_model(settings: Settings, stage: Stage) -> str:
    """The stage's model. Fails if the stage needs a provider the client can't use."""
    if stage == "verify" and (
        settings.llm_verify_provider not in (None, settings.llm_provider)
        or settings.llm_verify_api_key is not None
    ):
        raise ConfigError(
            "LLM_VERIFY_PROVIDER / LLM_VERIFY_API_KEY are not supported yet. Unset them "
            "to run the verify stage on LLM_PROVIDER; LLM_MODEL_VERIFY chooses its model."
        )
    return settings.model_for_stage(stage)


def _require_complete(incomplete_reason: str | None, stage: Stage) -> None:
    """Raise without retrying: the same request would most likely stop the same way."""
    if incomplete_reason is not None:
        raise LLMOutputError(f"Unusable output for stage {stage!r}: {incomplete_reason}")


def _estimate_tokens(text: str) -> int:
    return -(-len(text.encode("utf-8")) // _BYTES_PER_TOKEN)


def _start_of_today() -> datetime:
    """Midnight in the machine's local time zone, so the budget resets overnight."""
    return datetime.combine(date.today(), clock_time.min).astimezone()


def build_llm_client(
    settings: Settings,
    call_logger: CallLogger,
    *,
    provider: LLMProvider | None = None,
    max_cost_usd: float | Decimal | None = None,
    max_tokens: int | None = None,
) -> LLMClient:
    """Build a client from settings, loading the YAML price table.

    `max_cost_usd` overrides `MAX_DAILY_COST_USD` for this run (`--max-cost`). `max_tokens`
    replaces the default output limit, which also raises what the budget check sets aside.
    """
    if _build_override is not None:
        return _build_override(settings, call_logger, provider=provider, max_cost_usd=max_cost_usd)
    prices = load_price_table(settings.llm_prices_path)
    limits = {} if max_tokens is None else {"max_tokens": max_tokens}
    resolved_provider = provider if provider is not None else build_provider(settings, **limits)
    api_key = settings.llm_api_key.get_secret_value() if settings.llm_api_key is not None else None
    return LLMClient(
        settings=settings,
        provider=resolved_provider,
        call_logger=call_logger,
        prices=prices,
        api_key=api_key,
        max_cost_usd=max_cost_usd,
    )
