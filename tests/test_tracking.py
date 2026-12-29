"""S6.3: shortlisting and listing jobs."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

import pytest
from sqlalchemy.orm import Session
from typer.testing import CliRunner, Result

from talent_radar.cli import app
from talent_radar.db.models import Assessment, FitDecision, Job, JobStatus, LevelEstimate
from talent_radar.pipeline.tracking import TrackingError, list_jobs, shortlist_job

pytestmark = pytest.mark.db


def add_job(
    session: Session,
    name: str,
    *,
    score: int | None = None,
    decision: FitDecision = FitDecision.APPLY,
    **overrides: object,
) -> Job:
    values: dict[str, object] = {
        "company_name": "Acme Labs",
        "source": "greenhouse",
        "source_job_id": name,
        "url": f"https://example.com/{name}",
        "title": f"Engineer {name}",
        "location": "New York, NY",
        "description_text": "Build APIs.",
        "dedupe_key": name,
        "description_hash": "a" * 64,
        "status": JobStatus.SCORED,
    }
    values.update(overrides)
    job = Job(**values)  # type: ignore[arg-type]
    session.add(job)
    session.flush()
    if score is not None:
        add_assessment(session, job, score, decision)
    return job


def add_assessment(session: Session, job: Job, score: int, decision: FitDecision) -> None:
    session.add(
        Assessment(
            job_id=job.id,
            model="fake",
            prompt_version="assess_v1",
            fit_score=score,
            decision=decision,
            matches=[],
            gaps=[],
            red_flags=[],
            level_estimate=LevelEstimate.JUNIOR,
            reasoning="Fine.",
            tokens_in=1,
            tokens_out=1,
            cost_usd=0,
        )
    )
    session.flush()


@pytest.fixture
def run_cli(db_session: Session, monkeypatch: pytest.MonkeyPatch):
    @contextmanager
    def fake_scope() -> Iterator[Session]:
        yield db_session

    monkeypatch.setattr("talent_radar.cli.session_scope", fake_scope)

    def run(*args: object) -> Result:
        return CliRunner().invoke(app, [str(arg) for arg in args], env={"COLUMNS": "200"})

    return run


@pytest.mark.parametrize("status", [JobStatus.SCORED, JobStatus.FILTERED_OUT])
def test_shortlist_saves_status_and_note_and_shows_the_link(
    db_session: Session, status: JobStatus
) -> None:
    job = add_job(db_session, "one", status=status)

    message = shortlist_job(db_session, job.id, "great team")

    assert job.status == JobStatus.SHORTLISTED
    assert job.status_reason == "great team"
    assert job.url in message
    assert "Warning" not in message


def test_shortlisting_again_only_changes_the_note(db_session: Session) -> None:
    job = add_job(db_session, "one")
    shortlist_job(db_session, job.id, "first")

    assert "already shortlisted" in shortlist_job(db_session, job.id)
    assert job.status_reason == "first"
    assert "note updated" in shortlist_job(db_session, job.id, "second")
    assert job.status_reason == "second"


def test_a_closed_posting_gets_a_warning(db_session: Session) -> None:
    job = add_job(db_session, "one", is_active=False)

    assert "no longer on the company's board" in shortlist_job(db_session, job.id)
    assert job.status == JobStatus.SHORTLISTED


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (JobStatus.NEW, "talent-radar score"),
        (JobStatus.APPLIED, "status is applied"),
        (JobStatus.CLOSED, "status is closed"),
    ],
)
def test_invalid_transitions_are_explained(
    db_session: Session, status: JobStatus, expected: str
) -> None:
    job = add_job(db_session, "one", status=status)

    with pytest.raises(TrackingError, match=expected):
        shortlist_job(db_session, job.id)

    assert job.status == status


def test_a_duplicate_points_to_the_main_job(db_session: Session) -> None:
    main = add_job(db_session, "main")
    copy = add_job(db_session, "copy", status=JobStatus.DUPLICATE, canonical_job_id=main.id)

    with pytest.raises(TrackingError, match=f"copy of #{main.id}"):
        shortlist_job(db_session, copy.id)


def test_cli_shortlists_the_good_ids_and_reports_the_bad(db_session: Session, run_cli) -> None:
    first = add_job(db_session, "first")
    applied = add_job(db_session, "applied", status=JobStatus.APPLIED)
    last = add_job(db_session, "last")

    result = run_cli("shortlist", first.id, applied.id, 2**31 - 1, last.id, "--note", "soon")

    assert result.exit_code == 1
    assert "status is applied" in result.output
    assert "there is no job with this ID" in result.output
    assert "Traceback" not in result.output
    assert [first.status, last.status] == [JobStatus.SHORTLISTED] * 2
    assert first.status_reason == last.status_reason == "soon"


def test_default_list_is_live_matches_in_digest_order(db_session: Session) -> None:
    maybe = add_job(db_session, "maybe", score=88, decision=FitDecision.MAYBE)
    low = add_job(db_session, "low", score=70)
    high = add_job(db_session, "high", score=85, status=JobStatus.SHORTLISTED)
    add_job(db_session, "skip", score=90, decision=FitDecision.SKIP)
    add_job(db_session, "gone", score=90, is_active=False)
    add_job(db_session, "new", status=JobStatus.NEW)
    add_job(db_session, "filtered", status=JobStatus.FILTERED_OUT)

    rows, total = list_jobs(db_session)
    limited, limited_total = list_jobs(db_session, limit=1)

    assert [row.job.id for row in rows] == [high.id, low.id, maybe.id]
    assert total == 3
    assert [row.job.id for row in limited] == [high.id]
    assert limited_total == 3


def test_a_shortlisted_job_that_was_never_scored_is_listed(db_session: Session) -> None:
    job = add_job(db_session, "override", status=JobStatus.SHORTLISTED)

    rows, _ = list_jobs(db_session)

    assert [(row.job.id, row.score, row.decision) for row in rows] == [(job.id, None, None)]


def test_filter_by_status_and_minimum_score(db_session: Session) -> None:
    high = add_job(db_session, "high", score=85)
    skipped = add_job(db_session, "skip", score=80, decision=FitDecision.SKIP)
    add_job(db_session, "low", score=60)
    mine = add_job(db_session, "mine", score=90, status=JobStatus.SHORTLISTED, is_active=False)

    scored, _ = list_jobs(db_session, status=JobStatus.SCORED, min_score=80)
    shortlisted, _ = list_jobs(db_session, status=JobStatus.SHORTLISTED)
    best, _ = list_jobs(db_session, min_score=80)

    assert [row.job.id for row in scored] == [high.id, skipped.id]
    assert [row.job.id for row in shortlisted] == [mine.id]
    assert [row.job.id for row in best] == [high.id]


def test_only_the_latest_score_is_used(db_session: Session) -> None:
    job = add_job(db_session, "one", score=90)
    add_assessment(db_session, job, 75, FitDecision.MAYBE)

    rows, total = list_jobs(db_session)

    assert [(row.score, row.decision) for row in rows] == [(75, "maybe")]
    assert total == 1


def test_cli_list_shows_a_table(db_session: Session, run_cli) -> None:
    job = add_job(db_session, "one", score=85, title="Engineer [Remote]")
    add_job(db_session, "two", score=80)

    everything = run_cli("jobs", "list")
    limited = run_cli("jobs", "list", "--limit", 1)
    shortlist_job(db_session, job.id, "great team")
    shortlisted = run_cli("jobs", "list", "--status", "shortlisted")

    assert everything.exit_code == 0, everything.output
    assert "Engineer [Remote]" in everything.output
    assert "2 of 2 jobs\n" in everything.output
    assert "Note" not in everything.output
    assert "1 of 2 jobs. Use --limit" in limited.output
    assert "great team" in shortlisted.output
    assert "Engineer two" not in shortlisted.output


def test_cli_list_with_no_matches_or_a_bad_status(run_cli) -> None:
    empty = run_cli("jobs", "list")
    bad = run_cli("jobs", "list", "--status", "nope")

    assert empty.exit_code == 0
    assert "No jobs match." in empty.output
    assert bad.exit_code == 2
