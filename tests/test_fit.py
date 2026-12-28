"""S5.4: evidence checks, score and decision rules. No LLM and no database."""

from __future__ import annotations

from pathlib import Path

import pytest

from talent_radar.db.models import FitDecision, LevelEstimate
from talent_radar.pipeline.fit import (
    Blocker,
    JobEvidence,
    Requirement,
    RoleFamily,
    check_evidence,
    score_evidence,
)
from talent_radar.profile import ExperienceBank, FactTier, load_profile

EXAMPLE_PATH = Path(__file__).resolve().parents[1] / "profile" / "experience_bank.example.yaml"


@pytest.fixture
def bank() -> ExperienceBank:
    return load_profile(EXAMPLE_PATH)


def fact_of(bank: ExperienceBank, tier: FactTier) -> str:
    return next(fact.id for fact in bank.all_facts() if fact.tier == tier)


def requirement(status: str = "met", fact_ids: list[str] | None = None, **extra) -> Requirement:
    values = {"text": "Python", "importance": "must", "status": status, "fact_ids": fact_ids or []}
    return Requirement.model_validate({**values, **extra})


def evidence(**overrides: object) -> JobEvidence:
    values: dict[str, object] = {
        "requirements": [requirement(fact_ids=["x.y"])],
        "years_requested": None,
        "blockers": [],
        "role_family": RoleFamily.BACKEND,
        "public_sector": False,
        "level_estimate": LevelEstimate.MID,
        "red_flags": [],
        "reasoning": "Good match.",
    }
    values.update(overrides)
    return JobEvidence.model_validate(values)


def decide(**overrides: object) -> FitDecision:
    return score_evidence(evidence(**overrides), in_preferred_city=False).decision


def test_strong_match_is_apply_and_city_adds_points() -> None:
    elsewhere = score_evidence(evidence(), in_preferred_city=False)
    preferred = score_evidence(evidence(), in_preferred_city=True)

    assert elsewhere.decision == FitDecision.APPLY
    assert elsewhere.score == 95
    assert preferred.score == 100


def test_must_haves_weigh_more_than_nice_to_haves() -> None:
    met_must = [requirement("met"), requirement("missing", importance="nice")]
    met_nice = [requirement("missing"), requirement("met", importance="nice")]

    first = score_evidence(evidence(requirements=met_must), in_preferred_city=False)
    second = score_evidence(evidence(requirements=met_nice), in_preferred_city=False)

    assert first.score > second.score


@pytest.mark.parametrize(
    ("years", "expected"),
    [
        (None, FitDecision.APPLY),
        (2, FitDecision.APPLY),
        (3, FitDecision.MAYBE),
        (5, FitDecision.MAYBE),
        (6, FitDecision.SKIP),
        (10, FitDecision.SKIP),
    ],
)
def test_years_cap_the_decision(years: int | None, expected: FitDecision) -> None:
    assert decide(years_requested=years) == expected


def test_five_years_needs_a_stronger_match_than_three() -> None:
    requirements = [requirement("partial")]  # scores 62

    assert decide(requirements=requirements, years_requested=3) == FitDecision.MAYBE
    assert decide(requirements=requirements, years_requested=5) == FitDecision.SKIP


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        ({"role_family": "security"}, FitDecision.SKIP),
        ({"role_family": "research"}, FitDecision.SKIP),
        ({"role_family": "hardware"}, FitDecision.SKIP),
        ({"role_family": "legal"}, FitDecision.SKIP),
        ({"role_family": "it_support"}, FitDecision.SKIP),
        ({"role_family": "infrastructure"}, FitDecision.MAYBE),
        ({"role_family": "solutions"}, FitDecision.APPLY),
        ({"public_sector": True}, FitDecision.MAYBE),
        ({"level_estimate": "senior+"}, FitDecision.MAYBE),
        ({"requirements": []}, FitDecision.MAYBE),
        ({"requirements": [requirement("missing")]}, FitDecision.SKIP),
    ],
)
def test_role_and_level_rules(overrides: dict[str, object], expected: FitDecision) -> None:
    assert decide(**overrides) == expected


def test_blocker_skips_and_explains_why() -> None:
    blocker = Blocker(kind="graduation_window", quote="Must graduate in 2027")
    result = score_evidence(evidence(blockers=[blocker]), in_preferred_city=True)

    assert result.decision == FitDecision.SKIP
    assert result.reasons == ["blocker (graduation_window): Must graduate in 2027"]


def test_unknown_fact_ids_are_dropped_with_a_warning(
    bank: ExperienceBank, caplog: pytest.LogCaptureFixture
) -> None:
    real = fact_of(bank, FactTier.PROFESSIONAL)
    raw = evidence(
        requirements=[
            requirement(fact_ids=[real, "made.up"]),
            requirement(fact_ids=["also.invented"]),
        ]
    )

    first, second = check_evidence(raw, bank, "posting").requirements

    assert (first.status, first.fact_ids) == ("met", [real])
    assert (second.status, second.fact_ids) == ("missing", [])
    assert "unknown fact id dropped" in caplog.text


def test_academic_facts_alone_are_only_partial(bank: ExperienceBank) -> None:
    raw = evidence(requirements=[requirement(fact_ids=[fact_of(bank, FactTier.ACADEMIC)])])
    assert check_evidence(raw, bank, "").requirements[0].status == "partial"


def test_skill_id_stands_for_its_facts(bank: ExperienceBank) -> None:
    skill = next(skill for skill in bank.skills if skill.evidence)
    raw = evidence(requirements=[requirement(fact_ids=[skill.id])])
    assert check_evidence(raw, bank, "").requirements[0].fact_ids == skill.evidence


def test_blocker_must_be_quoted_from_the_posting(bank: ExperienceBank) -> None:
    real = Blocker(kind="graduation_window", quote="must be graduating in Spring 2027")
    invented = Blocker(kind="degree", quote="PhD required")
    raw = evidence(blockers=[real, invented])

    checked = check_evidence(raw, bank, "You must be graduating\nin Spring\u00a02027.")

    assert checked.blockers == [real]


@pytest.mark.parametrize(
    ("posting", "years", "expected"),
    [
        ("5+ years of experience", 5, 5),
        ("3–5 years of experience", 3, 3),
        ("at least three years of experience", 3, 3),
        ("a team of 7 engineers", 7, None),
        ("no number here", 4, None),
    ],
)
def test_years_must_appear_in_the_posting(
    bank: ExperienceBank, posting: str, years: int, expected: int | None
) -> None:
    checked = check_evidence(evidence(years_requested=years), bank, posting)
    assert checked.years_requested == expected
