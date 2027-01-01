"""S8.4: the rule-based check of each resume sentence."""

from __future__ import annotations

from pathlib import Path

import pytest

from talent_radar.pipeline.verify import Verdict, check_resume, rule_check
from talent_radar.profile import ExperienceBank, load_profile
from talent_radar.resume import SourcedText, build_base_resume, load_base_resume

PROFILE_DIR = Path(__file__).resolve().parents[1] / "profile"
PASS, WARN, FAIL = Verdict.PASS, Verdict.WARN, Verdict.FAIL


@pytest.fixture
def bank() -> ExperienceBank:
    return load_profile(PROFILE_DIR / "experience_bank.example.yaml")


def check(
    bank: ExperienceBank,
    text: str,
    *sources: str,
    fact: str | None = None,
    entry_id: str | None = None,
) -> tuple[Verdict, str]:
    """The worst verdict and all reasons. `fact` replaces the text of `northwind.api`."""
    if fact is not None:
        bank.experience[0].facts[0].text = fact
    item = SourcedText(text=text, source_ids=list(sources) or ["northwind.api"])
    findings = rule_check(bank, item, entry_id=entry_id)
    worst = next((v for v in (FAIL, WARN) if v in {f.verdict for f in findings}), PASS)
    return worst, "; ".join(f"{finding.rule}: {finding.reason}" for finding in findings)


# --- Numbers ---


@pytest.mark.parametrize(
    ("fact", "text", "expected"),
    [
        ("Cut response time by 50%.", "Cut response time 60%.", FAIL),
        ("Cut response time by 50%.", "Cut response time by 50 percent.", PASS),
        ("Cut response time by 50%.", "Cut response time by half.", PASS),
        ("Cut response time by over 50%.", "Cut response time by more than half.", PASS),
        ("Cut response time by 50%.", "Cut response time by over 50%.", FAIL),
        ("Cut response time by over 50%.", "Cut response time by 50%.", WARN),
        ("Improved speed by approximately 20%.", "Improved speed by 20%.", WARN),
        ("Improved speed by approximately 20%.", "Improved speed by about 20%.", PASS),
        ("Built 30+ tools.", "Built 30+ tools.", PASS),
        ("Built 30+ tools.", "Built over 30 tools.", PASS),
        ("Built 30+ tools.", "Built 35 tools.", FAIL),
        ("Built 30 tools.", "Built 30+ tools.", FAIL),
        ("Made throughput 2x.", "Doubled throughput.", PASS),
        ("Made throughput 2x.", "Tripled throughput.", FAIL),
        ("Cut errors by 2%.", "Cut errors 2x.", FAIL),
        ("Served 4 teams.", "Served four teams.", PASS),
        ("Served four teams.", "Served 4 teams.", PASS),
        ("Served 4 teams.", "Served five teams.", FAIL),
        ("Served twenty-five teams.", "Served 25 teams.", PASS),
        ("Loaded 10,000 rows.", "Loaded 10k rows.", PASS),
        ("Loaded 10,000 rows.", "Loaded ten thousand rows.", PASS),
        ("Loaded 2.5 million rows.", "Loaded 2,500,000 rows.", PASS),
        ("Loaded 10,000 rows.", "Loaded 100,000 rows.", FAIL),
        ("Cost under $0.002 per job.", "Cost under $0.002 per job.", PASS),
        ("Cost under $0.002 per job.", "Cost $0.002 per job.", WARN),
        ("Cost 5 cents.", "Cost $5.", FAIL),
        ("Saved $1,500,000.", "Saved $1.5M.", PASS),
        ("Saved $1,500,000.", "Saved $2.5M.", FAIL),
        ("Merged the APIs.", "Merged the APIs into one schema.", PASS),
    ],
)
def test_numbers(bank: ExperienceBank, fact: str, text: str, expected: Verdict) -> None:
    verdict, reasons = check(bank, text, fact=fact)

    assert verdict == expected, reasons
    assert expected == PASS or "number:" in reasons


def test_digits_inside_names_are_not_numbers(bank: ExperienceBank) -> None:
    fact = "Used GPT-4o and S3 for 5G hardware."

    assert check(bank, fact, fact=fact) == (PASS, "")
    for source in ["Used a model.", "Used GPT-4."]:
        assert check(bank, "Used GPT-4o.", fact=source) == (
            FAIL,
            "name: GPT-4o isn't in the cited facts",
        )


# --- Names ---


@pytest.mark.parametrize(
    ("fact", "text", "expected"),
    [
        ("Built a FastAPI service.", "Built a FastAPI service.", PASS),
        ("Built a FastAPI service.", "FastAPI service built for reporting.", PASS),
        ("Built a reporting service.", "Built an AI service with LLM calls.", PASS),
        # FastAPI and Python are shown by this fact in the skills list, although it names neither.
        ("Built a reporting service.", "Built a FastAPI service in Python.", PASS),
        ("Built a reporting service.", "Built a Django service.", FAIL),
        ("Built a reporting service.", "LangGraph reporting service.", FAIL),
        ("Built a reporting service.", "PostgreSQL reporting service.", FAIL),
        ("Built a reporting service.", "Built a postgresql service.", FAIL),
        ("Built a reporting service.", "Built a service with LangGraph/FastAPI.", FAIL),
        ("Built a reporting service.", "Built it. Then tested it.", PASS),
        ("Built a reporting service.", "Built an AI-powered service.", PASS),
        ("Built a reporting service.", "Built a service with the CEO.", FAIL),
        ("Built REST APIs.", "Built a REST API.", PASS),
        ("Built agents' tools.", "Built the agents' tools.", PASS),
    ],
)
def test_names(bank: ExperienceBank, fact: str, text: str, expected: Verdict) -> None:
    verdict, reasons = check(bank, text, fact=fact)

    assert verdict == expected, reasons
    assert expected == PASS or "name:" in reasons


def test_a_real_skill_from_another_project_fails(bank: ExperienceBank) -> None:
    verdict, reasons = check(bank, "Built the reporting API with Rust.")

    assert verdict == FAIL
    assert reasons == "name: Rust isn't in the cited facts or shown by them"


def test_skills_without_capitals_are_checked(bank: ExperienceBank) -> None:
    bank.skills[2].name = "pytest"

    assert check(bank, "Tested the service with pytest.")[0] == FAIL


def test_ordinary_words_are_not_mistaken_for_skills(bank: ExperienceBank) -> None:
    bank.skills[2].name = "React"

    assert check(bank, "Built a service that lets teams react to changes.")[0] == PASS
    assert check(bank, "Built a service with React.")[0] == FAIL


# --- Sources ---


def test_a_bullet_citing_another_role_fails(bank: ExperienceBank) -> None:
    text = "Wrote Python ETL jobs."

    assert check(bank, text, "harbor.etl", entry_id="harbor") == (PASS, "")
    assert check(bank, text, "harbor.etl", entry_id="northwind") == (
        FAIL,
        "source: harbor.etl belongs to another entry",
    )
    assert check(bank, text, "harbor.etl") == (PASS, "")  # a summary sentence may cite any


def test_an_unknown_source_fails(bank: ExperienceBank) -> None:
    verdict, reasons = check(bank, "Built a service.", "northwind.api", "made.up")

    assert (verdict, reasons) == (FAIL, "source: unknown fact id: made.up")


# --- Banned terms ---


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Built search on vector databases.", FAIL),
        ("Built search on Vector Databases.", FAIL),
        ("Built tools that go live faster.", PASS),
        ("Rewrote it in Go.", FAIL),
    ],
)
def test_do_not_claim(bank: ExperienceBank, text: str, expected: Verdict) -> None:
    # The fact says the same, so only the ban can fail it.
    assert check(bank, text, fact=text)[0] == expected


def test_confidential_names_fail_without_being_repeated(bank: ExperienceBank) -> None:
    text = "Built PROJECT BLUEBIRD."

    verdict, reasons = check(bank, text, fact=text)

    assert verdict == FAIL
    assert "never_mention: it contains a confidential name" in reasons
    assert "bluebird" not in reasons.lower()


def test_a_confidential_name_that_is_not_in_the_facts_is_not_repeated_either(
    bank: ExperienceBank,
) -> None:
    verdict, reasons = check(bank, "Built a service for Project Bluebird in 2 weeks.")

    assert verdict == FAIL
    assert "bluebird" not in reasons.lower()


# --- Unfinished work ---


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Shipped a command-line tool to production.", FAIL),
        ("Launched a command-line tool.", FAIL),
        ("Built a command-line tool, now live.", FAIL),
        ("Built a command-line tool with live updates.", PASS),
        ("Built a command-line tool.", PASS),
    ],
)
def test_prototypes_cannot_be_called_live(
    bank: ExperienceBank, text: str, expected: Verdict
) -> None:
    verdict, reasons = check(bank, text, "ledger.cli", entry_id="ledger")

    assert verdict == expected, reasons
    assert expected == PASS or "ledger.cli is prototype" in reasons


def test_release_words_depend_on_the_status(bank: ExperienceBank) -> None:
    assert check(bank, "Shipped a reporting service.")[0] == PASS  # marked live
    assert check(bank, "Shipped ETL jobs.", "harbor.etl")[0] == WARN  # no status
    # One unfinished source is enough to fail the sentence.
    assert check(bank, "Shipped tools.", "northwind.api", "ledger.cli")[0] == FAIL


# --- Wording and style ---


@pytest.mark.parametrize("word", ["Led", "Managed", "Architected", "Owned"])
def test_overstating_words_warn_unless_the_facts_say_them(bank: ExperienceBank, word: str) -> None:
    text = f"{word} a reporting service."

    assert check(bank, text)[0] == WARN
    assert check(bank, text, fact=text)[0] == PASS


def test_most_recently_warns_for_an_earlier_role(bank: ExperienceBank) -> None:
    assert check(bank, "Most recently built ETL jobs.", "harbor.etl")[0] == WARN
    assert check(bank, "Most recently built a reporting service.")[0] == PASS


def test_several_clients_warns_when_there_was_one(bank: ExperienceBank) -> None:
    fact = "Built a reporting service for a client."

    assert check(bank, "Built a service for enterprise clients.", fact=fact)[0] == WARN
    assert check(bank, "Built a service for a client.", fact=fact)[0] == PASS


@pytest.mark.parametrize("text", ["Built a service — quickly.", "Leveraged a service."])
def test_style_warns(bank: ExperienceBank, text: str) -> None:
    assert check(bank, text)[0] == WARN


def test_a_faithful_rephrase_passes(bank: ExperienceBank) -> None:
    text = "Created a FastAPI reporting service used by four product teams."

    assert check(bank, text, entry_id="northwind") == (PASS, "")


# --- Whole resumes ---


def test_every_fact_passes_against_itself(bank: ExperienceBank) -> None:
    for fact in bank.all_facts():
        assert check(bank, fact.text, fact.id, entry_id=fact.parent_id) == (PASS, "")


def test_report_covers_every_sentence(bank: ExperienceBank) -> None:
    resume = build_base_resume(bank, load_base_resume(PROFILE_DIR / "base_resume.example.yaml"))
    resume.experience[1].bullets[0].text = "Led 9 teams."

    report = check_resume(bank, resume)

    assert [(item.where, item.number) for item in report.sentences] == [
        ("summary", 1),
        ("summary", 2),
        ("northwind", 1),
        ("harbor", 1),
        ("ledger", 1),
    ]
    assert [item.verdict for item in report.sentences] == [PASS, PASS, PASS, FAIL, PASS]
    assert (report.count(PASS), report.count(WARN), report.count(FAIL)) == (4, 0, 1)
    assert type(report).model_validate(report.model_dump(mode="json")) == report
