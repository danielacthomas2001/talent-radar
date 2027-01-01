"""Write a tailored resume for a shortlisted job (S8.3).

The LLM returns sentences with their sources, entry IDs and skill IDs. Code checks the IDs and
takes everything else on the page from the experience bank. Every sentence is then fact-checked
(`factcheck.py`) and the page is fitted (`onepage.py`) before the job becomes `draft_ready`.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from talent_radar.config import ConfigError, Settings
from talent_radar.db.models import Assessment, Draft, DraftStatus, DraftType, Job, JobStatus
from talent_radar.db.repository import transition_status
from talent_radar.llm.call_log import CallRecord, DbCallLogger
from talent_radar.llm.client import BudgetExceeded, LLMOutputError, build_llm_client, stage_model
from talent_radar.llm.prompts import LoadedPrompt, PromptError, load_prompt
from talent_radar.pipeline.assess import JOB_MARKER
from talent_radar.pipeline.factcheck import (
    Action,
    NoSummaryLeft,
    VerifierReport,
    describe_entry,
    fact_check,
    format_report,
)
from talent_radar.pipeline.fit import JobEvidence
from talent_radar.pipeline.onepage import PageFit, fit_to_page, format_fit
from talent_radar.pipeline.tracking import TrackingError, _find_job
from talent_radar.profile import Education, Experience, ExperienceBank, Fact, Project
from talent_radar.render.pdf import RenderError, require_pdf_support
from talent_radar.resume import (
    AssembledResume,
    BaseResume,
    ResumeEntry,
    ResumeError,
    SourcedText,
    TailoredResume,
    assemble_resume,
    build_base_resume,
)

logger = logging.getLogger(__name__)

# Thinking counts towards it. A draft cut off at the limit is paid for and useless.
TAILOR_MAX_TOKENS = 16_000
REPLACED = "replaced by a newer draft"


class TailorError(TrackingError):
    """The resume can't be drafted. The message is written for me to read."""


class TailorNotes(BaseModel):
    """What the model wants me to know. Never part of the resume."""

    model_config = ConfigDict(extra="forbid")

    angle: str
    stretches: list[str]
    questions: list[str]


class TailorAnswer(BaseModel):
    """What the model returns."""

    model_config = ConfigDict(extra="forbid")

    resume: TailoredResume
    notes: TailorNotes


class DraftContent(BaseModel):
    """What `drafts.content` holds for a resume."""

    model_config = ConfigDict(extra="forbid")

    resume: TailoredResume
    notes: TailorNotes
    shortlist_note: str | None  # copied, because the job's next status change overwrites it
    dropped_skill_ids: list[str] = Field(default_factory=list)
    assessment_id: int | None
    model: str
    prompt_version: str
    page_fit: PageFit | None = None  # None on drafts made before S8.8


@dataclass(frozen=True)
class TailorPrompt:
    """The part every job shares (cached by the provider), and the template for one job."""

    system: str
    job: LoadedPrompt

    @property
    def version(self) -> str:
        return self.job.prompt_version


@dataclass(frozen=True)
class TailorResult:
    draft_id: int
    job_label: str
    content: DraftContent
    assembled: AssembledResume
    report: VerifierReport
    pdf: bytes
    cost_usd: Decimal


class _CallLogger(DbCallLogger):
    """Also remembers this run's calls, for their cost and error text."""

    def __init__(self, session: Session) -> None:
        super().__init__(session)
        self.records: list[CallRecord] = []

    def log(self, record: CallRecord) -> None:
        self.records.append(record)
        super().log(record)

    @property
    def cost(self) -> Decimal:
        return sum((record.cost_usd for record in self.records), Decimal(0))


def tailor_job(
    session: Session,
    settings: Settings,
    bank: ExperienceBank,
    base: BaseResume,
    job_id: int,
    *,
    on_progress: Callable[[str], None] | None = None,
) -> TailorResult:
    """Draft and fact-check a resume for `job_id`, save it and make the job `draft_ready`.

    Commits after every LLM call, so that money spent is always recorded. An earlier unapproved
    draft for the job is kept but marked replaced. Raises `TailorError`, leaving the job and its
    earlier draft unchanged, when no checked draft came out of it.
    """
    report = on_progress or (lambda _step: None)
    job, label = _find_job(session, job_id)
    _require_tailorable(job, label)
    if not job.is_active:
        raise TailorError(f"{label}: this posting is no longer on the company's board")
    note = job.status_reason

    places = confidential_places(bank, base, note)
    if places:
        raise TailorError(
            "Nothing was sent to the AI, because a name from never_mention appears in: "
            f"{', '.join(places)}. Reword it there, then try again"
        )
    try:
        require_pdf_support()
    except RenderError as error:
        raise TailorError(f"{label}: {error}") from error
    base_resume = build_base_resume(bank, base)
    assemble_resume(bank, base_resume)  # a detail missing from the bank fails before paying
    prompt = build_tailor_prompt(bank, base_resume)
    assessment = session.scalars(
        select(Assessment).where(Assessment.job_id == job.id).order_by(Assessment.id.desc())
    ).first()
    # Both are needed, so find a bad setting before paying for a draft.
    model, verify_model = stage_model(settings, "tailor"), stage_model(settings, "verify")
    if model == verify_model:
        logger.warning(
            "the same model writes and checks the resume, so it may miss its own mistakes",
            extra={"model": model},
        )
    calls = _CallLogger(session)
    client = build_llm_client(settings, calls, max_tokens=TAILOR_MAX_TOKENS)
    role_ids = [entry.entry_id for entry in base.experience]
    dropped: list[str] = []

    def ask(text: str, schema: type[Any], **options: Any) -> Any:
        session.commit()  # don't hold a transaction open while the model writes
        try:
            return client.complete_structured(text, schema, job_id=job_id, **options)
        finally:
            session.commit()

    job_prompt = render_job(prompt, bank, job, assessment, note)
    report("drafting")
    try:
        answer = ask(
            job_prompt,
            _checked_answer(bank, role_ids, dropped),
            stage="tailor",
            system=prompt.system,
            prompt_version=prompt.version,
        )
        resume, verifier_report = fact_check(
            bank, base_resume, answer.resume, ask, model=verify_model, on_progress=report
        )
        rejected = [s.original for s in verifier_report.sentences if s.action != Action.KEPT]
        resume, page, page_fit = fit_to_page(
            bank, base_resume, resume, ask, avoid=frozenset(rejected), on_progress=report
        )
    except (BudgetExceeded, LLMOutputError, NoSummaryLeft) as error:
        raise TailorError(f"{label}: no draft was saved. {error}") from error
    except (ConfigError, SQLAlchemyError):
        raise
    except Exception as error:
        reason = (calls.records[-1].error if calls.records else None) or type(error).__name__
        raise TailorError(f"{label}: the AI call failed. {reason}") from error

    if dropped:
        logger.warning("unknown skills dropped", extra={"job_id": job.id, "skill_ids": dropped})
    # The job may have been closed or marked applied while the model was writing.
    session.refresh(job, with_for_update=True)
    _require_tailorable(job, label)
    content = DraftContent(
        resume=resume,
        notes=answer.notes,
        shortlist_note=note,
        dropped_skill_ids=dropped,
        assessment_id=assessment.id if assessment is not None else None,
        model=model,
        prompt_version=prompt.version,
        page_fit=page_fit,
    )
    for old in session.scalars(
        select(Draft).where(
            Draft.job_id == job.id,
            Draft.type == DraftType.RESUME,
            Draft.status == DraftStatus.DRAFT,
        )
    ):
        old.status = DraftStatus.REJECTED
        old.rejection_reason = REPLACED
    draft = Draft(
        job_id=job.id,
        type=DraftType.RESUME,
        content=content.model_dump(mode="json"),
        verifier_report=verifier_report.model_dump(mode="json"),
    )
    session.add(draft)
    if job.status == JobStatus.SHORTLISTED:
        # Passing the note on keeps it visible on the job.
        transition_status(job, JobStatus.DRAFT_READY, reason=job.status_reason)
    session.commit()
    return TailorResult(
        draft_id=draft.id,
        job_label=label,
        content=content,
        assembled=assemble_resume(bank, resume),
        report=verifier_report,
        pdf=page.pdf,
        cost_usd=calls.cost,
    )


def _require_tailorable(job: Job, label: str) -> None:
    """A `draft_ready` job can be tailored again, which replaces its draft."""
    if job.status not in {JobStatus.SHORTLISTED, JobStatus.DRAFT_READY}:
        hint = ". Shortlist it first" if job.status == JobStatus.SCORED else ""
        raise TailorError(
            f"{label}: only shortlisted jobs can be tailored, and its status is "
            f"{job.status.value}{hint}"
        )


def _checked_answer(
    bank: ExperienceBank, role_ids: list[str], dropped: list[str]
) -> type[TailorAnswer]:
    """A schema that also checks IDs against the bank.

    Checking inside the schema means the client's one retry covers these mistakes too, and tells
    the model what was wrong. Unknown skills are removed instead, and listed in `dropped`.
    """
    known_skills = {skill.id for skill in bank.skills}

    class CheckedTailorAnswer(TailorAnswer):
        @model_validator(mode="after")
        def ids_match_the_bank(self) -> CheckedTailorAnswer:
            resume = self.resume
            dropped[:] = [item for item in resume.skill_ids if item not in known_skills]
            resume.skill_ids = [
                item for item in dict.fromkeys(resume.skill_ids) if item in known_skills
            ]
            problems = [] if resume.skill_ids else ["skill_ids has no ID from the skills list"]

            shown = [entry.entry_id for entry in resume.experience]
            problems += [f"experience is missing {item}" for item in role_ids if item not in shown]
            problems += [
                f"{item} can't be shown under experience" for item in shown if item not in role_ids
            ]
            if not problems:
                try:
                    assemble_resume(bank, resume)
                except ResumeError as error:
                    problems.append(str(error))
            if problems:
                raise ValueError("; ".join(problems))
            resume.experience.sort(key=lambda entry: role_ids.index(entry.entry_id))
            return self

    return CheckedTailorAnswer


# --- Prompt ---


def build_tailor_prompt(
    bank: ExperienceBank, base_resume: TailoredResume, *, prompt: LoadedPrompt | None = None
) -> TailorPrompt:
    """Fill in everything that doesn't depend on the job. Leaves out `never_mention`."""
    loaded = prompt if prompt is not None else load_prompt("tailor")
    # Split before filling anything in, so text from a posting can't move the boundary.
    shared, marker, per_job = loaded.text.partition(JOB_MARKER)
    if not marker:
        raise PromptError(f"Prompt {loaded.prompt_version} needs a {JOB_MARKER} line")

    shown = [entry.entry_id for entry in base_resume.experience]
    roles = {item.id: item for item in bank.experience}
    # A project without dates can't be put on the page.
    projects = [item for item in bank.projects if item.dates]
    background = [
        *(item for item in bank.experience if item.id not in shown),
        *(item for item in bank.projects if not item.dates),
        *bank.education,
    ]
    facts: dict[str, list[Fact]] = {}
    for fact in bank.all_facts():
        facts.setdefault(fact.parent_id, []).append(fact)

    def describe(entries: Iterable[Experience | Project | Education]) -> str:
        described = [describe_entry(item, facts.get(item.id, [])) for item in entries]
        return "\n\n".join(described) or "None."

    entries = base_resume.experience + base_resume.projects
    system = replace(loaded, text=shared).render(
        roles=describe(roles[item] for item in shown),
        projects=describe(projects),
        background=describe(background),
        skills="\n".join(
            f"{skill.id} {skill.name}: {', '.join(skill.evidence) or 'no supporting facts'}"
            for skill in bank.skills
        ),
        do_not_claim="\n".join(f"- {item.term}" for item in bank.do_not_claim) or "None.",
        bullet_count=sum(len(entry.bullets) for entry in entries),
        base_resume=_format_base(base_resume),
    )
    return TailorPrompt(system=system.strip(), job=replace(loaded, text=per_job.strip()))


def render_job(
    prompt: TailorPrompt,
    bank: ExperienceBank,
    job: Job,
    assessment: Assessment | None,
    note: str | None,
) -> str:
    return prompt.job.render(
        company=job.company_name,
        title=job.title,
        description=job.description_text,
        assessment=_format_assessment(bank, assessment),
        note=note or "None.",
    )


def _format_base(resume: TailoredResume) -> str:
    lines = ["Summary"]
    lines += [f"- {_with_sources(item)}" for item in resume.summary]
    for entry in resume.experience + resume.projects:
        lines.append(entry.entry_id)
        lines += [f"- {_with_sources(item)}" for item in entry.bullets]
    lines.append(f"Skills: {', '.join(resume.skill_ids)}")
    return "\n".join(lines)


def _with_sources(item: SourcedText) -> str:
    return f"{item.text} [{', '.join(item.source_ids)}]"


def _format_assessment(bank: ExperienceBank, assessment: Assessment | None) -> str:
    if assessment is None or assessment.evidence is None:
        return "No review was saved. Work out the main requirements from the posting."
    evidence = JobEvidence.model_validate(assessment.evidence)
    known = {fact.id for fact in bank.all_facts()}
    terms = bank.confidential_terms()
    lines = []
    for item in evidence.requirements:
        # The bank may have changed since the job was scored.
        fact_ids = [fact_id for fact_id in item.fact_ids if fact_id in known]
        sources = f" ({', '.join(fact_ids)})" if fact_ids else ""
        lines.append(f"- [{item.importance}, {item.status}] {item.text}{sources}")
    lines.append(f"Overall: {evidence.reasoning}")
    # A job scored before a name was added to `never_mention` can still have it in its review.
    return "\n".join(line for line in lines if not any(term.found_in(line) for term in terms))


# --- Confidential names ---


def confidential_places(bank: ExperienceBank, base: BaseResume, note: str | None) -> list[str]:
    """Where a `never_mention` name would reach the prompt. Never says which name.

    The posting isn't checked, because it is public.
    """
    texts: list[tuple[str, str | None]] = [("the shortlist note", note)]
    for item in [*bank.experience, *bank.projects, *bank.education]:
        texts.append((item.id, describe_entry(item, [])))
    for fact in bank.all_facts():
        texts.append((fact.id, f"{fact.id}\n{fact.text}\n{fact.note or ''}"))
    texts += [(skill.id, f"{skill.id}\n{skill.name}") for skill in bank.skills]
    texts += [("do_not_claim", item.term) for item in bank.do_not_claim]
    texts += [("the base resume's summary", item.text) for item in base.summary]
    for entry in base.experience + base.projects:
        for bullet in entry.bullets:
            if isinstance(bullet, SourcedText):
                texts.append((f"the base resume's {entry.entry_id} bullets", bullet.text))

    terms = bank.confidential_terms()
    places = [place for place, text in texts if text and any(t.found_in(text) for t in terms)]
    return list(dict.fromkeys(places))


# --- Terminal output ---


def preview_filename(result: TailorResult) -> str:
    """Such as `4608-ramp-software-engineer-draft.pdf`. The label starts with the job number."""
    name = re.sub(r"[^a-z0-9]+", "-", result.job_label.lower()).strip("-")
    return f"{name[:80].rstrip('-')}-draft.pdf"


def format_draft(result: TailorResult) -> str:
    """The draft with the facts behind each sentence, then the model's notes."""
    resume, page, notes = result.content.resume, result.assembled, result.content.notes
    lines = [
        result.job_label,
        f"Draft {result.draft_id} saved and fact-checked. The checks can miss things, so read it",
        "against its sources before using it.",
    ]

    def add(item: SourcedText) -> None:
        lines.append(f"  - {item.text}")
        lines.append(f"      from {', '.join(item.source_ids)}")

    def add_entry(heading: str, entry: ResumeEntry) -> None:
        lines.append(heading)
        for bullet in entry.bullets:
            add(bullet)

    lines += ["", "SUMMARY"]
    for sentence in resume.summary:
        add(sentence)
    lines += ["", "EXPERIENCE"]
    for role, entry in zip(page.experience, resume.experience, strict=True):
        add_entry(f"{role.title}, {role.company} ({role.dates})", entry)
    if resume.projects:
        lines += ["", "PROJECTS"]
    for project, entry in zip(page.projects, resume.projects, strict=True):
        add_entry(f"{project.name} ({project.dates})", entry)
    lines += ["", "SKILLS"]
    lines += [f"  {group.name}: {', '.join(group.skills)}" for group in page.skills]

    lines += ["", *format_report(result.report)]
    if result.content.page_fit is not None:
        lines += ["", *format_fit(result.content.page_fit)]
    lines += ["", "NOTES FOR YOU (not on the resume)", f"  Angle: {notes.angle}"]
    for title, items in [
        ("Worth a second look", notes.stretches),
        ("Would help if true", notes.questions),
        ("Unknown skills dropped", result.content.dropped_skill_ids),
    ]:
        if items:
            lines.append(f"  {title}:")
            lines += [f"  - {item}" for item in items]
    models = f"{result.content.model}, checked by {result.report.model}"
    lines += ["", f"Cost: ${result.cost_usd:.4f} ({models})"]
    return "\n".join(lines)
