"""S6.1: choosing, recording and rendering the daily digest."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.orm import Session
from syrupy.assertion import SnapshotAssertion

from talent_radar.db.models import (
    Assessment,
    Draft,
    DraftStatus,
    DraftType,
    FitDecision,
    Job,
    JobStatus,
    LevelEstimate,
    Run,
    RunKind,
)
from talent_radar.pipeline.digest import (
    Digest,
    DigestDraft,
    DigestJob,
    _first_sentence,
    build_digest,
    record_digest,
    render_html,
    render_markdown,
)

# Midday UTC, so the local date is the same in every US and European time zone.
NOW = datetime(2026, 12, 28, 15, tzinfo=UTC)
EMPTY = Digest(
    built_at=NOW,
    jobs=[],
    more_jobs=0,
    drafts=[],
    filtered={},
    budget_reached=False,
    waiting_to_score=0,
)
FULL = Digest(
    built_at=NOW,
    jobs=[
        DigestJob(
            job_id=12,
            company="Acme & Sons",
            title="Backend Engineer [Platform]",
            url="https://example.com/jobs/12?a=1&b=(2)",
            score=84,
            decision="apply",
            reason="Strong Python and <LLM> tooling match.",
            caveats=[],
            locations=["New York, NY", "Chicago | Austin"],
        ),
        DigestJob(
            job_id=15,
            company="Globex",
            title="Forward Deployed Engineer",
            url="https://example.com/jobs/15",
            score=88,
            decision="maybe",
            reason="Strong agent experience.",
            caveats=["asks for 3+ years", "public sector"],
            locations=[],
        ),
    ],
    more_jobs=1078,
    drafts=[DigestDraft(3, "resume", "Initech", "AI Engineer")],
    filtered={"title": 7816, "location": 590, "exclude_phrases": 1},
    budget_reached=True,
    waiting_to_score=606,
)


def add_job(session: Session, name: str, **overrides: object) -> Job:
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
    return job


def assess(
    session: Session, job: Job, score: int, decision: FitDecision = FitDecision.APPLY
) -> None:
    session.add(
        Assessment(
            job_id=job.id,
            model="fake",
            prompt_version="assess_v1",
            fit_score=score,
            decision=decision,
            decision_reasons=["asks for 3+ years"] if decision == FitDecision.MAYBE else [],
            matches=[],
            gaps=[],
            red_flags=[],
            level_estimate=LevelEstimate.JUNIOR,
            reasoning="Strong Python match. No Rust.",
            tokens_in=1,
            tokens_out=1,
            cost_usd=0,
        )
    )
    session.flush()


def add_score_run(session: Session, started_at: datetime, **counts: int) -> None:
    session.add(Run(kind=RunKind.SCORE, started_at=started_at, counts=counts, errors=[]))
    session.flush()


def ids(digest: Digest) -> list[int]:
    return [job.job_id for job in digest.jobs]


@pytest.mark.parametrize("digest", [FULL, EMPTY], ids=["full", "empty"])
def test_html_snapshot(digest: Digest, snapshot: SnapshotAssertion) -> None:
    assert render_html(digest) == snapshot


@pytest.mark.parametrize("digest", [FULL, EMPTY], ids=["full", "empty"])
def test_markdown_snapshot(digest: Digest, snapshot: SnapshotAssertion) -> None:
    assert render_markdown(digest) == snapshot


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Strong match. Weak on Rust.", "Strong match."),
        ("Fits U.S. Government work, e.g. Python APIs. Gaps.", None),
        ("About 1.3 years of work.\nMore.", "About 1.3 years of work."),
        ("No full stop", "No full stop"),
        ("", ""),
    ],
)
def test_first_sentence(text: str, expected: str | None) -> None:
    assert _first_sentence(text) == (
        expected if expected is not None else "Fits U.S. Government work, e.g. Python APIs."
    )


@pytest.mark.db
def test_apply_comes_first_then_score_and_the_rest_are_counted(db_session: Session) -> None:
    low = add_job(db_session, "low")
    maybe = add_job(db_session, "maybe")
    high = add_job(db_session, "high")
    assess(db_session, low, 71)
    assess(db_session, maybe, 88, FitDecision.MAYBE)
    assess(db_session, high, 84)

    digest = build_digest(db_session, top_n=2)
    everything = build_digest(db_session, top_n=10)

    assert ids(digest) == [high.id, low.id]
    assert digest.more_jobs == 1
    assert ids(everything) == [high.id, low.id, maybe.id]
    assert everything.more_jobs == 0
    assert everything.jobs[0].reason == "Strong Python match."
    assert everything.jobs[2].caveats == ["asks for 3+ years"]


@pytest.mark.db
def test_inactive_skipped_and_acted_on_jobs_never_appear(db_session: Session) -> None:
    assess(db_session, add_job(db_session, "inactive", is_active=False), 90)
    assess(db_session, add_job(db_session, "skip"), 90, FitDecision.SKIP)
    assess(db_session, add_job(db_session, "mine", status=JobStatus.SHORTLISTED), 90)

    digest = build_digest(db_session, top_n=10)

    assert digest.jobs == []
    assert digest.more_jobs == 0


@pytest.mark.db
def test_only_the_latest_assessment_counts(db_session: Session) -> None:
    dropped = add_job(db_session, "dropped")
    assess(db_session, dropped, 90)
    assess(db_session, dropped, 40, FitDecision.SKIP)
    raised = add_job(db_session, "raised")
    assess(db_session, raised, 40, FitDecision.SKIP)
    assess(db_session, raised, 75)

    digest = build_digest(db_session, top_n=10)

    assert [(job.job_id, job.score) for job in digest.jobs] == [(raised.id, 75)]


@pytest.mark.db
def test_jobs_are_shown_once_and_leftovers_carry_over(db_session: Session) -> None:
    first = add_job(db_session, "first")
    second = add_job(db_session, "second")
    assess(db_session, first, 90)
    assess(db_session, second, 80)

    unsent = build_digest(db_session, top_n=1, now=NOW)
    sent = build_digest(db_session, top_n=1, now=NOW)
    run = record_digest(db_session, sent)
    following = build_digest(db_session, top_n=1)
    record_digest(db_session, following)

    assert ids(unsent) == ids(sent) == [first.id]
    assert run.kind == RunKind.DIGEST
    assert run.started_at == NOW
    assert run.finished_at is not None
    assert ids(following) == [second.id]
    assert ids(build_digest(db_session, top_n=1)) == []


@pytest.mark.db
def test_live_grouped_locations_are_listed(db_session: Session) -> None:
    job = add_job(db_session, "main")
    assess(db_session, job, 80)
    group = {"status": JobStatus.DUPLICATE, "canonical_job_id": job.id}
    add_job(db_session, "live", location="Chicago", **group)
    add_job(db_session, "gone", location="Miami", is_active=False, **group)

    digest = build_digest(db_session, top_n=10)

    assert digest.jobs[0].locations == ["New York, NY", "Chicago"]


@pytest.mark.db
def test_filter_counts_add_up_since_the_last_digest(db_session: Session) -> None:
    add_score_run(db_session, NOW - timedelta(days=2), rule_title=100)
    record_digest(db_session, build_digest(db_session, top_n=1, now=NOW - timedelta(days=1)))
    add_score_run(db_session, NOW - timedelta(hours=2), rule_title=3, rule_location=5, checked=9)
    add_score_run(db_session, NOW - timedelta(hours=1), rule_title=1, rule_salary=0)

    digest = build_digest(db_session, top_n=1, now=NOW)

    assert digest.filtered == {"location": 5, "title": 4}


@pytest.mark.db
def test_budget_note_follows_the_latest_finished_scoring(db_session: Session) -> None:
    add_job(db_session, "waiting", status=JobStatus.NEW)
    add_job(db_session, "closed", status=JobStatus.NEW, is_active=False)
    add_score_run(db_session, NOW - timedelta(hours=3), budget_reached=1)
    add_score_run(db_session, NOW - timedelta(hours=2), rule_title=1)  # killed while scoring

    stopped = build_digest(db_session, top_n=1, now=NOW)
    add_score_run(db_session, NOW - timedelta(hours=1), budget_reached=0)
    caught_up = build_digest(db_session, top_n=1, now=NOW)

    assert stopped.budget_reached
    assert stopped.waiting_to_score == 1
    assert not caught_up.budget_reached


@pytest.mark.db
def test_only_open_drafts_on_live_jobs_are_listed(db_session: Session) -> None:
    ready = JobStatus.DRAFT_READY
    jobs = [
        add_job(db_session, "waiting", status=ready),
        add_job(db_session, "rejected", status=ready),
        add_job(db_session, "inactive", status=ready, is_active=False),
        add_job(db_session, "closed", status=JobStatus.CLOSED),
        add_job(db_session, "not fact-checked", status=JobStatus.SHORTLISTED),
    ]
    for job in jobs:
        status = DraftStatus.REJECTED if job is jobs[1] else DraftStatus.DRAFT
        db_session.add(Draft(job_id=job.id, type=DraftType.RESUME, content={}, status=status))
    db_session.flush()

    digest = build_digest(db_session, top_n=1)

    assert [draft.title for draft in digest.drafts] == ["Engineer waiting"]


@pytest.mark.db
def test_empty_database_gives_a_short_digest(db_session: Session) -> None:
    digest = build_digest(db_session, top_n=10)

    assert "No new matches." in render_markdown(digest)
    assert "No new matches." in render_html(digest)


def test_only_web_addresses_become_links() -> None:
    digest = replace(FULL, jobs=[replace(FULL.jobs[0], url="javascript:alert(1)")])

    assert "javascript:" not in render_html(digest)
    assert "javascript:" not in render_markdown(digest)
    assert "Backend Engineer" in render_html(digest)


def test_problems_from_a_daily_run_are_shown_and_escaped() -> None:
    digest = replace(EMPTY, problems=["The ingest stage failed: <b>offline</b>"])

    assert "The ingest stage failed: &lt;b&gt;offline&lt;/b&gt;" in render_html(digest)
    assert r"- The ingest stage failed: \<b\>offline\</b\>" in render_markdown(digest)


def _digest_order(session: Session, jobs: dict[str, tuple[int, int, FitDecision]]) -> list[str]:
    """Titles in digest order, for jobs given as name -> (score, days since posted, decision)."""
    for name, (score, days, decision) in jobs.items():
        job = add_job(session, name, title=name, posted_at=NOW - timedelta(days=days))
        assess(session, job, score, decision)
    session.flush()
    return [job.title for job in build_digest(session, top_n=10, now=NOW).jobs]


@pytest.mark.db
def test_apply_comes_before_maybe_up_to_90_days(db_session: Session) -> None:
    jobs = {
        "fresh maybe": (88, 0, FitDecision.MAYBE),
        "older apply": (70, 90, FitDecision.APPLY),
    }
    assert _digest_order(db_session, jobs) == ["older apply", "fresh maybe"]


@pytest.mark.db
def test_old_jobs_go_below_all_newer_ones_but_are_kept(db_session: Session) -> None:
    jobs = {
        "over a year, apply": (99, 366, FitDecision.APPLY),
        "within a year, maybe": (50, 365, FitDecision.MAYBE),
        "within a year, apply": (70, 91, FitDecision.APPLY),
        "within 90 days, maybe": (50, 90, FitDecision.MAYBE),
    }
    assert _digest_order(db_session, jobs) == [
        "within 90 days, maybe",
        "within a year, apply",
        "within a year, maybe",
        "over a year, apply",
    ]


@pytest.mark.db
@pytest.mark.parametrize("decision", [FitDecision.APPLY, FitDecision.MAYBE])
def test_recency_outweighs_score_within_a_decision(
    db_session: Session, decision: FitDecision
) -> None:
    jobs = {
        "old, best score": (90, 60, decision),
        "older, same score": (72, 90, decision),
        "fresh, lower score": (72, 1, decision),
        "fresh, higher score": (80, 1, decision),
    }
    assert _digest_order(db_session, jobs) == [
        "fresh, higher score",
        "fresh, lower score",
        "old, best score",
        "older, same score",
    ]


@pytest.mark.db
def test_a_much_better_score_beats_a_few_days(db_session: Session) -> None:
    jobs = {
        "today": (70, 0, FitDecision.APPLY),
        "two days ago": (90, 2, FitDecision.APPLY),
    }
    assert _digest_order(db_session, jobs) == ["two days ago", "today"]


@pytest.mark.db
def test_recency_uses_first_seen_without_a_posting_date_and_ignores_future_dates(
    db_session: Session,
) -> None:
    seen = add_job(db_session, "seen", title="seen", first_seen_at=NOW - timedelta(days=30))
    future = add_job(db_session, "future", title="future", posted_at=NOW + timedelta(days=30))
    today = add_job(db_session, "today", title="today", posted_at=NOW)
    for job, score in ((seen, 80), (future, 70), (today, 75)):
        assess(db_session, job, score)
    db_session.flush()

    digest = build_digest(db_session, top_n=10, now=NOW)

    assert [job.title for job in digest.jobs] == ["today", "future", "seen"]
