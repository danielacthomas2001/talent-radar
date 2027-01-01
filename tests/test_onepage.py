"""S8.8: fitting a resume to one page with whole bullets."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from talent_radar.llm.client import BudgetExceeded
from talent_radar.pipeline.onepage import FILL_FROM_LINES, PageFit, fit_to_page, format_fit
from talent_radar.profile import ExperienceBank, load_profile
from talent_radar.resume import (
    ResumeEntry,
    SourcedText,
    TailoredResume,
    build_base_resume,
    load_base_resume,
)

PROFILE_DIR = Path(__file__).resolve().parents[1] / "profile"
LONG = "Built a reporting service that product teams use. " * 9  # about 4 lines


class Checker:
    """Approves every sentence except those containing `rejects`."""

    def __init__(self, rejects: str | None = None) -> None:
        self.rejects = rejects
        self.prompts: list[str] = []

    def __call__(self, prompt: str, schema: Any, *, stage: str, **_: Any) -> Any:
        assert stage == "verify"
        self.prompts.append(prompt)
        results = []
        for block in prompt.split("\n## ")[1:]:
            bad = self.rejects is not None and self.rejects in block.splitlines()[1]
            results.append({"id": block.split(" ", 1)[0], "issues": [], "supported": not bad})
        return schema.model_validate({"results": results})


@pytest.fixture
def bank() -> ExperienceBank:
    return load_profile(PROFILE_DIR / "experience_bank.example.yaml")


@pytest.fixture
def base(bank: ExperienceBank) -> TailoredResume:
    """One base bullet per Northwind fact, so that one can be unused."""
    resume = build_base_resume(bank, load_base_resume(PROFILE_DIR / "base_resume.example.yaml"))
    resume.experience[0].bullets = bullets("northwind.api", "northwind.postgres", bank=bank)
    return resume


def bullets(*sources: str, bank: ExperienceBank) -> list[SourcedText]:
    return [SourcedText(text=bank.get_fact(s).text, source_ids=[s]) for s in sources]


def long_bullets(source: str, count: int) -> list[SourcedText]:
    return [SourcedText(text=f"Bullet {n}. {LONG}", source_ids=[source]) for n in range(count)]


def counts(resume: TailoredResume) -> dict[str, int]:
    return {e.entry_id: len(e.bullets) for e in resume.experience + resume.projects}


def test_a_page_that_fits_is_left_alone(bank, base) -> None:
    base.experience[0].bullets += long_bullets("northwind.api", 7)
    checker = Checker()

    resume, page, fit = fit_to_page(bank, base, base, checker)

    assert resume == base
    assert fit.fits and fit.lines_left < FILL_FROM_LINES
    assert (fit.removed, fit.added, fit.notes) == ([], [], [])
    assert page.pdf.startswith(b"%PDF")
    assert checker.prompts == []


def test_projects_are_shortened_before_roles(bank, base) -> None:
    """The least relevant project goes first, then the top project down to 2 bullets."""
    base.experience[1].bullets = long_bullets("harbor.etl", 5)
    base.projects = [
        ResumeEntry(entry_id="ledger", bullets=long_bullets("ledger.cli", 4)),
        ResumeEntry(entry_id="compiler", bullets=long_bullets("compiler.parser", 2)),
    ]
    before = base.model_copy(deep=True)

    resume, page, fit = fit_to_page(bank, base, base, Checker())

    assert page.fits_one_page and fit.fits
    places = [change.where for change in fit.removed]
    assert places[:4] == ["compiler", "compiler", "ledger", "ledger"][: len(places)]
    assert places == sorted(places, key=["compiler", "ledger", "harbor", "northwind"].index)
    assert "compiler" not in counts(resume)
    assert counts(resume)["ledger"] >= 2
    assert fit.removed[0].text.startswith("Bullet 1.")  # the last bullet
    assert base == before  # the checked resume isn't changed in place


def test_the_oldest_role_is_shortened_first(bank, base) -> None:
    base.projects = []
    base.experience[0].bullets = long_bullets("northwind.api", 7)
    base.experience[1].bullets = long_bullets("harbor.etl", 4)

    resume, _, fit = fit_to_page(bank, base, base, Checker())

    assert fit.fits
    assert {change.where for change in fit.removed} == {"harbor"}
    assert counts(resume)["northwind"] == 7
    assert counts(resume)["harbor"] >= 1


def test_what_still_does_not_fit_is_reported(bank, base) -> None:
    for entry in base.experience + base.projects:
        entry.bullets = [
            SourcedText(text=LONG * 8, source_ids=item.source_ids) for item in entry.bullets
        ]

    resume, page, fit = fit_to_page(bank, base, base, Checker())

    assert not page.fits_one_page and not fit.fits
    assert counts(resume) == {"northwind": 1, "harbor": 1, "ledger": 1}
    assert "still 2 pages" in fit.notes[0]
    assert "WARNING: It's still 2 pages" in "\n".join(format_fit(fit))


def test_a_short_page_gets_checked_base_bullets(bank, base) -> None:
    short = base.model_copy(deep=True)
    removed = short.experience[0].bullets.pop()
    checker = Checker()

    resume, _, fit = fit_to_page(bank, base, short, checker)

    assert resume == base
    assert [(change.where, change.text) for change in fit.added] == [("northwind", removed.text)]
    assert len(checker.prompts) == 1 and removed.text in checker.prompts[0]
    assert f"ADDED northwind: {removed.text}" in "\n".join(format_fit(fit))


def test_bullets_that_fail_a_check_are_not_added(bank, base) -> None:
    short = base.model_copy(deep=True)
    short.experience[0].bullets.pop()

    by_llm = fit_to_page(bank, base, short, Checker(rejects="PostgreSQL"))[2]
    assert by_llm.added == []

    base.experience[0].bullets[1].text = "Designed 9 PostgreSQL tables."
    by_rules = fit_to_page(bank, base, short, Checker())[2]
    assert by_rules.added == []


def test_bullets_that_failed_before_or_repeat_facts_are_not_tried(bank, base) -> None:
    short = base.model_copy(deep=True)
    removed = short.experience[0].bullets.pop()
    checker = Checker()

    assert fit_to_page(bank, base, short, checker, avoid=frozenset({removed.text}))[2].added == []

    short.experience[0].bullets[0].source_ids.append("northwind.postgres")
    assert fit_to_page(bank, base, short, checker)[2].added == []
    assert checker.prompts == []


def test_a_bullet_that_does_not_fit_is_skipped(bank, base) -> None:
    short = base.model_copy(deep=True)
    short.experience[0].bullets.pop()
    base.experience[0].bullets[1].text = "Designed PostgreSQL tables and queries. " * 150

    resume, page, fit = fit_to_page(bank, base, short, Checker())

    assert resume == short
    assert page.fits_one_page and fit.added == []


@pytest.mark.parametrize(
    "error", [BudgetExceeded(spent=1, estimate=1, limit=1), RuntimeError("connection reset")]
)
def test_a_failed_check_keeps_the_resume(bank, base, error: Exception) -> None:
    short = base.model_copy(deep=True)
    short.experience[0].bullets.pop()

    def broken(*args: Any, **kwargs: Any) -> Any:
        raise error

    resume, page, fit = fit_to_page(bank, base, short, broken)

    assert resume == short
    assert page.fits_one_page
    assert "couldn't be checked" in fit.notes[0]
    assert PageFit.model_validate(fit.model_dump(mode="json")) == fit
