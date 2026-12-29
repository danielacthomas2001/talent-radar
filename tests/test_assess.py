"""S5.4: scoring runs with a fake LLM."""

from __future__ import annotations

import threading
from contextlib import contextmanager
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from fakes import FakeLLMClient
from talent_radar.cli import app
from talent_radar.config import Settings, get_settings
from talent_radar.db.models import Assessment, Company, FitDecision, Job, JobStatus, LlmCall, Run
from talent_radar.llm.client import BudgetExceeded, LLMOutputError
from talent_radar.llm.cost import load_price_table
from talent_radar.llm.providers import StructuredProviderResult, TokenUsage
from talent_radar.pipeline import assess
from talent_radar.pipeline.assess import (
    build_assess_prompt,
    format_score_summary,
    reopen_errored,
    run_scoring,
)
from talent_radar.profile import ExperienceBank, load_profile

EXAMPLE_PATH = Path(__file__).resolve().parents[1] / "profile" / "experience_bank.example.yaml"
BUDGET = BudgetExceeded(spent=Decimal("0.99"), estimate=Decimal("0.02"), limit=Decimal("1"))


@pytest.fixture
def bank() -> ExperienceBank:
    return load_profile(EXAMPLE_PATH)


@pytest.fixture
def settings() -> Settings:
    return Settings(
        _env_file=None,
        database_url="postgresql+psycopg://u:p@localhost:5432/db",
        llm_model_default="claude-haiku-5-5",
        max_daily_cost_usd=1,
        score_concurrency=1,
    )


@pytest.fixture
def answer(bank: ExperienceBank) -> dict[str, object]:
    return {
        "requirements": [
            {
                "text": "Python",
                "importance": "must",
                "status": "met",
                "fact_ids": [bank.experience[0].facts[0].id],
            },
            {"text": "Rust", "importance": "nice", "status": "missing", "fact_ids": []},
        ],
        "years_requested": None,
        "blockers": [],
        "role_family": "backend",
        "public_sector": False,
        "level_estimate": "junior",
        "red_flags": ["on-site 5 days a week"],
        "reasoning": "Strong Python match. No Rust.",
    }


def add_job(session: Session, name: str, **overrides: object) -> Job:
    values: dict[str, object] = {
        "company_name": "Acme Labs",
        "source": "greenhouse",
        "source_job_id": name,
        "url": f"https://example.com/{name}",
        "title": f"Backend Engineer {name}",
        "location": "New York, NY",
        "description_text": "Build APIs.",
        "dedupe_key": name,
        "description_hash": "a" * 64,
        "first_seen_at": datetime(2026, 12, 1, tzinfo=UTC),
    }
    values.update(overrides)
    job = Job(**values)  # type: ignore[arg-type]
    session.add(job)
    session.flush()
    return job


def add_company(session: Session, name: str, priority: int) -> Company:
    company = Company(
        name=name,
        ats_type="greenhouse",
        ats_slug=name,
        careers_url="https://example.com",
        priority=priority,
    )
    session.add(company)
    session.flush()
    return company


@pytest.mark.db
def test_normal_run_stores_assessment_and_moves_job(
    db_session: Session, settings, bank, answer, fake_llm: FakeLLMClient
) -> None:
    fake_llm.set_response("assess", answer)
    company = add_company(db_session, "acme", 100)
    job = add_job(db_session, "one", company_id=company.id)

    result = run_scoring(db_session, settings, bank)

    stored = db_session.scalars(select(Assessment)).one()
    run = db_session.get(Run, result.run_id)
    assert job.status == JobStatus.SCORED
    assert company.last_matched_at is not None
    assert stored.decision == FitDecision.APPLY
    assert stored.prompt_version == "assess_v1"
    assert stored.model == "claude-haiku-5-5"
    assert stored.matches[0]["fact_ids"] == [bank.experience[0].facts[0].id]
    assert stored.gaps == ["Rust"]
    assert stored.evidence["role_family"] == "backend"
    assert run is not None
    assert run.finished_at is not None
    assert run.counts["apply"] == 1
    assert "Backend Engineer one" in format_score_summary(result)


@pytest.mark.db
def test_unknown_fact_id_is_dropped(
    db_session: Session, settings, bank, answer, fake_llm: FakeLLMClient
) -> None:
    answer["requirements"][0]["fact_ids"] = ["made.up"]
    fake_llm.set_response("assess", answer)
    add_job(db_session, "one")

    run_scoring(db_session, settings, bank)

    stored = db_session.scalars(select(Assessment)).one()
    assert stored.matches == []
    assert stored.gaps == ["Python", "Rust"]


@pytest.mark.db
def test_bad_output_marks_job_errored_and_run_continues(
    db_session: Session, settings, bank, answer, fake_llm: FakeLLMClient
) -> None:
    fake_llm.set_response("assess", [LLMOutputError("cut off"), answer])
    first, second = add_job(db_session, "one"), add_job(db_session, "two")

    result = run_scoring(db_session, settings, bank)

    assert (first.status, first.status_reason) == (JobStatus.ERRORED, "cut off")
    assert second.status == JobStatus.SCORED
    assert (result.errored, len(result.scored), result.remaining) == (1, 1, 0)


@pytest.mark.db
def test_budget_stop_leaves_lower_priority_jobs_new(
    db_session: Session, settings, bank, answer, fake_llm: FakeLLMClient
) -> None:
    fake_llm.set_response("assess", [answer, answer, BUDGET])
    low = add_company(db_session, "low", 10)
    high = add_company(db_session, "high", 200)
    newest_low = add_job(
        db_session, "low", company_id=low.id, posted_at=datetime(2026, 12, 27, tzinfo=UTC)
    )
    no_company = add_job(db_session, "none")
    older = add_job(
        db_session, "older", company_id=high.id, posted_at=datetime(2026, 12, 1, tzinfo=UTC)
    )
    newer = add_job(
        db_session, "newer", company_id=high.id, posted_at=datetime(2026, 12, 20, tzinfo=UTC)
    )

    result = run_scoring(db_session, settings, bank)

    assert [call["job_id"] for call in fake_llm.calls] == [newer.id, older.id, newest_low.id]
    assert (newer.status, older.status) == (JobStatus.SCORED, JobStatus.SCORED)
    assert (newest_low.status, no_company.status) == (JobStatus.NEW, JobStatus.NEW)
    run = db_session.get(Run, result.run_id)
    assert run is not None
    assert run.counts["budget_reached"] == 1
    assert run.counts["remaining"] == 2
    assert "budget" in run.errors[0]["error"]


@pytest.mark.db
def test_scored_jobs_are_skipped_unless_rescore(
    db_session: Session, settings, bank, answer, fake_llm: FakeLLMClient
) -> None:
    fake_llm.set_response("assess", answer)
    job = add_job(db_session, "one", status=JobStatus.SCORED)

    run_scoring(db_session, settings, bank)
    assert fake_llm.calls == []

    run_scoring(db_session, settings, bank, rescore=True)
    assert len(fake_llm.calls) == 1
    assert job.status == JobStatus.SCORED

    fake_llm.set_response("assess", LLMOutputError("bad"))
    run_scoring(db_session, settings, bank, rescore=True)
    assert job.status == JobStatus.SCORED


@pytest.mark.db
def test_provider_failure_keeps_job_new_and_stops_after_repeats(
    db_session: Session, settings, bank, fake_llm: FakeLLMClient
) -> None:
    fake_llm.set_response("assess", ConnectionError("offline"))
    jobs = [add_job(db_session, str(number)) for number in range(5)]

    result = run_scoring(db_session, settings, bank)

    assert len(fake_llm.calls) == assess.MAX_PROVIDER_FAILURES
    assert all(job.status == JobStatus.NEW for job in jobs)
    assert result.stopped is not None
    assert result.remaining == 5


@pytest.mark.db
def test_limit_inactive_and_grouped_locations(
    db_session: Session, settings, bank, answer, fake_llm: FakeLLMClient
) -> None:
    fake_llm.set_response("assess", answer)
    job = add_job(db_session, "one", location="Chicago")
    add_job(
        db_session,
        "same",
        location="New York, NY",
        status=JobStatus.DUPLICATE,
        canonical_job_id=job.id,
    )
    add_job(db_session, "closed", is_active=False)
    add_job(db_session, "two")

    result = run_scoring(db_session, settings, bank, limit=1)

    assert [call["job_id"] for call in fake_llm.calls] == [job.id]
    assert "Locations: Chicago; New York, NY" in fake_llm.calls[0]["prompt"]
    assert result.remaining == 1


@pytest.mark.db
def test_tokens_and_cost_come_from_the_real_client(
    db_session: Session, settings, bank, answer, monkeypatch: pytest.MonkeyPatch
) -> None:
    class StubProvider:
        max_tokens = 100

        def complete_structured(self, **_kwargs: object) -> StructuredProviderResult:
            return StructuredProviderResult(answer, TokenUsage(tokens_in=1000, tokens_out=200))

    monkeypatch.setattr("talent_radar.llm.client.build_provider", lambda _: StubProvider())
    add_job(db_session, "one")

    progress: list[tuple[int, int, Decimal]] = []
    result = run_scoring(
        db_session, settings, bank, on_progress=lambda *step: progress.append(step)
    )

    stored = db_session.scalars(select(Assessment)).one()
    call = db_session.scalars(select(LlmCall)).one()
    price = load_price_table(settings.llm_prices_path).price_for("claude-haiku-5-5")
    assert price is not None
    assert (stored.tokens_in, stored.tokens_out) == (1000, 200)
    assert stored.cost_usd == call.cost_usd == result.cost_usd > 0
    assert call.run_id == result.run_id
    assert progress == [(1, 1, result.cost_usd)]
    assert result.spent_today_usd == result.cost_usd
    assert "spent today" in format_score_summary(result)


@pytest.mark.db
def test_cli_retries_errored_jobs(
    db_session: Session, answer, fake_llm: FakeLLMClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_llm.set_response("assess", answer)
    job = add_job(db_session, "one", status=JobStatus.ERRORED, status_reason="cut off")

    @contextmanager
    def fake_scope():
        yield db_session

    get_settings.cache_clear()
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@localhost:5432/db")
    monkeypatch.setenv("PROFILE_PATH", str(EXAMPLE_PATH))
    monkeypatch.setenv("LLM_MODEL_DEFAULT", "claude-haiku-5-5")
    monkeypatch.setattr("talent_radar.cli.session_scope", fake_scope)
    runner = CliRunner()

    without = runner.invoke(app, ["score"])
    assert without.exit_code == 0, without.output
    assert job.status == JobStatus.ERRORED

    result = runner.invoke(app, ["score", "--retry-errored"])
    get_settings.cache_clear()

    assert result.exit_code == 0, result.output
    assert job.status == JobStatus.SCORED
    assert "scored 1/1" in result.output
    assert "elapsed" in result.output
    assert db_session.scalars(select(Run).order_by(Run.id.desc())).first().counts["checked"] == 1


@pytest.mark.db
def test_reopen_errored(db_session: Session) -> None:
    job = add_job(db_session, "one", status=JobStatus.ERRORED)
    assert reopen_errored(db_session) == 1
    assert job.status == JobStatus.NEW


def test_prompt_puts_profile_in_shared_prefix(bank: ExperienceBank) -> None:
    prompt = build_assess_prompt(bank, today=date(2026, 12, 28))

    assert all(fact.id in prompt.system for fact in bank.all_facts())
    assert bank.person.name not in prompt.system
    assert "{description}" in prompt.job.text
    assert "{" not in prompt.system


class ParallelProvider:
    """Answers wait for each other (up to `together` at once) and count how many overlap."""

    max_tokens = 1000

    def __init__(self, answer: object, together: int) -> None:
        self._answer = answer
        self._barrier = threading.Barrier(together)
        self._lock = threading.Lock()
        self.calls = 0
        self.active = 0
        self.most_active = 0

    def complete_structured(self, **_kwargs: object) -> StructuredProviderResult:
        with self._lock:
            self.calls += 1
            first = self.calls == 1
            self.active += 1
            self.most_active = max(self.most_active, self.active)
        try:
            if not first:  # the first job runs alone
                self._barrier.wait(timeout=5)
        finally:
            with self._lock:
                self.active -= 1
        return StructuredProviderResult(self._answer, TokenUsage(tokens_in=1000, tokens_out=200))


@pytest.mark.db
def test_jobs_are_scored_in_parallel_and_every_call_is_saved(
    db_session: Session, settings, bank, answer, monkeypatch: pytest.MonkeyPatch
) -> None:
    provider = ParallelProvider(answer, together=3)
    monkeypatch.setattr("talent_radar.llm.client.build_provider", lambda _: provider)
    jobs = [add_job(db_session, str(number)) for number in range(7)]
    parallel = settings.model_copy(update={"score_concurrency": 3})

    result = run_scoring(db_session, parallel, bank)

    logged = db_session.scalars(select(LlmCall)).all()
    assert provider.most_active == 3
    assert all(job.status == JobStatus.SCORED for job in jobs)
    assert {call.job_id for call in logged} == {job.id for job in jobs}
    assert len(logged) == len(db_session.scalars(select(Assessment)).all()) == 7
    assert result.cost_usd == result.spent_today_usd == sum(call.cost_usd for call in logged)


@pytest.mark.db
def test_parallel_budget_stop_reports_once_and_leaves_the_rest_new(
    db_session: Session, settings, bank, answer, fake_llm: FakeLLMClient
) -> None:
    fake_llm.set_response("assess", [answer, BUDGET])
    jobs = [add_job(db_session, str(number)) for number in range(8)]
    parallel = settings.model_copy(update={"score_concurrency": 4})

    result = run_scoring(db_session, parallel, bank)

    assert jobs[0].status == JobStatus.SCORED
    assert all(job.status == JobStatus.NEW for job in jobs[1:])
    assert result.remaining == 7
    assert len(result.errors) == 1
    assert len(fake_llm.calls) <= 5


@pytest.mark.db
def test_ctrl_c_saves_calls_in_progress(
    db_session: Session, settings, bank, answer, fake_llm: FakeLLMClient, monkeypatch
) -> None:
    fake_llm.set_response("assess", answer)
    jobs = [add_job(db_session, str(number)) for number in range(3)]
    real_wait, interrupts = assess.wait, [KeyboardInterrupt()]

    def interrupted_wait(*args, **kwargs):
        if interrupts:
            raise interrupts.pop()
        return real_wait(*args, **kwargs)

    monkeypatch.setattr(assess, "wait", interrupted_wait)

    result = run_scoring(db_session, settings, bank)

    assert [job.status for job in jobs] == [JobStatus.SCORED, JobStatus.NEW, JobStatus.NEW]
    assert result.stopped == "interrupted"
    run = db_session.get(Run, result.run_id)
    assert run is not None
    assert run.finished_at is not None
