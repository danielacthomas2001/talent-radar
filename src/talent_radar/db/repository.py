"""Job persistence helpers and status transition rules.

`ALLOWED_TRANSITIONS` copies PROJECT_PLAN.md §4 exactly. Every status change must go
through `transition_status()`.
"""

from sqlalchemy import Select, func, select
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.orm import Session

from talent_radar.db.models import Assessment, Job, JobStatus

# Explicit rows from PROJECT_PLAN.md §4 (before the "→ closed" rule).
_EXPLICIT_TRANSITIONS: dict[JobStatus, frozenset[JobStatus]] = {
    JobStatus.NEW: frozenset(
        {
            JobStatus.FILTERED_OUT,
            JobStatus.DUPLICATE,
            JobStatus.SCORED,
            JobStatus.ERRORED,
        }
    ),
    JobStatus.ERRORED: frozenset({JobStatus.NEW}),
    JobStatus.FILTERED_OUT: frozenset({JobStatus.NEW, JobStatus.SHORTLISTED}),
    JobStatus.SCORED: frozenset({JobStatus.SHORTLISTED}),
    JobStatus.SHORTLISTED: frozenset({JobStatus.DRAFT_READY, JobStatus.APPLIED}),
    JobStatus.DRAFT_READY: frozenset({JobStatus.APPROVED, JobStatus.SHORTLISTED}),
    JobStatus.APPROVED: frozenset({JobStatus.APPLIED, JobStatus.SHORTLISTED}),
    JobStatus.APPLIED: frozenset({JobStatus.REPLIED, JobStatus.FOLLOW_UP_DUE}),
    JobStatus.FOLLOW_UP_DUE: frozenset({JobStatus.APPLIED, JobStatus.REPLIED}),
    JobStatus.DUPLICATE: frozenset({JobStatus.NEW}),
}

TERMINAL_STATUSES: frozenset[JobStatus] = frozenset({JobStatus.CLOSED})
_NOT_CLOSABLE = TERMINAL_STATUSES | {JobStatus.DUPLICATE}

# I've already made a decision about these jobs, so a repost of one is still a duplicate.
ACTED_ON_STATUSES: frozenset[JobStatus] = frozenset(
    {
        JobStatus.SHORTLISTED,
        JobStatus.DRAFT_READY,
        JobStatus.APPROVED,
        JobStatus.APPLIED,
        JobStatus.REPLIED,
        JobStatus.FOLLOW_UP_DUE,
        JobStatus.CLOSED,
    }
)

ALLOWED_TRANSITIONS: dict[JobStatus, frozenset[JobStatus]] = {
    status: _EXPLICIT_TRANSITIONS.get(status, frozenset())
    | (frozenset() if status in _NOT_CLOSABLE else {JobStatus.CLOSED})
    for status in JobStatus
}

# Posting fields refreshed on re-ingest. Status / first_seen_at / canonical stay put.
_UPSERT_UPDATE_FIELDS: tuple[str, ...] = (
    "company_id",
    "company_name",
    "url",
    "title",
    "location",
    "remote_type",
    "salary_min",
    "salary_max",
    "description_text",
    "posted_at",
    "is_active",
    "dedupe_key",
    "description_hash",
)


class InvalidTransition(Exception):
    """Raised when `transition_status` is asked to make a move the §4 table forbids."""

    def __init__(self, current: JobStatus, new_status: JobStatus) -> None:
        self.current = current
        self.new_status = new_status
        super().__init__(f"Invalid job status transition: {current.value!r} → {new_status.value!r}")


def transition_status(job: Job, new_status: JobStatus, reason: str | None = None) -> Job:
    """Move `job` to `new_status` if allowed; store `reason` in `status_reason`."""
    allowed = ALLOWED_TRANSITIONS[job.status]
    if new_status not in allowed:
        raise InvalidTransition(job.status, new_status)
    job.status = new_status
    job.status_reason = reason
    return job


def get_jobs_by_status(session: Session, status: JobStatus) -> list[Job]:
    """Return jobs in `status`, oldest `first_seen_at` first."""
    statement = (
        select(Job).where(Job.status == status).order_by(Job.first_seen_at.asc(), Job.id.asc())
    )
    return list(session.scalars(statement).all())


def latest_assessment_ids() -> Select[tuple[int]]:
    """Selects each job's newest assessment. `--rescore` keeps the older ones."""
    return select(func.max(Assessment.id)).group_by(Assessment.job_id)


def upsert_job(session: Session, job: Job) -> Job:
    """Insert `job`, or update the existing row with the same (`source`, `source_job_id`).

    On update: refreshes posting fields and `last_seen_at`. Does not change `status`,
    `status_reason`, `first_seen_at`, or `canonical_job_id`.
    """
    existing = session.scalar(
        select(Job).where(
            Job.source == job.source,
            Job.source_job_id == job.source_job_id,
        )
    )
    if existing is None:
        session.add(job)
        session.flush()
        return job

    # Only copy attributes the caller set on `job`. Column defaults on a transient
    # instance are unset (None) until flush; blindly copying them would null out
    # fields like `is_active` on the existing row.
    incoming = sa_inspect(job).dict
    for field in _UPSERT_UPDATE_FIELDS:
        if field in incoming:
            setattr(existing, field, incoming[field])
    existing.last_seen_at = func.now()
    session.flush()
    return existing
