"""Mark the jobs I'm interested in, and list jobs in the terminal (S6.3)."""

from __future__ import annotations

from dataclasses import dataclass

from rich import box
from rich.table import Table
from rich.text import Text
from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from talent_radar.db.models import Assessment, FitDecision, Job, JobStatus
from talent_radar.db.repository import (
    InvalidTransition,
    latest_assessment_ids,
    transition_status,
)
from talent_radar.pipeline.assess import _all_locations

# What `jobs list` shows unless a status is given.
DEFAULT_STATUSES = (JobStatus.SCORED, JobStatus.SHORTLISTED)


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
    job = session.get(Job, job_id)
    if job is None:
        raise TrackingError(f"#{job_id}: there is no job with this ID")
    label = f"#{job.id} {job.company_name}: {job.title}"

    if job.status == JobStatus.SHORTLISTED:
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


def list_jobs(
    session: Session,
    *,
    status: JobStatus | None = None,
    min_score: int | None = None,
    limit: int = 25,
) -> tuple[list[JobRow], int]:
    """The best matching jobs, and how many matched in total.

    Without `status`: live scored and shortlisted jobs, leaving out `skip`. With it: every job
    in that status.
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
