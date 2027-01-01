"""S8.5: the LLM check, and what happens to sentences that fail."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from talent_radar.llm.client import BudgetExceeded, LLMOutputError
from talent_radar.llm.providers import json_schema_for_anthropic
from talent_radar.pipeline.factcheck import (
    Action,
    NoSummaryLeft,
    RewriteAnswer,
    VerifierReport,
    _answers_for,
    fact_check,
    format_report,
)
from talent_radar.profile import ExperienceBank, load_profile
from talent_radar.resume import SourcedText, TailoredResume, build_base_resume, load_base_resume

PROFILE_DIR = Path(__file__).resolve().parents[1] / "profile"
KEPT, REWRITTEN, REPLACED, DROPPED = Action


class ScriptedLLM:
    """Rejects any sentence containing a word in `rejects`, and rewrites from `rewrites`.

    `rewrites` maps a word in the old sentence to the new text, or to an exception to raise.
    """

    def __init__(self, rejects: list[str], rewrites: dict[str, Any] | None = None) -> None:
        self.rejects = rejects
        self.rewrites = rewrites or {}
        self.calls: list[tuple[str, str, str]] = []

    def __call__(self, prompt, schema, *, stage, system, prompt_version):
        self.calls.append((stage, prompt_version, prompt))
        blocks = [block for block in prompt.split("\n## ")[1:]]
        found = {block.split(" ", 1)[0]: block for block in blocks}
        lines = {
            key: next(x for x in block.splitlines() if x.startswith("Sentence: "))
            for key, block in found.items()
        }
        if stage == "verify":
            results = []
            for key, line in lines.items():
                bad = [word for word in self.rejects if word in line]
                issues = [{"kind": "scope", "detail": f"{word} goes too far"} for word in bad]
                results.append({"id": key, "issues": issues, "supported": not bad})
            return schema.model_validate({"results": results})
        answers = []
        for key, line in lines.items():
            for word, new in self.rewrites.items():
                if isinstance(new, Exception):
                    raise new
                if word in line:
                    sources = [x.split()[1] for x in found[key].splitlines() if x.startswith("- ")]
                    answers.append({"id": key, "text": new, "source_ids": sources})
        return schema.model_validate({"rewrites": answers})

    @property
    def stages(self) -> list[str]:
        return [stage for stage, _, _ in self.calls]


@pytest.fixture
def bank() -> ExperienceBank:
    return load_profile(PROFILE_DIR / "experience_bank.example.yaml")


@pytest.fixture
def base(bank: ExperienceBank) -> TailoredResume:
    return build_base_resume(bank, load_base_resume(PROFILE_DIR / "base_resume.example.yaml"))


@pytest.fixture
def resume() -> TailoredResume:
    """One sentence per place, none worded like the base resume."""

    def bullet(text: str, *sources: str) -> dict[str, Any]:
        return {"text": text, "source_ids": list(sources)}

    return TailoredResume.model_validate(
        {
            "summary": [
                bullet("Backend engineer.", "northwind.api"),
                bullet("Builds data pipelines.", "harbor.etl"),
            ],
            "experience": [
                {
                    "entry_id": "northwind",
                    "bullets": [
                        bullet("Built an API.", "northwind.api"),
                        bullet("Designed tables.", "northwind.postgres"),
                    ],
                },
                {"entry_id": "harbor", "bullets": [bullet("Wrote ETL jobs.", "harbor.etl")]},
            ],
            "projects": [
                {"entry_id": "ledger", "bullets": [bullet("Built a tool.", "ledger.cli")]}
            ],
            "skill_ids": ["skill.python"],
        }
    )


def actions(report: VerifierReport) -> dict[str, Action]:
    return {f"{item.where} {item.number}": item.action for item in report.sentences}


def changed(report: VerifierReport) -> dict[str, Action]:
    return {place: action for place, action in actions(report).items() if action != KEPT}


def run(bank, base, resume, llm) -> tuple[TailoredResume, VerifierReport]:
    checked, report = fact_check(bank, base, resume, llm, model="checker")
    # Whatever happened, the page is complete.
    assert checked.summary
    assert [e.entry_id for e in checked.experience] == [e.entry_id for e in resume.experience]
    assert all(entry.bullets for entry in checked.experience + checked.projects)
    return checked, report


def test_supported_sentences_are_kept_with_one_call(bank, base, resume) -> None:
    llm = ScriptedLLM([])

    checked, report = run(bank, base, resume, llm)

    assert checked == resume
    assert changed(report) == {}
    assert llm.stages == ["verify"]
    assert (report.model, report.prompt_version) == ("checker", "verify_v1")


def test_the_checker_sees_facts_limits_status_and_warnings(bank, base, resume) -> None:
    bank.experience[0].facts[0].note = "Only four teams use it."
    resume.experience[0].bullets[0].text = "Led an API."
    llm = ScriptedLLM([])

    run(bank, base, resume, llm)

    prompt = llm.calls[0][2]
    block = prompt.split("\n## ")[3]
    assert block.startswith("s3 (bullet)\nSentence: Led an API.\n")
    assert 'Check: the cited facts don\'t say "led"' in block
    assert "Limits: Works on a team of five. Don't claim to have led it." in block
    assert "- northwind.api Built a FastAPI service" in block and "[live]" in block
    assert "Limits: Only four teams use it." in block
    assert "Skills these facts show: Python, FastAPI" in block
    assert "northwind.postgres" not in block  # only the cited facts
    assert "[prototype]" in prompt


def test_repair_then_pass(bank, base, resume) -> None:
    resume.experience[0].bullets[0].text = "Built a massive API."
    llm = ScriptedLLM(["massive"], {"massive": "Built an internal API."})

    checked, report = run(bank, base, resume, llm)

    assert checked.experience[0].bullets[0].text == "Built an internal API."
    assert changed(report) == {"northwind 1": REWRITTEN}
    assert llm.stages == ["verify", "tailor", "verify"]
    rewrite = llm.calls[1][2]
    assert "Problem: massive goes too far" in rewrite
    assert rewrite.count("\n## ") == 1  # only the failing sentence


def test_repair_then_base_wording(bank, base, resume) -> None:
    resume.experience[0].bullets = [
        SourcedText(text="Built a massive API.", source_ids=["northwind.api"])
    ]
    llm = ScriptedLLM(["massive", "huge"], {"massive": "Built a huge API."})

    checked, report = run(bank, base, resume, llm)

    assert checked.experience[0].bullets == base.experience[0].bullets
    assert changed(report) == {"northwind 1": REPLACED}
    assert report.sentences[2].original == "Built a massive API."
    assert report.sentences[2].reasons == ["massive goes too far"]


def test_repair_then_drop(bank, base, resume) -> None:
    resume.experience[0].bullets[0].text = "Built a massive API."
    llm = ScriptedLLM(["massive", "FastAPI"])  # the base wording fails too

    checked, report = run(bank, base, resume, llm)

    assert [bullet.text for bullet in checked.experience[0].bullets] == ["Designed tables."]
    assert changed(report) == {"northwind 1": DROPPED}
    dropped = report.sentences[2]
    assert (dropped.text, dropped.source_ids) == (None, [])
    assert dropped.reasons == ["massive goes too far"]


def test_a_failing_summary_sentence_is_replaced(bank, base, resume) -> None:
    resume.summary[1].text = "Builds massive pipelines."

    checked, report = run(bank, base, resume, ScriptedLLM(["massive"]))

    assert checked.summary[1].text == base.summary[0].text  # the one that cites harbor.etl
    assert changed(report) == {"summary 2": REPLACED}


def test_no_summary_left_is_an_error(bank, base, resume) -> None:
    llm = ScriptedLLM(["engineer", "pipelines", "service"])

    with pytest.raises(NoSummaryLeft, match="engineer goes too far"):
        fact_check(bank, base, resume, llm, model="checker")


def test_a_role_without_usable_bullets_gets_a_fact_word_for_word(bank, base, resume) -> None:
    resume.experience[1].bullets[0].text = "Wrote massive ETL jobs."
    # harbor's base bullet is its fact, so the LLM rejects that too. The fact itself is true.
    llm = ScriptedLLM(["massive", "CSV"])

    checked, report = run(bank, base, resume, llm)

    assert checked.experience[1].bullets[0].text == bank.get_fact("harbor.etl").text
    assert changed(report) == {"harbor 1": REPLACED}


def test_a_project_without_bullets_is_removed(bank, base, resume) -> None:
    resume.projects[0].bullets[0].text = "Built a massive tool."

    checked, report = run(bank, base, resume, ScriptedLLM(["massive", "command-line"]))

    assert checked.projects == []
    assert changed(report) == {"ledger 1": DROPPED}


def test_base_wording_never_repeats_facts_already_shown(bank, base, resume) -> None:
    """Both base facts are covered by the other bullets, so the bad one is just dropped."""
    resume.experience[0].bullets.append(
        SourcedText(text="Built a massive API.", source_ids=["northwind.api"])
    )

    _, report = run(bank, base, resume, ScriptedLLM(["massive"]))

    assert changed(report) == {"northwind 3": DROPPED}


def test_two_failing_bullets_do_not_get_the_same_base_bullet(bank, base, resume) -> None:
    for bullet in resume.experience[0].bullets:
        bullet.text = "Built massive things."

    checked, report = run(bank, base, resume, ScriptedLLM(["massive"]))

    assert checked.experience[0].bullets == base.experience[0].bullets
    assert changed(report) == {"northwind 1": REPLACED, "northwind 2": DROPPED}


def test_rule_failures_are_repaired_even_if_the_llm_approves(bank, base, resume) -> None:
    resume.experience[0].bullets[0].text = "Built 9 APIs."
    llm = ScriptedLLM([], {"9 APIs": "Built 8 APIs."})  # the rewrite is wrong too

    _, report = run(bank, base, resume, llm)

    assert changed(report) == {"northwind 1": REPLACED}


def test_a_warning_gets_one_rewrite_but_the_sentence_survives(bank, base, resume) -> None:
    resume.experience[0].bullets[0].text = "Owned an API."

    fixed, report = run(bank, base, resume, ScriptedLLM([], {"Owned": "Built one API."}))
    assert fixed.experience[0].bullets[0].text == "Built one API."
    assert changed(report) == {"northwind 1": REWRITTEN}

    for rewrites in [{}, {"Owned": "Managed an API."}, {"Owned": "Built 9 APIs."}]:
        kept, report = run(bank, base, resume, ScriptedLLM([], rewrites))
        assert kept.experience[0].bullets[0].text == "Owned an API."
        assert changed(report) == {}
        assert report.sentences[2].warnings == ['the cited facts don\'t say "owned"']


@pytest.mark.parametrize(
    "error",
    [LLMOutputError("cut off"), BudgetExceeded(spent=1, estimate=1, limit=1)],
    ids=["bad output", "budget"],
)
def test_a_failed_rewrite_call_falls_back_to_base_wording(
    bank, base, resume, error: Exception
) -> None:
    resume.summary[1].text = "Builds massive pipelines."

    _, report = run(bank, base, resume, ScriptedLLM(["massive"], {"any": error}))

    assert changed(report) == {"summary 2": REPLACED}
    assert report.notes[0].startswith("Nothing was rewritten")
    assert report.notes[0] in "\n".join(format_report(report))


def test_a_failed_check_is_never_a_pass(bank, base, resume) -> None:
    def broken(*args: Any, **kwargs: Any) -> Any:
        raise LLMOutputError("cut off")

    with pytest.raises(LLMOutputError):
        fact_check(bank, base, resume, broken, model="checker")


def test_every_sentence_needs_exactly_one_result() -> None:
    schema = _answers_for({"s1", "s2"})
    first = {"id": "s1", "issues": [], "supported": True}

    with pytest.raises(ValidationError, match="results missing for \\['s2'\\]"):
        schema.model_validate({"results": [first]})
    with pytest.raises(ValidationError, match="repeated for \\['s1'\\]"):
        schema.model_validate({"results": [first, first, {**first, "id": "s2"}]})


def test_unsupported_without_a_reason_still_fails(bank, base, resume) -> None:
    def vague(prompt: str, schema: Any, *, stage: str, **_: Any) -> Any:
        if stage == "tailor":
            return schema.model_validate({"rewrites": []})
        ids = [part.split(" ", 1)[0] for part in prompt.split("\n## ")[1:]]
        bad = "s6"
        return schema.model_validate(
            {"results": [{"id": x, "issues": [], "supported": x != bad} for x in ids]}
        )

    _, report = run(bank, base, resume, vague)

    assert changed(report) == {"ledger 1": DROPPED}


def test_confidential_names_are_never_sent(bank, base, resume) -> None:
    resume.experience[0].bullets[0].text = "Built Project Bluebird APIs."
    llm = ScriptedLLM([], {"APIs": "Built an API."})

    checked, report = run(bank, base, resume, llm)

    assert changed(report) == {"northwind 1": REWRITTEN}
    assert llm.stages == ["verify", "tailor", "verify"]
    assert all("bluebird" not in prompt.lower() for _, _, prompt in llm.calls)
    assert "## s3" not in llm.calls[0][2]
    assert "confidential name" in llm.calls[1][2]


def test_schemas_can_be_sent_to_the_provider() -> None:
    assert json_schema_for_anthropic(_answers_for({"s1"}))
    assert json_schema_for_anthropic(RewriteAnswer)
