"""Resume schemas, the base resume, and assembly from the experience bank (S8.1).

A `TailoredResume` holds only what may vary between resumes: sentences with their sources, which
entries to show, and skill IDs. It has no field for a company, title, date or skill name.
`assemble_resume()` copies those from the experience bank, so generated content can't change them.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from talent_radar.config import ConfigError, get_settings
from talent_radar.profile import ExperienceBank, format_validation_error


class ResumeError(ConfigError):
    """A resume or its base file is missing, invalid, or doesn't match the experience bank."""


class SourcedText(BaseModel):
    """One sentence or bullet and the facts it is based on."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    text: str = Field(min_length=1)
    source_ids: list[str] = Field(min_length=1)


class ResumeEntry(BaseModel):
    """The bullets shown under one role or project."""

    model_config = ConfigDict(extra="forbid")

    entry_id: str
    bullets: list[SourcedText] = Field(min_length=1)


class TailoredResume(BaseModel):
    """Everything that may differ between resumes. Lists, because the LLM can't fill a `dict`."""

    model_config = ConfigDict(extra="forbid")

    summary: list[SourcedText] = Field(min_length=1, max_length=3)
    experience: list[ResumeEntry] = Field(min_length=1)
    projects: list[ResumeEntry]
    skill_ids: list[str] = Field(min_length=1)


class BaseEntry(BaseModel):
    """Like `ResumeEntry`, but a bullet can also be a fact ID, meaning that fact word for word."""

    model_config = ConfigDict(extra="forbid")

    entry_id: str
    bullets: list[str | SourcedText] = Field(min_length=1)


class BaseResume(BaseModel):
    """The contents of `profile/base_resume.yaml`."""

    model_config = ConfigDict(extra="forbid")

    summary: list[SourcedText] = Field(min_length=1, max_length=3)
    experience: list[BaseEntry] = Field(min_length=1)
    projects: list[BaseEntry] = Field(default_factory=list)
    skill_ids: list[str] = Field(min_length=1)


@dataclass(frozen=True)
class ExperienceSection:
    title: str
    company: str
    location: str
    dates: str
    bullets: list[str]


@dataclass(frozen=True)
class ProjectSection:
    name: str
    dates: str
    bullets: list[str]


@dataclass(frozen=True)
class EducationSection:
    school: str
    degree: str
    location: str
    dates: str
    coursework: list[str]


@dataclass(frozen=True)
class SkillGroup:
    name: str
    skills: list[str]


@dataclass(frozen=True)
class AssembledResume:
    """A complete resume, ready to render."""

    name: str
    email: str
    phone: str | None
    links: list[str]
    summary: list[str]
    experience: list[ExperienceSection]
    projects: list[ProjectSection]
    education: list[EducationSection]
    skills: list[SkillGroup]


def load_base_resume(path: Path | None = None) -> BaseResume:
    """Load `path` (default: `profile/base_resume.yaml`). Doesn't check it against the bank."""
    path = path if path is not None else get_settings().base_resume_path
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ResumeError(
            f"Base resume not found: {path}. Copy {path.parent / 'base_resume.example.yaml'} "
            "there and replace the example content with your own."
        ) from None
    except yaml.YAMLError as error:
        raise ResumeError(f"{path.name}: invalid YAML: {error}") from None
    if not isinstance(data, dict):
        raise ResumeError(f"{path.name}: expected a mapping at the top level")
    try:
        return BaseResume.model_validate(data)
    except ValidationError as error:
        raise ResumeError(f"{path.name}: {format_validation_error(error)}") from None


def build_base_resume(bank: ExperienceBank, base: BaseResume) -> TailoredResume:
    """The default resume, built without an LLM and checked against the bank."""
    fact_text = {fact.id: fact.text for fact in bank.all_facts()}

    def expand(entry: BaseEntry) -> ResumeEntry:
        bullets = []
        for bullet in entry.bullets:
            if isinstance(bullet, str):
                if bullet not in fact_text:
                    raise ResumeError(f"{entry.entry_id}: unknown fact id: {bullet}")
                bullet = SourcedText(text=fact_text[bullet], source_ids=[bullet])
            bullets.append(bullet)
        return ResumeEntry(entry_id=entry.entry_id, bullets=bullets)

    resume = TailoredResume(
        summary=base.summary,
        experience=[expand(entry) for entry in base.experience],
        projects=[expand(entry) for entry in base.projects],
        skill_ids=base.skill_ids,
    )
    check_references(bank, resume)
    return resume


def check_references(bank: ExperienceBank, resume: TailoredResume) -> None:
    """Raise `ResumeError` listing every ID that is unknown, repeated or in the wrong place.

    A bullet may cite only facts from its own role or project. Summary sentences may cite any.
    """
    parents = {fact.id: fact.parent_id for fact in bank.all_facts()}
    problems: list[str] = []

    def check_sources(where: str, item: SourcedText, parent_id: str | None = None) -> None:
        for source_id in item.source_ids:
            if source_id not in parents:
                problems.append(f"{where}: unknown fact id: {source_id}")
            elif parent_id is not None and parents[source_id] != parent_id:
                problems.append(f"{where}: {source_id} belongs to another entry")

    for number, sentence in enumerate(resume.summary, start=1):
        check_sources(f"summary sentence {number}", sentence)
    sections = [
        ("experience", resume.experience, {item.id for item in bank.experience}),
        ("project", resume.projects, {item.id for item in bank.projects}),
    ]
    for kind, entries, known in sections:
        problems += [f"repeated {kind}: {x}" for x in _repeated(e.entry_id for e in entries)]
        for entry in entries:
            if entry.entry_id not in known:
                problems.append(f"unknown {kind} id: {entry.entry_id}")
                continue
            for number, bullet in enumerate(entry.bullets, start=1):
                check_sources(f"{entry.entry_id} bullet {number}", bullet, entry.entry_id)

    known_skills = {skill.id for skill in bank.skills}
    problems += [f"unknown skill id: {x}" for x in resume.skill_ids if x not in known_skills]
    problems += [f"repeated skill: {x}" for x in _repeated(resume.skill_ids)]
    if problems:
        raise ResumeError("; ".join(problems))


def assemble_resume(bank: ExperienceBank, resume: TailoredResume) -> AssembledResume:
    """Add everything that must come from the bank: contact details, headers, education, skills.

    Skill groups appear in the order `skill_ids` first mentions them. Raises `ResumeError` naming
    each entry that lacks a detail the page needs.
    """
    check_references(bank, resume)
    missing: list[str] = []

    def need(value: str | None, field: str, owner: str) -> str:
        if value is None:
            missing.append(f"{owner} has no {field}")
        return value or ""

    roles = {item.id: item for item in bank.experience}
    projects = {item.id: item for item in bank.projects}
    skills = {item.id: item for item in bank.skills}

    groups: dict[str, list[str]] = {}
    for skill_id in resume.skill_ids:
        skill = skills[skill_id]
        groups.setdefault(need(skill.group, "group", skill_id), []).append(skill.name)

    assembled = AssembledResume(
        name=bank.person.name,
        email=need(bank.person.email, "email", "person"),
        phone=bank.person.phone,
        links=list(bank.person.links),
        summary=_texts(resume.summary),
        experience=[
            ExperienceSection(
                title=roles[entry.entry_id].title,
                company=roles[entry.entry_id].company,
                location=need(roles[entry.entry_id].location, "location", entry.entry_id),
                dates=roles[entry.entry_id].dates,
                bullets=_texts(entry.bullets),
            )
            for entry in resume.experience
        ],
        projects=[
            ProjectSection(
                name=projects[entry.entry_id].name,
                dates=need(projects[entry.entry_id].dates, "dates", entry.entry_id),
                bullets=_texts(entry.bullets),
            )
            for entry in resume.projects
        ],
        education=[
            EducationSection(
                school=item.school,
                degree=item.degree,
                location=need(item.location, "location", item.id),
                dates=item.dates,
                coursework=list(item.coursework),
            )
            for item in bank.education
        ],
        skills=[SkillGroup(name=name, skills=names) for name, names in groups.items()],
    )
    if missing:
        raise ResumeError(f"The experience bank is missing details: {'; '.join(missing)}")
    return assembled


def _texts(items: Iterable[SourcedText]) -> list[str]:
    return [item.text for item in items]


def _repeated(values: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    repeated: list[str] = []
    for value in values:
        if value in seen and value not in repeated:
            repeated.append(value)
        seen.add(value)
    return repeated
