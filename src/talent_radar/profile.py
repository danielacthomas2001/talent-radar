"""Experience bank schema, loader, and lookup helpers (S5.1).

`profile/experience_bank.yaml` is the only source of facts for later scoring and
tailoring. Tests and CI load `profile/experience_bank.example.yaml` instead.
Fact tiers are derived from where a fact lives: experience is professional,
personal projects are personal, and class projects plus education are academic.
A skill's tier is the strongest tier among the facts listed in `evidence`.

Fields that only a resume needs (contact details, locations, project dates, skill groups) are
optional here, so scoring works without them. `assemble_resume()` reports any that are missing.
"""

from __future__ import annotations

import re
from enum import StrEnum
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from talent_radar.config import ConfigError, get_settings

_PARENT_ID = re.compile(r"^[a-z][a-z0-9_]*$")
_DOTTED_ID = re.compile(r"^[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*$")
_MONTH = r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)"
_YEAR = r"(?:19|20)\d{2}"
_DATES = re.compile(rf"^{_MONTH} {_YEAR}\s*[–-]\s*(?:Present|{_MONTH} {_YEAR})$")
_SINGLE_DATE = re.compile(rf"^(?:{_MONTH}|Spring|Summer|Fall|Winter) {_YEAR}$")

_TIER_RANK = {"professional": 3, "personal": 2, "academic": 1}


class ProfileError(ConfigError):
    """The experience bank is missing, unreadable, or invalid."""


class FactTier(StrEnum):
    PROFESSIONAL = "professional"
    PERSONAL = "personal"
    ACADEMIC = "academic"


class ProjectKind(StrEnum):
    CLASS = "class"
    PERSONAL = "personal"


class WorkStatus(StrEnum):
    """How finished the work is. Only `live` work may be called live, shipped or in production."""

    LIVE = "live"
    PROTOTYPE = "prototype"
    IN_DEVELOPMENT = "in_development"


class Person(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1)
    location: str = Field(min_length=1)
    work_authorization: str = Field(min_length=1)
    email: str | None = Field(default=None, min_length=1)
    phone: str | None = Field(default=None, min_length=1)
    links: list[str] = Field(default_factory=list)


class Preferences(BaseModel):
    model_config = ConfigDict(extra="forbid")

    locations: list[str] = Field(min_length=1)
    min_base_salary: int | None = Field(default=None, ge=0)
    exclude_phrases: list[str] = Field(default_factory=list)
    max_years_required: int = Field(ge=0)
    target_roles: list[str] = Field(default_factory=list)
    title_include: list[str] = Field(min_length=1)
    title_exclude: list[str] = Field(default_factory=list)


class FactEntry(BaseModel):
    """One true statement, as stored in the YAML file."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    text: str = Field(min_length=1)
    # What can't be claimed and when to use this. For the LLM and the verifier, never the page.
    note: str | None = Field(default=None, min_length=1)
    status: WorkStatus | None = None

    @field_validator("id")
    @classmethod
    def id_is_section_slug(cls, value: str) -> str:
        if not _DOTTED_ID.fullmatch(value):
            raise ValueError(f"fact id {value!r} must match section.slug")
        return value


class Fact(FactEntry):
    """A fact plus the parent it came from and the derived tier.

    `status` falls back to the project's own status.
    """

    parent_id: str
    source: Literal["experience", "project", "education"]
    tier: FactTier


class Experience(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    company: str = Field(min_length=1)
    title: str = Field(min_length=1)
    dates: str = Field(min_length=1)
    location: str | None = Field(default=None, min_length=1)
    note: str | None = Field(default=None, min_length=1)
    facts: list[FactEntry] = Field(min_length=1)

    @field_validator("id")
    @classmethod
    def id_is_slug(cls, value: str) -> str:
        return _require_parent_id(value, "experience")

    @field_validator("dates")
    @classmethod
    def dates_are_consistent(cls, value: str) -> str:
        return _require_dates(value)


class Project(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    kind: ProjectKind
    dates: str | None = None
    note: str | None = Field(default=None, min_length=1)
    status: WorkStatus | None = None
    facts: list[FactEntry] = Field(min_length=1)

    @field_validator("id")
    @classmethod
    def id_is_slug(cls, value: str) -> str:
        return _require_parent_id(value, "project")

    @field_validator("dates")
    @classmethod
    def dates_are_consistent(cls, value: str | None) -> str | None:
        return None if value is None else _require_dates(value, allow_single=True)


class Education(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    school: str = Field(min_length=1)
    degree: str = Field(min_length=1)
    dates: str = Field(min_length=1)
    location: str | None = Field(default=None, min_length=1)
    coursework: list[str] = Field(default_factory=list)
    facts: list[FactEntry] = Field(default_factory=list)

    @field_validator("id")
    @classmethod
    def id_is_slug(cls, value: str) -> str:
        return _require_parent_id(value, "education")

    @field_validator("dates")
    @classmethod
    def dates_are_consistent(cls, value: str) -> str:
        return _require_dates(value, allow_single=True)


class Skill(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    group: str | None = Field(default=None, min_length=1)
    evidence: list[str] = Field(default_factory=list)

    @field_validator("id")
    @classmethod
    def id_is_skill_slug(cls, value: str) -> str:
        if not _DOTTED_ID.fullmatch(value) or not value.startswith("skill."):
            raise ValueError(f"skill id {value!r} must match skill.slug")
        return value


class BannedTerm(BaseModel):
    """A term no resume may contain. Mark words such as "Go" case-sensitive."""

    model_config = ConfigDict(extra="forbid")

    term: str = Field(min_length=1)
    case_sensitive: bool = False

    def found_in(self, text: str) -> bool:
        """Whether `text` contains the term as whole words, across line breaks too."""
        flags = 0 if self.case_sensitive else re.IGNORECASE
        return re.search(self._pattern(), text, flags) is not None

    def removed_from(self, text: str) -> str:
        """`text` without the term, in any capitalization."""
        return re.sub(self._pattern(), " ", text, flags=re.IGNORECASE)

    def _pattern(self) -> str:
        words = r"\s+".join(re.escape(word) for word in self.term.split())
        return rf"(?<!\w){words}(?!\w)"


class ExperienceBank(BaseModel):
    """Validated experience bank with lookup helpers used by later pipeline stages."""

    model_config = ConfigDict(extra="forbid")

    person: Person
    preferences: Preferences
    experience: list[Experience] = Field(min_length=1)
    projects: list[Project] = Field(default_factory=list)
    education: list[Education] = Field(default_factory=list)
    skills: list[Skill] = Field(min_length=1)
    do_not_claim: list[BannedTerm] = Field(default_factory=list)
    # Confidential names. Only code may check these: never put them in a prompt, log or error.
    # A plain name ignores case. Use `confidential_terms()` to read them all the same way.
    never_mention: list[str | BannedTerm] = Field(default_factory=list, repr=False)

    @model_validator(mode="after")
    def ids_are_unique_and_linked(self) -> ExperienceBank:
        parent_ids: list[str] = []
        facts: list[Fact] = []
        for item in self.experience:
            parent_ids.append(item.id)
            facts.extend(_facts_for(item.id, item.facts, source="experience"))
        for item in self.projects:
            parent_ids.append(item.id)
            facts.extend(
                _facts_for(
                    item.id, item.facts, source="project", kind=item.kind, status=item.status
                )
            )
        for item in self.education:
            parent_ids.append(item.id)
            facts.extend(_facts_for(item.id, item.facts, source="education"))

        _reject_duplicates(parent_ids, "parent id")
        _reject_duplicates([fact.id for fact in facts], "fact id")
        _reject_duplicates([skill.id for skill in self.skills], "skill id")
        _reject_duplicates(
            [*parent_ids, *(fact.id for fact in facts), *(skill.id for skill in self.skills)],
            "id",
        )

        known_facts = {fact.id for fact in facts}
        for skill in self.skills:
            _reject_duplicates(skill.evidence, f"evidence id on {skill.id}")
            missing = [fact_id for fact_id in skill.evidence if fact_id not in known_facts]
            if missing:
                listed = ", ".join(missing)
                raise ValueError(f"skill {skill.id!r} cites unknown fact id(s): {listed}")
        return self

    def all_facts(self) -> list[Fact]:
        """Every fact from experience, projects, and education, in file order."""
        facts: list[Fact] = []
        for item in self.experience:
            facts.extend(_facts_for(item.id, item.facts, source="experience"))
        for item in self.projects:
            facts.extend(
                _facts_for(
                    item.id, item.facts, source="project", kind=item.kind, status=item.status
                )
            )
        for item in self.education:
            facts.extend(_facts_for(item.id, item.facts, source="education"))
        return facts

    def confidential_terms(self) -> list[BannedTerm]:
        return [
            BannedTerm(term=item) if isinstance(item, str) else item for item in self.never_mention
        ]

    def get_fact(self, fact_id: str) -> Fact:
        for fact in self.all_facts():
            if fact.id == fact_id:
                return fact
        raise ProfileError(f"Unknown fact id: {fact_id}")

    def get_skill(self, skill_id: str) -> Skill:
        for skill in self.skills:
            if skill.id == skill_id:
                return skill
        raise ProfileError(f"Unknown skill id: {skill_id}")

    def skill_tier(self, skill_id: str) -> FactTier | None:
        """Strongest evidence tier, or None when the skill lists no evidence."""
        skill = self.get_skill(skill_id)
        if not skill.evidence:
            return None
        tiers = [self.get_fact(fact_id).tier for fact_id in skill.evidence]
        return max(tiers, key=lambda tier: _TIER_RANK[tier.value])

    def warnings(self) -> list[str]:
        """Non-fatal issues reported by `profile check`."""
        return [
            f"skill {skill.id} has no evidence facts" for skill in self.skills if not skill.evidence
        ]


def example_profile_path(profile_dir: Path | None = None) -> Path:
    directory = profile_dir if profile_dir is not None else get_settings().profile_dir
    return directory / "experience_bank.example.yaml"


def load_profile(path: Path | None = None, *, example_path: Path | None = None) -> ExperienceBank:
    """Load and validate the experience bank at `path` (default: `PROFILE_PATH`)."""
    if path is None:
        settings = get_settings()
        path = settings.resolved_profile_path
        if example_path is None:
            example_path = example_profile_path(settings.profile_dir)
    elif example_path is None:
        example_path = path.parent / "experience_bank.example.yaml"
    resolved = path
    example = example_path
    try:
        raw = resolved.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise ProfileError(
            f"Experience bank not found: {resolved}. Copy {example} to {resolved} "
            "and replace the example content with your real experience."
        ) from None
    try:
        data = yaml.safe_load(raw)
    except yaml.YAMLError as error:
        raise ProfileError(f"{resolved.name}: invalid YAML: {error}") from None
    if not isinstance(data, dict):
        raise ProfileError(f"{resolved.name}: expected a mapping at the top level")
    try:
        return ExperienceBank.model_validate(data)
    except ValidationError as error:
        raise ProfileError(f"{resolved.name}: {format_validation_error(error)}") from None


def format_profile_check(bank: ExperienceBank) -> str:
    """Human-readable summary printed by `talent-radar profile check`."""
    facts = bank.all_facts()
    counts = {tier: 0 for tier in FactTier}
    for fact in facts:
        counts[fact.tier] += 1
    lines = [
        "profile ok",
        f"  name: {bank.person.name}",
        f"  experiences: {len(bank.experience)}",
        f"  projects: {len(bank.projects)}",
        f"  education: {len(bank.education)}",
        (
            f"  facts: {len(facts)} "
            f"(professional {counts[FactTier.PROFESSIONAL]}, "
            f"personal {counts[FactTier.PERSONAL]}, "
            f"academic {counts[FactTier.ACADEMIC]})"
        ),
        f"  skills: {len(bank.skills)}",
    ]
    warnings = bank.warnings()
    if warnings:
        lines.append("warnings")
        lines.extend(f"  {warning}" for warning in warnings)
    return "\n".join(lines)


def _require_parent_id(value: str, kind: str) -> str:
    if not _PARENT_ID.fullmatch(value):
        raise ValueError(f"{kind} id {value!r} must be a lowercase slug")
    return value


def _require_dates(value: str, *, allow_single: bool = False) -> str:
    cleaned = value.strip()
    if not _DATES.fullmatch(cleaned) and not (allow_single and _SINGLE_DATE.fullmatch(cleaned)):
        single = ", or a single 'Dec 2024'" if allow_single else ""
        raise ValueError(
            f"dates {value!r} must look like 'Oct 2025 – Present' or 'Jun 2023 – Aug 2023'{single}"
        )
    return cleaned


def _facts_for(
    parent_id: str,
    entries: list[FactEntry],
    *,
    source: Literal["experience", "project", "education"],
    kind: ProjectKind | None = None,
    status: WorkStatus | None = None,
) -> list[Fact]:
    facts: list[Fact] = []
    prefix = f"{parent_id}."
    for entry in entries:
        if not entry.id.startswith(prefix):
            raise ValueError(f"fact id {entry.id!r} must start with {prefix!r}")
        facts.append(
            Fact(
                id=entry.id,
                text=entry.text,
                note=entry.note,
                status=entry.status or status,
                parent_id=parent_id,
                source=source,
                tier=_tier_for(source, kind),
            )
        )
    return facts


def _tier_for(
    source: Literal["experience", "project", "education"],
    kind: ProjectKind | None,
) -> FactTier:
    if source == "experience":
        return FactTier.PROFESSIONAL
    if source == "project" and kind == ProjectKind.PERSONAL:
        return FactTier.PERSONAL
    return FactTier.ACADEMIC


def _reject_duplicates(values: list[str], label: str) -> None:
    seen: set[str] = set()
    duplicates: list[str] = []
    for value in values:
        if value in seen and value not in duplicates:
            duplicates.append(value)
        seen.add(value)
    if duplicates:
        listed = ", ".join(duplicates)
        raise ValueError(f"duplicate {label}(s): {listed}")


def format_validation_error(error: ValidationError) -> str:
    parts: list[str] = []
    for item in error.errors():
        location = ".".join(str(part) for part in item["loc"]) or "profile"
        message = item["msg"]
        if message.startswith("Value error, "):
            message = message.removeprefix("Value error, ")
        parts.append(f"{location}: {message}")
    return "; ".join(parts)
