"""Preview, approve and download a job's tailored resume (S14.5). Nothing here sends anything."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterator
from dataclasses import asdict

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from talent_radar.config import Settings
from talent_radar.db.models import Draft, DraftStatus, DraftType, JobStatus
from talent_radar.db.repository import transition_status
from talent_radar.pipeline.tailor import DraftContent
from talent_radar.pipeline.tracking import TrackingError, _find_job
from talent_radar.pipeline.verify import Verdict, check_resume
from talent_radar.profile import ExperienceBank
from talent_radar.render.pdf import render_resume
from talent_radar.resume import AssembledResume, ResumeError, assemble_resume


class DraftError(TrackingError):
    """The draft can't be used. The message is written for me to read."""


def current_draft(session: Session, job_id: int) -> Draft | None:
    """The job's newest resume that hasn't been rejected or replaced."""
    return session.scalars(
        select(Draft)
        .where(
            Draft.job_id == job_id,
            Draft.type == DraftType.RESUME,
            Draft.status != DraftStatus.REJECTED,
        )
        .order_by(Draft.id.desc())
    ).first()


def preview_pdf(session: Session, bank: ExperienceBank, job_id: int) -> bytes:
    """The job's draft as a PDF with a DRAFT watermark, because a browser can save a preview."""
    _, label = _find_job(session, job_id)
    draft = current_draft(session, job_id)
    if draft is None:
        raise DraftError(f"{label} has no resume yet")
    return render_resume(_assemble(bank, _content(draft, label), label), draft=True).pdf


def approve_draft(
    session: Session, settings: Settings, bank: ExperienceBank, job_id: int, draft_id: int
) -> str:
    """Approve the draft I looked at, and save its PDF. Returns what happened.

    The bank may have changed since the draft was written, so the rules and the page count are
    checked again. Refuses a draft that was never fact-checked.
    """
    job, label = _find_job(session, job_id)
    session.refresh(job, with_for_update=True)
    draft = current_draft(session, job_id)
    if draft is None or draft.id != draft_id:
        raise DraftError(f"{label}: this isn't the newest draft. Reload the page to see it")
    if draft.status == DraftStatus.APPROVED:
        return f"{label}: resume already approved"
    if job.status != JobStatus.DRAFT_READY:
        raise DraftError(
            f"{label}: its resume can't be approved because its status is {job.status.value}"
        )
    content = _content(draft, label)
    if draft.verifier_report is None:
        raise DraftError(f"{label}: this draft was never fact-checked. Generate it again")

    again = "Fix the experience bank or generate the resume again"
    problems = [
        f'"{sentence.text}": {finding.reason}'
        for sentence in check_resume(bank, content.resume).sentences
        for finding in sentence.findings
        if finding.verdict == Verdict.FAIL
    ]
    if problems:
        raise DraftError(f"{label}: not approved. {'; '.join(problems)}. {again}")
    page = _assemble(bank, content, label)
    terms = bank.confidential_terms()
    if any(term.found_in(text) for text in _texts(asdict(page)) for term in terms):
        raise DraftError(f"{label}: not approved, because it contains a confidential name. {again}")
    rendered = render_resume(page)
    if not rendered.fits_one_page:
        raise DraftError(
            f"{label}: not approved, because it's {rendered.page_count} pages. "
            "Generate the resume again"
        )

    path = settings.output_dir / "resumes" / f"{file_slug(label)}.pdf"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(rendered.pdf)
    draft.rendered_path = str(path.relative_to(settings.project_root))
    draft.status = DraftStatus.APPROVED
    # Passing the note on keeps it visible on the job.
    transition_status(job, JobStatus.APPROVED, reason=job.status_reason)
    session.flush()
    return f"{label}: resume approved"


def approved_resume(
    session: Session, settings: Settings, bank: ExperienceBank, job_id: int
) -> tuple[bytes, str]:
    """The saved PDF of an approved resume, and the name to download it as."""
    job, label = _find_job(session, job_id)
    draft = current_draft(session, job_id)
    if draft is None or draft.status != DraftStatus.APPROVED or draft.rendered_path is None:
        raise DraftError(f"{label}: its resume isn't approved yet")
    try:
        pdf = (settings.project_root / draft.rendered_path).read_bytes()
    except FileNotFoundError:
        raise DraftError(f"{label}: the file {draft.rendered_path} is gone") from None
    return pdf, f"{_plain(bank.person.name)}_Resume_{_plain(job.company_name)}.pdf"


def file_slug(label: str) -> str:
    """Such as `4608-ramp-software-engineer`. A label starts with the job number, so it's unique."""
    return re.sub(r"[^a-z0-9]+", "-", _ascii(label).lower()).strip("-")[:80].rstrip("-")


def _texts(value: object) -> Iterator[str]:
    """Every piece of text in nested dicts and lists."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _texts(item)
    elif isinstance(value, list | tuple):
        for item in value:
            yield from _texts(item)


def _plain(text: str) -> str:
    """Letters and digits joined by `_`, for a file name others will see."""
    return "_".join(re.findall(r"[A-Za-z0-9]+", _ascii(text))) or "Company"


def _ascii(text: str) -> str:
    """Without accents, and without characters that have no plain version."""
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()


def _content(draft: Draft, label: str) -> DraftContent:
    try:
        return DraftContent.model_validate(draft.content)
    except ValidationError as error:
        raise DraftError(f"{label}: this draft can't be read. Generate it again") from error


def _assemble(bank: ExperienceBank, content: DraftContent, label: str) -> AssembledResume:
    try:
        return assemble_resume(bank, content.resume)
    except ResumeError as error:
        raise DraftError(
            f"{label}: the experience bank no longer matches this draft ({error}). "
            "Generate it again"
        ) from error
