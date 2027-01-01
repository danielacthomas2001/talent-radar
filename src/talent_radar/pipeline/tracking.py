"""Shortlist or close jobs, record applications I made myself, and list jobs (S6.3, S9.3, S14.0)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from rich import box
from rich.table import Table
from rich.text import Text
from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from talent_radar.db.models import Application, Assessment, FitDecision, Job, JobStatus
from talent_radar.db.repository import (
    InvalidTransition,
    latest_assessment_ids,
    transition_status,
)
from talent_radar.pipeline.assess import _all_locations

FOLLOW_UP_BUSINESS_DAYS = 5
DEFAULT_CHANNEL = "company site"

# What `jobs list` shows unless a status is given.
DEFAULT_STATUSES = (
    JobStatus.SCORED,
    JobStatus.SHORTLISTED,
    JobStatus.DRAFT_READY,
    JobStatus.APPROVED,
)

# Jobs I want to apply to. A finished resume doesn't change what I can do with the job.
PICKED_STATUSES = (JobStatus.SHORTLISTED, JobStatus.DRAFT_READY, JobStatus.APPROVED)

NOT_INTERESTED = "not interested"


class TrackingError(Exception):
    """The job can't be updated. The message is written for me to read."""


@dataclass(frozen=True)
class JobRow:
    job: Job
    score: int | None
    decision: str | None
    locations: list[str]


def shortlist_job(session: Session, job_id: int, note: str | None = None) -> str:
    """Shortlist a job, or update the note of one already shortlisted. Returns what happened.

    The note lives in `status_reason`, so it lasts until the job's next status change.
    """
    job, label = _find_job(session, job_id)

    if job.status in PICKED_STATUSES:
        if note is None:
            return f"{label} is already shortlisted"
        job.status_reason = note
        session.flush()
        return f"{label}: note updated"

    if job.status == JobStatus.DUPLICATE and job.canonical_job_id is not None:
        raise TrackingError(
            f"{label} is a copy of #{job.canonical_job_id}. Shortlist that one instead"
        )
    try:
        transition_status(job, JobStatus.SHORTLISTED, reason=note)
    except InvalidTransition as error:
        hint = ". Run `talent-radar score` first" if job.status == JobStatus.NEW else ""
        raise TrackingError(
            f"{label} can't be shortlisted because its status is {error.current.value}{hint}"
        ) from error
    session.flush()

    lines = [f"{label} shortlisted", f"  {job.url}"]
    if not job.is_active:
        lines.append("  Warning: this posting is no longer on the company's board")
    return "\n".join(lines)


def record_application(
    session: Session,
    job_id: int,
    *,
    channel: str | None = None,
    contact: str | None = None,
    note: str | None = None,
    applied_on: date | None = None,
) -> str:
    """Record that I applied to a job myself. Nothing is sent. Returns what happened.

    A job I hadn't shortlisted is shortlisted on the way. For a job already marked applied,
    the details given replace the saved ones.
    """
    if applied_on is not None and applied_on > date.today():
        raise TrackingError(f"{applied_on} is in the future")
    job, label = _find_job(session, job_id)

    if job.status == JobStatus.APPLIED:
        application = session.scalars(
            select(Application).where(Application.job_id == job.id).order_by(Application.id.desc())
        ).first()
        if application is None:
            raise TrackingError(f"{label} is marked applied but has no application record")
        if channel is None and contact is None and note is None and applied_on is None:
            return f"{label} is already marked applied\n  {job.status_reason}"
        outcome = "application updated"
    else:
        shortlist_note = job.status_reason if job.status in PICKED_STATUSES else None
        if job.status == JobStatus.DUPLICATE and job.canonical_job_id is not None:
            raise TrackingError(
                f"{label} is a copy of #{job.canonical_job_id}. Mark that one applied instead"
            )
        # From `draft_ready` it means I used my own resume, so the draft isn't marked approved.
        if job.status in {JobStatus.SCORED, JobStatus.FILTERED_OUT, JobStatus.DRAFT_READY}:
            transition_status(job, JobStatus.SHORTLISTED)
        # `follow_up_due` may also become `applied`, but that means I followed up (E12).
        if job.status not in {JobStatus.SHORTLISTED, JobStatus.APPROVED}:
            raise TrackingError(
                f"{label} can't be marked applied because its status is {job.status.value}"
            )
        transition_status(job, JobStatus.APPLIED)
        application = Application(job_id=job.id, channel=DEFAULT_CHANNEL, notes=shortlist_note)
        session.add(application)
        applied_on = applied_on or date.today()
        outcome = "marked applied"

    if channel is not None:
        application.channel = channel
    if contact is not None:
        application.contact_name = contact
    if note is not None:
        application.notes = note
    if applied_on is not None:
        application.applied_at = _local_noon(applied_on)
        application.next_follow_up_at = _local_noon(
            add_business_days(applied_on, FOLLOW_UP_BUSINESS_DAYS)
        )
    # Shown in the Note column of `jobs list --status applied`.
    summary = f"applied {application.applied_at.astimezone():%Y-%m-%d} ({application.channel})"
    if application.next_follow_up_at is not None:
        summary += f", follow up {application.next_follow_up_at.astimezone():%Y-%m-%d}"
    job.status_reason = summary
    session.flush()
    return f"{label}: {outcome}\n  {summary}"


def close_job(session: Session, job_id: int) -> str:
    """Close a job I'm not interested in. Returns what happened. This can't be undone.

    Only for jobs I haven't applied to, so an out-of-date page can't close an application.
    """
    job, label = _find_job(session, job_id)
    if job.status == JobStatus.CLOSED:
        return f"{label} is already closed"
    if job.status not in {JobStatus.SCORED, *PICKED_STATUSES}:
        raise TrackingError(f"{label} can't be closed because its status is {job.status.value}")
    transition_status(job, JobStatus.CLOSED, reason=NOT_INTERESTED)
    session.flush()
    return f"{label} closed"


def add_business_days(day: date, count: int) -> date:
    """The date `count` weekdays after `day`. Public holidays count as weekdays."""
    while count > 0:
        day += timedelta(days=1)
        if day.weekday() < 5:
            count -= 1
    return day


def list_jobs(
    session: Session,
    *,
    status: JobStatus | None = None,
    min_score: int | None = None,
    limit: int = 25,
) -> tuple[list[JobRow], int]:
    """The best matching jobs, and how many matched in total.

    Without `status`: live scored jobs and those I picked, leaving out `skip`.
    With it: every job in that status.
    """
    query = select(Job, Assessment.fit_score, Assessment.decision).outerjoin(
        Assessment, (Assessment.job_id == Job.id) & Assessment.id.in_(latest_assessment_ids())
    )
    if status is not None:
        query = query.where(Job.status == status)
    else:
        query = query.where(
            Job.status.in_(DEFAULT_STATUSES),
            Job.is_active.is_(True),
            Assessment.decision.is_distinct_from(FitDecision.SKIP),
        )
    if min_score is not None:
        query = query.where(Assessment.fit_score >= min_score)

    total = session.scalar(select(func.count()).select_from(query.subquery())) or 0
    rows = session.execute(
        query.order_by(
            case(
                (Assessment.decision == FitDecision.APPLY, 0),
                (Assessment.decision == FitDecision.MAYBE, 1),
                else_=2,
            ),
            Assessment.fit_score.desc().nulls_last(),
            func.coalesce(Job.posted_at, Job.first_seen_at).desc(),
            Job.id,
        ).limit(limit)
    ).all()
    return [
        JobRow(job, score, decision.value if decision else None, _all_locations(session, job))
        for job, score, decision in rows
    ], total


def _find_job(session: Session, job_id: int) -> tuple[Job, str]:
    """The job, and how to name it in messages."""
    job = session.get(Job, job_id)
    if job is None:
        raise TrackingError(f"#{job_id}: there is no job with this ID")
    return job, f"#{job.id} {job.company_name}: {job.title}"


def _local_noon(day: date) -> datetime:
    """Noon where I am, so the date stays the same in nearby time zones."""
    return datetime.combine(day, time(12)).astimezone()


def jobs_table(rows: list[JobRow]) -> Table:
    """A terminal table. Notes and filter reasons get a column when any job has one."""
    with_notes = any(row.job.status_reason for row in rows)
    table = Table(box=box.SIMPLE_HEAD, pad_edge=False)
    table.add_column("ID", justify="right", no_wrap=True)
    table.add_column("Score", justify="right", no_wrap=True)
    table.add_column("Fit", no_wrap=True)
    table.add_column("Status", no_wrap=True)
    table.add_column("Company", no_wrap=True)
    for name in ("Title", "Location", *(["Note"] if with_notes else [])):
        table.add_column(name, overflow="fold")
    for row in rows:
        job = row.job
        status = job.status.value if job.is_active else f"{job.status.value} (off board)"
        cells = [
            str(job.id),
            "-" if row.score is None else str(row.score),
            row.decision or "-",
            status,
            job.company_name,
            job.title,
            "; ".join(row.locations) or "-",
        ]
        if with_notes:
            cells.append(job.status_reason or "")
        # Text, not str: rich would read "[Remote]" in a title as formatting.
        table.add_row(*(Text(cell) for cell in cells))
    return table
