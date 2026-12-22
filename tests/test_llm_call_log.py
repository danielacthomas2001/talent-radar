"""DB call logger writes llm_calls rows."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from talent_radar.config import Settings
from talent_radar.db.models import LlmCall
from talent_radar.llm.call_log import CallRecord, DbCallLogger
from talent_radar.llm.client import LLMClient
from talent_radar.llm.cost import load_price_table
from talent_radar.llm.providers import StructuredProviderResult, TextProviderResult, TokenUsage

pytestmark = pytest.mark.db

REPO_ROOT = Path(__file__).resolve().parents[1]


class FitPreview(BaseModel):
    fit_score: int
    decision: str


class ScriptedProvider:
    max_tokens = 4096

    def complete_structured(
        self, *, model: str, prompt: str, schema: type[BaseModel], system: str | None = None
    ) -> StructuredProviderResult:
        return StructuredProviderResult(
            data={"fit_score": 70, "decision": "maybe"},
            usage=TokenUsage(tokens_in=1000, tokens_out=200),
        )

    def complete_text(self, *, model: str, prompt: str) -> TextProviderResult:
        return TextProviderResult(text="ok", usage=TokenUsage(tokens_in=1, tokens_out=1))


def test_db_logger_writes_an_llm_calls_row(db_session: Session) -> None:
    settings = Settings(
        _env_file=None,
        database_url="postgresql+psycopg://u:p@localhost:5432/db",
        project_root=REPO_ROOT,
        llm_model_assess="claude-sonnet-5-6",
        llm_api_key="sk-test-secret-do-not-log",
    )
    client = LLMClient(
        settings=settings,
        provider=ScriptedProvider(),
        call_logger=DbCallLogger(db_session),
        prices=load_price_table(settings.llm_prices_path),
        api_key="sk-test-secret-do-not-log",
    )

    client.complete_structured("score this", FitPreview, stage="assess")

    row = db_session.scalars(select(LlmCall)).one()
    assert row.stage == "assess"
    assert row.model == "claude-sonnet-5-6"
    assert row.tokens_in == 1000
    assert row.tokens_out == 200
    assert row.success is True
    assert row.cost_usd == Decimal("0.004000")
    assert row.prompt_version is None
    assert row.error is None


def test_cost_since_sums_only_calls_after_the_start(db_session: Session) -> None:
    logger = DbCallLogger(db_session)
    now = datetime.now(UTC)
    start = now - timedelta(hours=1)
    assert logger.cost_since(start) == Decimal(0)

    for created_at, cost in [
        (now - timedelta(hours=2), "9"),
        (start, "0.25"),
        (now, "0.5"),
    ]:
        logger.log(
            CallRecord(
                stage="assess",
                model="m",
                tokens_in=1,
                tokens_out=1,
                cached_tokens=0,
                latency_ms=1,
                cost_usd=Decimal(cost),
                success=True,
                created_at=created_at,
            )
        )

    assert logger.cost_since(start) == Decimal("0.75")
