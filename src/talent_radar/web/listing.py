"""What each tab of the jobs page shows. Only reads."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum

from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from talent_radar.db.models import Application, Assessment, DraftStatus, FitDecision, Job, JobStatus
from talent_radar.db.repository import latest_assessment_ids
from talent_radar.pipeline.assess import _all_locations
from talent_radar.pipeline.digest import _WEB_URL, _first_sentence, match_order
from talent_radar.pipeline.drafts import current_draft
from talent_radar.pipeline.factcheck import Action, VerifierReport
from talent_radar.pipeline.tailor import DraftContent
from talent_radar.pipeline.tracking import PICKED_STATUSES, _find_job


class Tab(StrEnum):
    MATCHES = "matches"
    SHORTLISTED = "shortlisted"
    APPLIED = "applied"


_STATUS = {
    Tab.MATCHES: (JobStatus.SCORED,),
    Tab.SHORTLISTED: PICKED_STATUSES,
    Tab.APPLIED: (JobStatus.APPLIED,),
}
_RESUME_STATE = {JobStatus.DRAFT_READY: "draft ready", JobStatus.APPROVED: "resume approved"}


@dataclass(frozen=True)
class Change:
    """Something the checks did to a sentence, or a warning about one."""

    what: str  # such as "Rewritten in summary"
    before: str | None
    after: str | None
    why: list[str]


@dataclass(frozen=True)
class ResumeCard:
    draft_id: int
    approved: bool
    page_count: int | None  # None on a draft made before S8.8; approval checks it anyway
    changes: list[Change]
    warnings: list[Change]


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
    resume_state: str | None  # shown as a tag
    resume: ResumeCard | None
    can_generate: bool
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


def get_card(session: Session, job_id: int) -> JobCard:
    """One job's card, whatever its status."""
    job, _ = _find_job(session, job_id)
    assessment = session.scalars(
        select(Assessment).where(Assessment.job_id == job_id).order_by(Assessment.id.desc())
    ).first()
    application = session.scalars(
        select(Application).where(Application.job_id == job_id).order_by(Application.id.desc())
    ).first()
    return _card(session, job, assessment, application)


def _resume_card(session: Session, job_id: int) -> ResumeCard | None:
    draft = current_draft(session, job_id)
    if draft is None:
        return None
    try:
        content = DraftContent.model_validate(draft.content)
        report = VerifierReport.model_validate(draft.verifier_report)
    except ValidationError:
        return None  # not fact-checked, or from a version that stored it differently
    fit = content.page_fit
    changes = [
        Change(
            f"{item.action.value.capitalize()} in {item.where}",
            item.original,
            item.text,
            item.reasons,
        )
        for item in report.sentences
        if item.action != Action.KEPT
    ]
    warnings = [
        Change(f"Look again at {item.where}", item.text, None, item.warnings)
        for item in report.sentences
        if item.warnings
    ]
    warnings += [Change(note, None, None, []) for note in report.notes]
    if fit is not None:
        changes += [
            Change(f"Removed from {item.where} to fit one page", item.text, None, [])
            for item in fit.removed
        ]
        changes += [
            Change(f"Added to {item.where} to fill the page", None, item.text, [])
            for item in fit.added
        ]
        warnings += [Change(note, None, None, []) for note in fit.notes]
    return ResumeCard(
        draft_id=draft.id,
        approved=draft.status == DraftStatus.APPROVED,
        page_count=fit.page_count if fit is not None else None,
        changes=changes,
        warnings=warnings,
    )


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
        resume_state=_RESUME_STATE.get(job.status),
        resume=_resume_card(session, job.id),
        can_generate=job.is_active and job.status in {JobStatus.SCORED, *PICKED_STATUSES},
        status_note=job.status_reason,
        contact=application.contact_name if application else None,
        application_note=application.notes if application else None,
    )
