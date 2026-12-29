"""S6.4: the daily run, end to end with mocked boards, a fake LLM and fake notifiers."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from fakes import FakeLLMClient
from talent_radar import cli
from talent_radar.config import ConfigError, Settings
from talent_radar.db.models import Job, JobStatus, Run, RunKind
from talent_radar.llm.client import BudgetExceeded
from talent_radar.notify.base import NotifyError
from talent_radar.pipeline import daily
from talent_radar.pipeline.daily import DailyResult, run_daily
from talent_radar.pipeline.digest import Digest, render_markdown
from talent_radar.sources.http import HttpClient
from test_ingest import greenhouse_job, mock_http, write_watchlist

EXAMPLE_PATH = Path(__file__).resolve().parents[1] / "profile" / "experience_bank.example.yaml"
BUDGET = BudgetExceeded(spent=Decimal("0.99"), estimate=Decimal("0.02"), limit=Decimal("1"))
ACME = "boards-api.greenhouse.io/v1/boards/acme/jobs"
GLOBEX = "boards-api.greenhouse.io/v1/boards/globex/jobs"
ANSWER = {
    "requirements": [],
    "years_requested": None,
    "blockers": [],
    "role_family": "backend",
    "public_sector": False,
    "level_estimate": "junior",
    "red_flags": [],
    "reasoning": "Strong Python match.",
}


class FakeNotifier:
    def __init__(self, name: str = "email", error: Exception | None = None) -> None:
        self.name = name
        self.error = error
        self.sent: list[Digest] = []

    def send(self, digest: Digest) -> None:
        if self.error:
            raise self.error
        self.sent.append(digest)


@pytest.fixture
def notifier(monkeypatch: pytest.MonkeyPatch) -> FakeNotifier:
    fake = FakeNotifier()
    monkeypatch.setattr(daily, "notifiers_for", lambda _settings: [fake])
    return fake


@pytest.fixture
def settings(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Settings:
    path = write_watchlist(
        tmp_path / "companies.yaml",
        [
            {
                "name": slug.title(),
                "ats_type": "greenhouse",
                "ats_slug": slug,
                "careers_url": f"https://boards.greenhouse.io/{slug}",
            }
            for slug in ("acme", "globex")
        ],
    )
    monkeypatch.setattr(Settings, "companies_path", property(lambda _self: path))
    return Settings(
        _env_file=None,
        database_url="postgresql+psycopg://u:p@localhost:5432/db",
        profile_path=EXAMPLE_PATH,
        llm_model_default="claude-haiku-5-5",
        score_concurrency=1,
    )


@pytest.fixture
def scope(db_session: Session) -> Callable[[], Any]:
    """Like `session_scope()`, on the test's session."""

    @contextmanager
    def _scope() -> Iterator[Session]:
        try:
            yield db_session
            db_session.commit()
        except Exception:
            db_session.rollback()
            raise

    return _scope


def boards(acme: Any = None, globex: Any = None) -> HttpClient:
    """Two boards. Acme has a matching job and one the filters drop, unless told otherwise."""
    jobs = [greenhouse_job(1, "Backend Engineer"), greenhouse_job(2, "Account Executive")]
    return mock_http({ACME: acme or {"jobs": jobs}, GLOBEX: globex or {"jobs": []}})


def add_waiting_job(session: Session) -> Job:
    """A job left over from an earlier day, not on either board."""
    job = Job(
        company_name="Initech",
        source="greenhouse",
        source_job_id="waiting",
        url="https://example.com/waiting",
        title="Backend Engineer",
        location="New York, NY",
        description_text="Build services.",
        dedupe_key="waiting",
        description_hash="a" * 64,
    )
    session.add(job)
    session.commit()
    return job


def summary_row(session: Session) -> Run:
    return session.scalars(select(Run).where(Run.kind == RunKind.RUN)).one()


@pytest.mark.db
def test_runs_every_stage_end_to_end(
    db_session: Session, settings, scope, notifier, fake_llm: FakeLLMClient
) -> None:
    fake_llm.set_response("assess", ANSWER)

    result = run_daily(scope, settings, boards())

    assert result.failures == {}
    [digest] = notifier.sent
    assert [job.title for job in digest.jobs] == ["Backend Engineer"]
    assert digest.problems == []
    assert "went wrong" not in render_markdown(digest)
    assert digest.filtered == {"title": 1}
    run = summary_row(db_session)
    assert run.finished_at is not None
    assert run.errors == []
    assert run.counts == {
        "stages": {"ingest": "ok", "score": "ok", "digest": "ok"},
        "new_jobs": 2,
        "scored": 1,
        "digest_jobs": 1,
    }


@pytest.mark.db
def test_budget_running_out_still_sends_a_digest_that_says_so(
    settings, scope, notifier, fake_llm: FakeLLMClient
) -> None:
    fake_llm.set_response("assess", [ANSWER, BUDGET])
    jobs = [
        greenhouse_job(1, "Backend Engineer"),
        greenhouse_job(2, "AI Engineer", content="<p>Train models.</p>"),
    ]

    result = run_daily(scope, settings, boards(acme={"jobs": jobs}))

    assert result.failures == {}
    [digest] = notifier.sent
    assert len(digest.jobs) == 1
    assert digest.waiting_to_score == 1
    assert "budget limit stopped scoring early" in render_markdown(digest)


@pytest.mark.db
def test_max_cost_reaches_the_llm_client(
    settings, scope, notifier, fake_llm: FakeLLMClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_llm.set_response("assess", ANSWER)
    limits: list[object] = []

    def build(*_args: object, max_cost_usd: float | None = None, **_kwargs: object) -> object:
        limits.append(max_cost_usd)
        return fake_llm

    monkeypatch.setattr("talent_radar.llm.client._build_override", build)

    run_daily(scope, settings, boards(), max_cost_usd=0.25)

    assert limits == [0.25]


@pytest.mark.db
def test_ingest_crash_still_scores_and_sends(
    db_session: Session,
    settings,
    scope,
    notifier,
    fake_llm: FakeLLMClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def crash(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("secret-token")

    monkeypatch.setattr(daily, "run_ingest", crash)
    fake_llm.set_response("assess", ANSWER)
    job = add_waiting_job(db_session)

    result = run_daily(scope, settings, boards())

    assert list(result.failures) == ["ingest"]
    [digest] = notifier.sent
    assert [item.job_id for item in digest.jobs] == [job.id]
    text = render_markdown(digest)
    assert "The ingest stage failed: unexpected RuntimeError" in text
    assert "secret-token" not in text
    run = summary_row(db_session)
    assert run.counts["stages"] == {"ingest": "failed", "score": "ok", "digest": "ok"}
    assert run.errors == [{"stage": "ingest", "error": "unexpected RuntimeError"}]


@pytest.mark.db
def test_no_company_reachable_counts_as_an_ingest_failure(
    db_session: Session, settings, scope, notifier, fake_llm: FakeLLMClient
) -> None:
    fake_llm.set_response("assess", ANSWER)
    add_waiting_job(db_session)

    result = run_daily(scope, settings, boards(acme=503, globex=503))

    assert result.failures == {"ingest": "none of the 2 companies could be checked"}
    assert len(notifier.sent[0].jobs) == 1


@pytest.mark.db
def test_some_companies_failing_is_a_note_not_a_failure(
    settings, scope, notifier, fake_llm: FakeLLMClient
) -> None:
    fake_llm.set_response("assess", ANSWER)

    result = run_daily(scope, settings, boards(globex=503))

    assert result.failures == {}
    assert notifier.sent[0].problems == ["1 of 2 companies couldn't be checked."]


@pytest.mark.db
def test_provider_failing_repeatedly_counts_as_a_score_failure(
    db_session: Session, settings, scope, notifier, fake_llm: FakeLLMClient
) -> None:
    fake_llm.set_response("assess", RuntimeError("overloaded"))
    titles = ["Backend Engineer", "AI Engineer", "Platform Engineer", "Founding Engineer"]
    jobs = [greenhouse_job(number, title) for number, title in enumerate(titles, start=1)]

    result = run_daily(scope, settings, boards(acme={"jobs": jobs}))

    assert list(result.failures) == ["score"]
    [problem] = notifier.sent[0].problems
    assert problem.startswith("The score stage failed: 4 jobs still to score. 3 LLM calls failed")
    assert set(db_session.scalars(select(Job.status))) == {JobStatus.NEW}


@pytest.mark.db
def test_missing_profile_still_sends_the_digest(
    settings, scope, notifier, fake_llm: FakeLLMClient, tmp_path: Path
) -> None:
    broken = settings.model_copy(update={"profile_path": tmp_path / "missing.yaml"})

    result = run_daily(scope, broken, boards())

    assert "Experience bank not found" in result.failures["score"]
    assert len(notifier.sent) == 1
    assert fake_llm.calls == []


@pytest.mark.db
def test_failed_send_is_reported_and_uses_up_no_jobs(
    db_session: Session, settings, scope, notifier, fake_llm: FakeLLMClient
) -> None:
    fake_llm.set_response("assess", ANSWER)
    notifier.error = NotifyError("mail server said no")

    result = run_daily(scope, settings, boards())

    assert result.failures == {"digest": "email: mail server said no"}
    assert db_session.scalars(select(Run).where(Run.kind == RunKind.DIGEST)).all() == []
    assert summary_row(db_session).counts["digest_jobs"] == 0


@pytest.mark.db
def test_missing_digest_settings_fail_only_the_digest(
    db_session: Session,
    settings,
    scope,
    fake_llm: FakeLLMClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def not_set_up(_settings: Settings) -> None:
        raise ConfigError("Email digest needs DIGEST_TO.")

    monkeypatch.setattr(daily, "notifiers_for", not_set_up)
    fake_llm.set_response("assess", ANSWER)

    result = run_daily(scope, settings, boards())

    assert result.failures == {"digest": "Email digest needs DIGEST_TO."}
    assert db_session.scalar(select(Job.status).where(Job.source_job_id == "1")) == JobStatus.SCORED


@pytest.mark.db
def test_ctrl_c_while_scoring_sends_nothing(
    db_session: Session,
    settings,
    scope,
    notifier,
    fake_llm: FakeLLMClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        daily, "run_scoring", lambda *_a, **_k: daily.ScoreRunResult(stopped="interrupted")
    )

    result = run_daily(scope, settings, boards())

    assert result.interrupted
    assert notifier.sent == []
    assert summary_row(db_session).counts["stages"]["digest"] == "skipped"


def test_unreachable_database_is_reported_not_raised(settings, notifier) -> None:
    @contextmanager
    def down() -> Iterator[Session]:
        raise ConnectionError("no database")
        yield

    result = run_daily(down, settings, boards())

    assert list(result.failures) == ["ingest", "score", "digest"]
    assert notifier.sent == []


@pytest.mark.parametrize(("failures", "exit_code"), [({}, 0), ({"ingest": "offline"}, 1)])
def test_command_passes_max_cost_and_reports_failures(
    settings, monkeypatch: pytest.MonkeyPatch, failures: dict[str, str], exit_code: int
) -> None:
    seen: dict[str, object] = {}

    def fake_run(*_args: object, **kwargs: object) -> DailyResult:
        seen.update(kwargs)
        return DailyResult(failures=failures)

    monkeypatch.setattr(cli, "get_settings", lambda: settings)
    monkeypatch.setattr(daily, "run_daily", fake_run)

    outcome = CliRunner().invoke(cli.app, ["run", "--max-cost", "0.25"])

    assert outcome.exit_code == exit_code
    assert seen["max_cost_usd"] == 0.25
    assert ("ingest failed: offline" in outcome.output) == bool(failures)
