"""What each tab of the jobs page shows. Only reads."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from talent_radar.db.models import Application, Assessment, FitDecision, Job, JobStatus
from talent_radar.db.repository import latest_assessment_ids
from talent_radar.pipeline.assess import _all_locations
from talent_radar.pipeline.digest import _WEB_URL, _first_sentence, match_order
from talent_radar.pipeline.tracking import PICKED_STATUSES


class Tab(StrEnum):
    MATCHES = "matches"
    SHORTLISTED = "shortlisted"
    APPLIED = "applied"


_STATUS = {
    Tab.MATCHES: (JobStatus.SCORED,),
    Tab.SHORTLISTED: PICKED_STATUSES,
    Tab.APPLIED: (JobStatus.APPLIED,),
}


@dataclass(frozen=True)
class JobCard:
    job_id: int
    company: str
    title: str
    link: str | None  # only a plain web address becomes clickable
    score: int | None  # a job shortlisted from `filtered_out` was never scored
    decision: str | None
    reason: str | None
    caveats: list[str]
    locations: list[str]
    posted: datetime | None
    on_board: bool
    draft_ready: bool
    status_note: str | None  # the shortlist note, or a summary of the application
    contact: str | None
    application_note: str | None


def list_tab(
    session: Session,
    tab: Tab,
    *,
    min_score: int | None = None,
    limit: int = 50,
    now: datetime | None = None,
) -> tuple[list[JobCard], int]:
    """The first `limit` jobs in a tab, and how many it has in total.

    Matches leaves out `skip` and postings that left the board. The other tabs keep every job,
    since I've already acted on those.
    """
    latest_applications = select(func.max(Application.id)).group_by(Application.job_id)
    query = (
        select(Job, Assessment, Application)
        .outerjoin(
            Assessment, (Assessment.job_id == Job.id) & Assessment.id.in_(latest_assessment_ids())
        )
        .outerjoin(
            Application, (Application.job_id == Job.id) & Application.id.in_(latest_applications)
        )
        .where(Job.status.in_(_STATUS[tab]))
    )
    if tab == Tab.MATCHES:
        query = query.where(Job.is_active.is_(True), Assessment.decision != FitDecision.SKIP)
    if min_score is not None:
        query = query.where(Assessment.fit_score >= min_score)
    total = session.scalar(select(func.count()).select_from(query.subquery())) or 0

    if tab == Tab.APPLIED:
        order = [Application.applied_at.desc().nulls_last()]
    else:
        order = match_order(now or datetime.now(UTC))
    rows = session.execute(query.order_by(*order, Job.id).limit(limit)).all()
    return [_card(session, *row) for row in rows], total


def _card(
    session: Session, job: Job, assessment: Assessment | None, application: Application | None
) -> JobCard:
    return JobCard(
        job_id=job.id,
        company=job.company_name,
        title=job.title,
        link=job.url if _WEB_URL.fullmatch(job.url) else None,
        score=assessment.fit_score if assessment else None,
        decision=assessment.decision.value if assessment else None,
        reason=_first_sentence(assessment.reasoning) if assessment else None,
        caveats=list(assessment.decision_reasons or []) if assessment else [],
        locations=_all_locations(session, job),
        posted=job.posted_at.astimezone() if job.posted_at else None,
        on_board=job.is_active,
        draft_ready=job.status == JobStatus.DRAFT_READY,
        status_note=job.status_reason,
        contact=application.contact_name if application else None,
        application_note=application.notes if application else None,
    )
