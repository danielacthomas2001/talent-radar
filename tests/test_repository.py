"""S1.3: job repository and status transition rules."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from talent_radar.db.models import Job, JobStatus, RemoteType
from talent_radar.db.repository import (
    ALLOWED_TRANSITIONS,
    TERMINAL_STATUSES,
    InvalidTransition,
    get_jobs_by_status,
    transition_status,
    upsert_job,
)


def make_job(**overrides: object) -> Job:
    values: dict[str, object] = {
        "company_name": "Acme Labs",
        "source": "greenhouse",
        "source_job_id": "gh-repo-1",
        "url": "https://boards.greenhouse.io/acmelabs/jobs/1",
        "title": "Backend Engineer",
        "location": "New York, NY",
        "remote_type": RemoteType.HYBRID,
        "description_text": "Build APIs.",
        "dedupe_key": "acme labs|backend engineer|new york, ny",
        "description_hash": "a" * 64,
        "status": JobStatus.NEW,
    }
    values.update(overrides)
    return Job(**values)  # type: ignore[arg-type]


def _allowed_pairs() -> list[tuple[JobStatus, JobStatus]]:
    return [
        (current, new_status)
        for current, targets in ALLOWED_TRANSITIONS.items()
        for new_status in sorted(targets, key=lambda status: status.value)
    ]


@pytest.mark.parametrize(("current", "new_status"), _allowed_pairs())
def test_every_allowed_transition(current: JobStatus, new_status: JobStatus) -> None:
    job = make_job(status=current, status_reason="previous")
    reason = "because" if new_status in {JobStatus.FILTERED_OUT, JobStatus.ERRORED} else None

    transition_status(job, new_status, reason=reason)

    assert job.status == new_status
    assert job.status_reason == reason


@pytest.mark.parametrize(
    ("current", "new_status"),
    [
        (JobStatus.NEW, JobStatus.APPLIED),
        (JobStatus.NEW, JobStatus.SHORTLISTED),
        (JobStatus.CLOSED, JobStatus.SCORED),
        (JobStatus.CLOSED, JobStatus.NEW),
        (JobStatus.DUPLICATE, JobStatus.SCORED),
        (JobStatus.DUPLICATE, JobStatus.CLOSED),
        (JobStatus.SCORED, JobStatus.NEW),
        (JobStatus.APPLIED, JobStatus.APPROVED),
        (JobStatus.REPLIED, JobStatus.APPLIED),
        (JobStatus.SHORTLISTED, JobStatus.APPROVED),
    ],
)
def test_disallowed_transitions_raise(current: JobStatus, new_status: JobStatus) -> None:
    job = make_job(status=current)
    with pytest.raises(InvalidTransition) as exc_info:
        transition_status(job, new_status)
    assert exc_info.value.current == current
    assert exc_info.value.new_status == new_status
    assert job.status == current


def test_terminal_statuses_have_no_outgoing_transitions() -> None:
    assert frozenset({JobStatus.CLOSED}) == TERMINAL_STATUSES
    for status in TERMINAL_STATUSES:
        assert ALLOWED_TRANSITIONS[status] == frozenset()


def test_duplicate_can_only_reopen() -> None:
    assert ALLOWED_TRANSITIONS[JobStatus.DUPLICATE] == frozenset({JobStatus.NEW})


def test_every_other_status_can_close() -> None:
    for status in JobStatus:
        if status in TERMINAL_STATUSES or status == JobStatus.DUPLICATE:
            continue
        assert JobStatus.CLOSED in ALLOWED_TRANSITIONS[status]


def test_allowed_transitions_cover_every_status() -> None:
    assert set(ALLOWED_TRANSITIONS) == set(JobStatus)


@pytest.mark.db
def test_upsert_job_inserts_then_updates_same_source_key(db_session: Session) -> None:
    first = make_job(
        source="lever",
        source_job_id="lev-9",
        title="Backend Engineer",
        description_text="v1",
        description_hash="1" * 64,
        status=JobStatus.SCORED,
        status_reason=None,
    )
    saved = upsert_job(db_session, first)
    db_session.flush()
    job_id = saved.id
    first_seen = saved.first_seen_at

    later = make_job(
        source="lever",
        source_job_id="lev-9",
        title="Backend Engineer II",
        description_text="v2",
        description_hash="2" * 64,
        url="https://example.com/jobs/9",
        location="Remote",
        remote_type=RemoteType.REMOTE,
        status=JobStatus.NEW,  # must not overwrite existing status
        status_reason="ignored",
    )
    updated = upsert_job(db_session, later)
    db_session.flush()
    db_session.refresh(updated)

    assert updated.id == job_id
    assert updated.title == "Backend Engineer II"
    assert updated.description_text == "v2"
    assert updated.description_hash == "2" * 64
    assert updated.url == "https://example.com/jobs/9"
    assert updated.location == "Remote"
    assert updated.remote_type == RemoteType.REMOTE
    assert updated.status == JobStatus.SCORED
    assert updated.status_reason is None
    assert updated.first_seen_at == first_seen
    assert updated.last_seen_at >= first_seen

    count = db_session.scalar(
        select(func.count())
        .select_from(Job)
        .where(Job.source == "lever", Job.source_job_id == "lev-9")
    )
    assert count == 1


@pytest.mark.db
def test_get_jobs_by_status(db_session: Session) -> None:
    older = make_job(source_job_id="a", status=JobStatus.SCORED)
    newer = make_job(source_job_id="b", status=JobStatus.SCORED)
    other = make_job(source_job_id="c", status=JobStatus.NEW)
    db_session.add_all([older, newer, other])
    db_session.flush()

    # Force ordering: older first_seen_at before newer.
    older.first_seen_at = datetime.now(UTC) - timedelta(hours=1)
    newer.first_seen_at = datetime.now(UTC)
    db_session.flush()

    scored = get_jobs_by_status(db_session, JobStatus.SCORED)
    assert [job.source_job_id for job in scored] == ["a", "b"]
    assert get_jobs_by_status(db_session, JobStatus.SHORTLISTED) == []
