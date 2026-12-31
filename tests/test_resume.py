"""S8.1: resume schemas, the base resume, and assembly from the experience bank."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest
from pydantic import ValidationError

from talent_radar.llm.providers import _reject_open_ended_objects
from talent_radar.profile import ExperienceBank, load_profile
from talent_radar.resume import (
    BaseResume,
    ResumeError,
    TailoredResume,
    assemble_resume,
    build_base_resume,
    load_base_resume,
)

PROFILE_DIR = Path(__file__).resolve().parents[1] / "profile"
BASE_PATH = PROFILE_DIR / "base_resume.example.yaml"


@pytest.fixture
def bank() -> ExperienceBank:
    return load_profile(PROFILE_DIR / "experience_bank.example.yaml")


@pytest.fixture
def resume(bank: ExperienceBank) -> TailoredResume:
    return build_base_resume(bank, load_base_resume(BASE_PATH))


def test_base_resume_builds_with_valid_sources(
    bank: ExperienceBank, resume: TailoredResume
) -> None:
    facts = {fact.id for fact in bank.all_facts()}
    bullets = [b for entry in resume.experience + resume.projects for b in entry.bullets]

    for item in resume.summary + bullets:
        assert item.source_ids
        assert set(item.source_ids) <= facts
    assert set(resume.skill_ids) <= {skill.id for skill in bank.skills}


def test_bullet_can_be_a_fact_id_or_own_wording(
    bank: ExperienceBank, resume: TailoredResume
) -> None:
    northwind, harbor = resume.experience

    assert northwind.bullets[0].source_ids == ["northwind.api", "northwind.postgres"]
    assert harbor.bullets[0].text == bank.get_fact("harbor.etl").text
    assert harbor.bullets[0].source_ids == ["harbor.etl"]


def test_schema_can_be_filled_by_the_llm() -> None:
    _reject_open_ended_objects(TailoredResume.model_json_schema(), "TailoredResume")


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (
            lambda d: d["experience"][0]["bullets"][0].update(source_ids=["harbor.etl"]),
            "northwind bullet 1: harbor.etl belongs to another entry",
        ),
        (
            lambda d: d["projects"][0]["bullets"][0].update(source_ids=["northwind.api"]),
            "ledger bullet 1: northwind.api belongs to another entry",
        ),
        (
            lambda d: d["summary"][0].update(source_ids=["missing.fact"]),
            "summary sentence 1: unknown fact id: missing.fact",
        ),
        (lambda d: d["experience"][0].update(entry_id="nowhere"), "unknown experience id: nowhere"),
        (lambda d: d["projects"][0].update(entry_id="harbor"), "unknown project id: harbor"),
        (lambda d: d["experience"].append(d["experience"][0]), "repeated experience: northwind"),
        (lambda d: d["skill_ids"].append("skill.missing"), "unknown skill id: skill.missing"),
        (lambda d: d["skill_ids"].append("skill.python"), "repeated skill: skill.python"),
    ],
)
def test_bad_references_are_rejected(
    bank: ExperienceBank, resume: TailoredResume, change: Callable[[dict], None], message: str
) -> None:
    data = resume.model_dump()
    change(data)

    with pytest.raises(ResumeError, match=message):
        assemble_resume(bank, TailoredResume.model_validate(data))


def test_every_problem_is_reported_at_once(bank: ExperienceBank, resume: TailoredResume) -> None:
    data = resume.model_dump()
    data["skill_ids"] = ["skill.one", "skill.two"]

    with pytest.raises(ResumeError, match=r"skill\.one.*skill\.two"):
        assemble_resume(bank, TailoredResume.model_validate(data))


def test_unknown_fact_id_as_a_bullet_is_rejected(bank: ExperienceBank) -> None:
    data = load_base_resume(BASE_PATH).model_dump()
    data["experience"][1]["bullets"] = ["harbor.missing"]

    with pytest.raises(ResumeError, match=r"harbor: unknown fact id: harbor\.missing"):
        build_base_resume(bank, BaseResume.model_validate(data))


@pytest.mark.parametrize("source_ids", [[], None])
def test_text_without_sources_is_rejected(
    resume: TailoredResume, source_ids: list[str] | None
) -> None:
    data = resume.model_dump()
    data["summary"][0]["source_ids"] = source_ids

    with pytest.raises(ValidationError):
        TailoredResume.model_validate(data)


@pytest.mark.parametrize(
    "change",
    [
        lambda d: d["experience"][0].update(title="Staff Engineer"),
        lambda d: d["experience"][0].update(company="Big Co", dates="Jan 2010 – Present"),
        lambda d: d["projects"][0].update(name="Better Name"),
        lambda d: d.update(education=[{"school": "Elsewhere"}]),
        lambda d: d.update(skills=["Kubernetes"]),
    ],
)
def test_headers_and_skill_names_cannot_be_supplied(
    resume: TailoredResume, change: Callable[[dict], None]
) -> None:
    data = resume.model_dump()
    change(data)

    with pytest.raises(ValidationError, match="Extra inputs"):
        TailoredResume.model_validate(data)


def test_assembled_details_come_from_the_bank(bank: ExperienceBank, resume: TailoredResume) -> None:
    page = assemble_resume(bank, resume)

    assert (page.name, page.email, page.phone) == (
        "Alex Rivera",
        "alex.rivera@example.com",
        "(555) 010-0199",
    )
    assert len(page.links) == 2
    first = page.experience[0]
    assert (first.title, first.company, first.location, first.dates) == (
        "Software Engineer, Backend",
        "Northwind Labs",
        "New York, NY",
        "Mar 2024 – Present",
    )
    assert (page.projects[0].name, page.projects[0].dates) == (
        "Personal Ledger",
        "Jan 2025 – Mar 2025",
    )
    assert page.education[0].school == "State University"
    assert page.education[0].coursework == ["Operating Systems", "Compilers", "Databases"]
    assert [(group.name, group.skills) for group in page.skills] == [
        ("Backend", ["Python", "FastAPI", "PostgreSQL"]),
        ("Other", ["Rust"]),
    ]


def test_notes_and_banned_terms_never_reach_the_page(
    bank: ExperienceBank, resume: TailoredResume
) -> None:
    page = str(assemble_resume(bank, resume))

    assert bank.experience[0].note
    assert bank.experience[0].note not in page
    assert bank.never_mention[0] not in page


def test_missing_details_name_the_entry(bank: ExperienceBank, resume: TailoredResume) -> None:
    bank.person.email = None
    bank.experience[0].location = None
    bank.projects[0].dates = None
    bank.education[0].location = None
    bank.skills[0].group = None

    with pytest.raises(ResumeError) as caught:
        assemble_resume(bank, resume)
    for expected in (
        "person has no email",
        "northwind has no location",
        "ledger has no dates",
        "stateu has no location",
        "skill.python has no group",
    ):
        assert expected in str(caught.value)


def test_missing_details_on_hidden_entries_are_fine(
    bank: ExperienceBank, resume: TailoredResume
) -> None:
    compiler = next(item for item in bank.projects if item.id == "compiler")
    compiler.dates = None

    assert assemble_resume(bank, resume).projects


def test_missing_base_file_says_to_copy_the_example(tmp_path: Path) -> None:
    with pytest.raises(ResumeError, match=r"Copy .*base_resume\.example\.yaml"):
        load_base_resume(tmp_path / "base_resume.yaml")


@pytest.mark.parametrize(
    ("content", "message"),
    [("summary: [", "invalid YAML"), ("- a", "expected a mapping"), ("summary: []", "summary")],
)
def test_invalid_base_file_is_reported(tmp_path: Path, content: str, message: str) -> None:
    path = tmp_path / "base_resume.yaml"
    path.write_text(content, encoding="utf-8")

    with pytest.raises(ResumeError, match=message):
        load_base_resume(path)
