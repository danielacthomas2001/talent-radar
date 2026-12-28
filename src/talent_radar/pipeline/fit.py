"""Turn the model's evidence about a job into a score and a decision (S5.4).

The model only reports evidence. Everything here is plain code with no LLM or database, so the
weights can be tuned against labels, and stored evidence re-scored, without paying again.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel

from talent_radar.db.models import FitDecision, LevelEstimate
from talent_radar.profile import ExperienceBank, FactTier

logger = logging.getLogger(__name__)


class RoleFamily(StrEnum):
    FORWARD_DEPLOYED = "forward_deployed"
    APPLIED_AI = "applied_ai"
    BACKEND = "backend"
    FULL_STACK = "full_stack"
    FRONTEND = "frontend"
    MOBILE = "mobile"
    DATA = "data"
    SOLUTIONS = "solutions"
    INFRASTRUCTURE = "infrastructure"
    SECURITY = "security"
    RESEARCH = "research"
    HARDWARE = "hardware"
    IT_SUPPORT = "it_support"
    LEGAL = "legal"
    OTHER = "other"


class Requirement(BaseModel):
    text: str
    importance: Literal["must", "nice"]
    status: Literal["met", "partial", "missing"]
    fact_ids: list[str]


class Blocker(BaseModel):
    kind: Literal[
        "active_clearance", "degree", "graduation_window", "specialist_background", "other"
    ]
    quote: str


class JobEvidence(BaseModel):
    """What the model reports. It never sees or sets the score."""

    requirements: list[Requirement]
    years_requested: int | None
    blockers: list[Blocker]
    role_family: RoleFamily
    public_sector: bool
    level_estimate: LevelEstimate
    red_flags: list[str]
    reasoning: str


@dataclass(frozen=True)
class FitResult:
    score: int
    decision: FitDecision
    reasons: list[str]  # why the decision is lower than the score alone would give


# --- Weights and cutoffs. Tuned on `dev` labels only. ---

REQUIREMENT_POINTS = 65
IMPORTANCE_WEIGHT = {"must": 3, "nice": 1}
STATUS_CREDIT = {"met": 1.0, "partial": 0.5, "missing": 0.0}

_DEFAULT_ROLE_POINTS = 10
ROLE_POINTS = {
    RoleFamily.FORWARD_DEPLOYED: 20,
    RoleFamily.APPLIED_AI: 20,
    RoleFamily.BACKEND: 20,
    RoleFamily.FULL_STACK: 20,
    RoleFamily.SOLUTIONS: 15,
    RoleFamily.OTHER: 0,
}
LEVEL_POINTS = 10  # every level below senior
PREFERRED_CITY_POINTS = 5

APPLY_FROM = 70
MAYBE_FROM = 50
STRETCH_MAYBE_FROM = 70  # for roles asking for STRETCH_YEARS

MAYBE_YEARS = 3  # from here up, at most maybe
STRETCH_YEARS = 5
SKIP_YEARS = 6

SKIP_FAMILIES = frozenset(
    {
        RoleFamily.HARDWARE,
        RoleFamily.LEGAL,
        RoleFamily.SECURITY,
        RoleFamily.RESEARCH,
        RoleFamily.IT_SUPPORT,
    }
)
MAYBE_FAMILIES = frozenset({RoleFamily.INFRASTRUCTURE})


def check_evidence(evidence: JobEvidence, bank: ExperienceBank, posting: str) -> JobEvidence:
    """Return a copy with every claim that can't be traced to the bank or the posting removed."""
    tiers = {fact.id: fact.tier for fact in bank.all_facts()}
    skills = {skill.id: skill.evidence for skill in bank.skills}

    requirements = []
    for item in evidence.requirements:
        known: list[str] = []
        for cited in item.fact_ids:
            # A skill ID stands for the facts behind it.
            ids = skills.get(cited, [cited])
            for fact_id in ids:
                if fact_id not in tiers:
                    logger.warning("unknown fact id dropped", extra={"fact_id": fact_id})
                elif fact_id not in known:
                    known.append(fact_id)
        status = item.status
        if status == "missing" or not known:
            status, known = "missing", []
        elif status == "met" and all(tiers[fact_id] == FactTier.ACADEMIC for fact_id in known):
            status = "partial"
        requirements.append(item.model_copy(update={"status": status, "fact_ids": known}))

    normalized = _normalize(posting)
    blockers = []
    for blocker in evidence.blockers:
        quote = _normalize(blocker.quote)
        if quote and quote in normalized:
            blockers.append(blocker)
        else:
            logger.warning("blocker dropped: quote not in posting", extra={"kind": blocker.kind})

    years = evidence.years_requested
    if years is not None and not _mentions_years(posting, years):
        logger.warning("years dropped: not in posting", extra={"years": years})
        years = None

    return evidence.model_copy(
        update={"requirements": requirements, "blockers": blockers, "years_requested": years}
    )


def score_evidence(evidence: JobEvidence, *, in_preferred_city: bool) -> FitResult:
    """Score checked evidence and decide apply / maybe / skip."""
    score = _score(evidence, in_preferred_city=in_preferred_city)
    years = evidence.years_requested or 0

    skip_reasons = [f"blocker ({item.kind}): {item.quote}" for item in evidence.blockers]
    if evidence.role_family in SKIP_FAMILIES:
        skip_reasons.append(f"{evidence.role_family.value} role")
    if years >= SKIP_YEARS:
        skip_reasons.append(f"asks for {years}+ years")
    if skip_reasons:
        return FitResult(score, FitDecision.SKIP, skip_reasons)

    if not evidence.requirements:
        return FitResult(score, FitDecision.MAYBE, ["no clear requirements to compare"])

    floor = STRETCH_MAYBE_FROM if years >= STRETCH_YEARS else MAYBE_FROM
    if score < floor:
        return FitResult(score, FitDecision.SKIP, [f"score below {floor}"])

    caps = []
    if years >= MAYBE_YEARS:
        caps.append(f"asks for {years}+ years")
    if evidence.level_estimate == LevelEstimate.SENIOR_PLUS:
        caps.append("senior in practice")
    if evidence.role_family in MAYBE_FAMILIES:
        caps.append(f"{evidence.role_family.value} role")
    if evidence.public_sector:
        caps.append("public sector")
    if score < APPLY_FROM or caps:
        return FitResult(score, FitDecision.MAYBE, caps)
    return FitResult(score, FitDecision.APPLY, [])


def _score(evidence: JobEvidence, *, in_preferred_city: bool) -> int:
    total = sum(IMPORTANCE_WEIGHT[item.importance] for item in evidence.requirements)
    earned = sum(
        IMPORTANCE_WEIGHT[item.importance] * STATUS_CREDIT[item.status]
        for item in evidence.requirements
    )
    points = REQUIREMENT_POINTS * earned / total if total else 0
    points += ROLE_POINTS.get(evidence.role_family, _DEFAULT_ROLE_POINTS)
    if evidence.level_estimate != LevelEstimate.SENIOR_PLUS:
        points += LEVEL_POINTS
    if in_preferred_city:
        points += PREFERRED_CITY_POINTS
    return round(points)


# Index is the number.
_NUMBER_WORDS = (
    *("zero", "one", "two", "three", "four", "five", "six", "seven"),
    *("eight", "nine", "ten", "eleven", "twelve", "thirteen", "fourteen", "fifteen"),
)


def _mentions_years(posting: str, years: int) -> bool:
    """True when the number appears shortly before "year" or "yr"."""
    forms = [str(years)]
    if 0 <= years < len(_NUMBER_WORDS):
        forms.append(_NUMBER_WORDS[years])
    return bool(
        re.search(
            rf"\b(?:{'|'.join(forms)})\b[^.\n]{{0,40}}?\b(?:years?|yrs?)\b", posting, re.IGNORECASE
        )
    )


def _normalize(text: str) -> str:
    """Lowercase words and numbers only, so quotes match despite punctuation or spacing."""
    return " ".join(re.findall(r"[a-z0-9]+", text.lower()))
