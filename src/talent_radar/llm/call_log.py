"""LLM call logging: one record per provider attempt.

`CallLogger` is injected into the client so unit tests can use `MemoryCallLogger` and
never touch the database. `DbCallLogger` writes `llm_calls` rows.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Protocol

from sqlalchemy.orm import Session

from talent_radar.db.models import LlmCall


@dataclass(frozen=True)
class CallRecord:
    """One completed provider attempt, successful or not."""

    stage: str
    model: str
    tokens_in: int
    tokens_out: int
    cached_tokens: int
    latency_ms: int
    cost_usd: Decimal
    success: bool
    error: str | None = None
    prompt_version: str | None = None
    job_id: int | None = None
    run_id: int | None = None


class CallLogger(Protocol):
    def log(self, record: CallRecord) -> None:
        """Persist one call attempt."""
        ...


@dataclass
class MemoryCallLogger:
    """In-memory logger for unit tests."""

    records: list[CallRecord] = field(default_factory=list)

    def log(self, record: CallRecord) -> None:
        self.records.append(record)


class DbCallLogger:
    """Writes one `llm_calls` row per attempt. The caller owns commit/rollback."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def log(self, record: CallRecord) -> None:
        self._session.add(
            LlmCall(
                stage=record.stage,
                model=record.model,
                prompt_version=record.prompt_version,
                tokens_in=record.tokens_in,
                tokens_out=record.tokens_out,
                cached_tokens=record.cached_tokens,
                latency_ms=record.latency_ms,
                cost_usd=record.cost_usd,
                success=record.success,
                error=record.error,
                job_id=record.job_id,
                run_id=record.run_id,
            )
        )
        self._session.flush()
