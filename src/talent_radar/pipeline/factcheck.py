"""Fact-check a tailored resume and repair what fails (S8.5).

Every sentence goes through the rules (`verify.py`) and an LLM that reads it next to its facts.
A sentence that fails is rewritten once, then replaced with the base resume's wording, then
dropped. A sentence the LLM didn't answer for is never treated as supported.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from enum import StrEnum
from typing import Literal, Protocol, TypeVar

from pydantic import BaseModel, ConfigDict, Field, model_validator

from talent_radar.llm.client import BudgetExceeded, LLMOutputError
from talent_radar.llm.prompts import LoadedPrompt, PromptError, load_prompt
from talent_radar.pipeline.assess import JOB_MARKER
from talent_radar.pipeline.verify import Finding, Verdict, check_resume, rule_check
from talent_radar.profile import Education, Experience, ExperienceBank, Fact, Project
from talent_radar.resume import ResumeEntry, SourcedText, TailoredResume

logger = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)
SUMMARY = "summary"


class Ask(Protocol):
    """`LLMClient.complete_structured`, or a wrapper that also fills in the job."""

    def __call__(
        self,
        prompt: str,
        schema: type[T],
        *,
        stage: Literal["verify", "tailor"],
        system: str,
        prompt_version: str,
    ) -> T: ...


class NoSummaryLeft(Exception):
    """Every summary sentence failed, so there is no resume to save."""


# --- What the models return ---


class Issue(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal[
        "number",
        "ownership",
        "seniority",
        "scope",
        "interaction",
        "timing",
        "frequency",
        "cause",
        "status",
        "invented",
        "limit",
    ]
    detail: str


class SentenceVerdict(BaseModel):
    """`issues` comes first, so the model looks for problems before it decides."""

    model_config = ConfigDict(extra="forbid")

    id: str
    issues: list[Issue]
    supported: bool


class VerifyAnswer(BaseModel):
    model_config = ConfigDict(extra="forbid")

    results: list[SentenceVerdict]


class Rewrite(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    text: str = Field(min_length=1)
    source_ids: list[str] = Field(min_length=1)


class RewriteAnswer(BaseModel):
    """A sentence the model couldn't fix is left out."""

    model_config = ConfigDict(extra="forbid")

    rewrites: list[Rewrite]


# --- The report saved on the draft ---


class Action(StrEnum):
    KEPT = "kept"
    REWRITTEN = "rewritten"
    REPLACED = "replaced"  # with the base resume's wording, or a fact word for word
    DROPPED = "dropped"


class SentenceOutcome(BaseModel):
    """What happened to one sentence. `number` is its place in the original draft."""

    model_config = ConfigDict(extra="forbid")

    where: str
    number: int
    action: Action
    original: str
    text: str | None  # None when dropped
    source_ids: list[str]
    reasons: list[str]  # why the original wasn't kept
    warnings: list[str]  # still worth a second look in `text`


class VerifierReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    model: str
    prompt_version: str
    rewrite_prompt_version: str
    sentences: list[SentenceOutcome]
    notes: list[str]  # anything that went wrong along the way

    def count(self, action: Action) -> int:
        return sum(sentence.action == action for sentence in self.sentences)


# --- The flow ---


@dataclass(frozen=True)
class _Sentence:
    """A sentence on its way through the checks."""

    id: str
    where: str
    number: int
    item: SourcedText
    findings: tuple[Finding, ...] = ()

    @property
    def entry_id(self) -> str | None:
        return None if self.where == SUMMARY else self.where

    @property
    def failed(self) -> bool:
        return any(finding.verdict == Verdict.FAIL for finding in self.findings)

    @property
    def reasons(self) -> list[str]:
        return [finding.reason for finding in self.findings]


def fact_check(
    bank: ExperienceBank,
    base: TailoredResume,
    resume: TailoredResume,
    ask: Ask,
    *,
    model: str,
    on_progress: Callable[[str], None] | None = None,
) -> tuple[TailoredResume, VerifierReport]:
    """Return `resume` with only supported sentences, and a report of what changed.

    Every role keeps at least one bullet. A project left with none is removed. Raises
    `NoSummaryLeft`, or the LLM client's own errors when sentences couldn't be checked.
    """
    report = on_progress or (lambda _step: None)
    checker = _Checker(bank, ask)
    notes: list[str] = []
    original = _sentences(bank, resume)

    report("checking facts")
    checked = checker.check(original)
    final: dict[str, _Sentence | None] = {item.id: item for item in checked}
    actions = {item.id: Action.KEPT for item in checked}

    flagged = [item for item in checked if item.findings]
    flagged_by_id = {item.id: item for item in flagged}
    if flagged:
        report(f"rewriting {len(flagged)}")
        try:
            rewritten = checker.check(checker.rewrite(flagged))
        except (BudgetExceeded, LLMOutputError) as error:
            # The original sentences have been checked, so the repair can go on without this.
            logger.warning("rewrite failed", extra={"error": str(error)})
            notes.append(f"Nothing was rewritten: {error}")
            rewritten = []
        for item in rewritten:
            before = flagged_by_id[item.id]
            # A sentence with only warnings is kept unless its rewrite has no problem at all.
            if not item.failed and (before.failed or not item.findings):
                final[item.id] = item
                actions[item.id] = Action.REWRITTEN

    failing = [item for item in checked if (now := final[item.id]) is None or now.failed]
    if failing:
        report(f"replacing {len(failing)}")
        for item in failing:
            final[item.id] = None
            actions[item.id] = Action.DROPPED
        for item in checker.check(_base_wording(base, failing, final)):
            if not item.failed:
                final[item.id] = item
                actions[item.id] = Action.REPLACED
        for item in _fact_wording(bank, failing, final):
            final[item.id] = item
            actions[item.id] = Action.REPLACED

    if not any(item is not None and item.where == SUMMARY for item in final.values()):
        reasons = "; ".join(
            f'"{item.item.text}": {", ".join(item.reasons)}'
            for item in checked
            if item.where == SUMMARY
        )
        raise NoSummaryLeft(f"Every summary sentence failed the fact check. {reasons}")

    outcomes = []
    for item in checked:
        now = final[item.id]
        outcomes.append(
            SentenceOutcome(
                where=item.where,
                number=item.number,
                action=actions[item.id],
                original=item.item.text,
                text=now.item.text if now else None,
                source_ids=now.item.source_ids if now else [],
                reasons=[] if actions[item.id] == Action.KEPT else item.reasons,
                warnings=now.reasons if now else [],
            )
        )
    return _rebuild(resume, final), VerifierReport(
        model=model,
        prompt_version=checker.verify_prompt.prompt_version,
        rewrite_prompt_version=checker.rewrite_prompt.prompt_version,
        sentences=outcomes,
        notes=notes,
    )


def supported_bullets(
    bank: ExperienceBank, ask: Ask, bullets: list[tuple[str, SourcedText]]
) -> list[tuple[str, SourcedText]]:
    """The bullets, given as `(entry_id, bullet)`, that pass every check without a warning."""
    sentences = [
        _Sentence(id=f"s{index}", where=where, number=index, item=bullet)
        for index, (where, bullet) in enumerate(bullets, start=1)
    ]
    return [
        (item.where, item.item)
        for item in _Checker(bank, ask).check(sentences)
        if not item.findings
    ]


class _Checker:
    """Runs the rules and the LLM prompts over a batch of sentences."""

    def __init__(self, bank: ExperienceBank, ask: Ask) -> None:
        self._bank = bank
        self._ask = ask
        self._facts = {fact.id: fact for fact in bank.all_facts()}
        self.verify_prompt = load_prompt("verify")
        self.rewrite_prompt = load_prompt("rewrite")

    def check(self, sentences: Iterable[_Sentence]) -> list[_Sentence]:
        """The same sentences, with every finding from the rules and the LLM."""
        ruled = [
            replace(item, findings=tuple(rule_check(self._bank, item.item, entry_id=item.entry_id)))
            for item in sentences
        ]
        # A confidential name has already failed, and mustn't be sent to the LLM.
        readable = [item for item in ruled if not self._is_confidential(item)]
        verdicts: dict[str, SentenceVerdict] = {}
        if readable:
            system, prompt = self._render(self.verify_prompt, readable, "Check")
            answer = self._ask(
                prompt,
                _answers_for({item.id for item in readable}),
                stage="verify",
                system=system,
                prompt_version=self.verify_prompt.prompt_version,
            )
            verdicts = {result.id: result for result in answer.results}
        return [
            replace(item, findings=(*item.findings, *_llm_findings(verdicts.get(item.id))))
            if item in readable
            else item
            for item in ruled
        ]

    def rewrite(self, sentences: list[_Sentence]) -> list[_Sentence]:
        """New wording for the sentences the model could fix. Not checked yet."""
        system, prompt = self._render(self.rewrite_prompt, sentences, "Problem")
        answer = self._ask(
            prompt,
            RewriteAnswer,
            stage="tailor",
            system=system,
            prompt_version=self.rewrite_prompt.prompt_version,
        )
        by_id = {item.id: item for item in sentences}
        return [
            replace(
                by_id[new.id],
                item=SourcedText(text=new.text, source_ids=new.source_ids),
                findings=(),
            )
            for new in {new.id: new for new in answer.rewrites if new.id in by_id}.values()
        ]

    def _is_confidential(self, item: _Sentence) -> bool:
        return any(term.found_in(item.item.text) for term in self._bank.confidential_terms())

    def _render(
        self, prompt: LoadedPrompt, sentences: list[_Sentence], label: str
    ) -> tuple[str, str]:
        system, marker, body = prompt.text.partition(JOB_MARKER)
        if not marker:
            raise PromptError(f"Prompt {prompt.prompt_version} needs a {JOB_MARKER} line")
        blocks = "\n\n".join(self._describe(item, label) for item in sentences)
        return system.strip(), replace(prompt, text=body.strip()).render(sentences=blocks)

    def _describe(self, item: _Sentence, label: str) -> str:
        text = item.item.text
        for term in self._bank.confidential_terms():
            text = term.removed_from(text)
        kind = "summary sentence" if item.where == SUMMARY else "bullet"
        lines = [f"## {item.id} ({kind})", f"Sentence: {text}"]
        lines += [f"{label}: {finding.reason}" for finding in item.findings]

        cited = [self._facts[source] for source in item.item.source_ids if source in self._facts]
        for entry in [*self._bank.experience, *self._bank.projects, *self._bank.education]:
            facts = [fact for fact in cited if fact.parent_id == entry.id]
            if facts:
                lines.append(describe_entry(entry, facts))
        cited_ids = {fact.id for fact in cited}
        skills = [s.name for s in self._bank.skills if cited_ids & set(s.evidence)]
        if skills:
            lines.append(f"Skills these facts show: {', '.join(skills)}")
        return "\n".join(lines)


def describe_entry(item: Experience | Project | Education, facts: list[Fact]) -> str:
    """An entry and its facts as the LLM sees them, with their limits and status."""
    if isinstance(item, Experience):
        heading = f"{item.title}, {item.company} ({item.dates})"
    elif isinstance(item, Project):
        heading = f"{item.name} ({item.kind.value} project, {item.dates or 'no dates'})"
    else:
        heading = f"{item.degree}, {item.school} ({item.dates})"
    if isinstance(item, Project) and item.status is not None:
        heading += f" [{item.status.value}]"
    lines = [f"### {item.id}: {heading}"]
    if not isinstance(item, Education) and item.note:
        lines.append(f"Limits: {item.note}")
    for fact in facts:
        status = f" [{fact.status.value}]" if fact.status is not None else ""
        lines.append(f"- {fact.id} {fact.text}{status}")
        if fact.note:
            lines.append(f"  Limits: {fact.note}")
    return "\n".join(lines)


def _answers_for(ids: set[str]) -> type[VerifyAnswer]:
    """A schema that needs a result for every ID, so the client's one retry covers a gap."""

    class CheckedVerifyAnswer(VerifyAnswer):
        @model_validator(mode="after")
        def every_sentence_is_answered(self) -> CheckedVerifyAnswer:
            given = [result.id for result in self.results if result.id in ids]
            missing = sorted(ids - set(given))
            repeated = sorted({item for item in given if given.count(item) > 1})
            if missing or repeated:
                raise ValueError(f"results missing for {missing}, repeated for {repeated}")
            return self

    return CheckedVerifyAnswer


def _llm_findings(verdict: SentenceVerdict | None) -> list[Finding]:
    if verdict is None:
        return [Finding(verdict=Verdict.FAIL, rule="llm", reason="the fact check skipped it")]
    level = Verdict.WARN if verdict.supported else Verdict.FAIL
    found = [
        Finding(verdict=level, rule=f"llm_{issue.kind}", reason=issue.detail)
        for issue in verdict.issues
    ]
    if not verdict.supported and not found:
        found.append(
            Finding(verdict=level, rule="llm", reason="the fact check says it isn't supported")
        )
    return found


def _sentences(bank: ExperienceBank, resume: TailoredResume) -> list[_Sentence]:
    items = [*resume.summary]
    items += [b for entry in resume.experience + resume.projects for b in entry.bullets]
    places = check_resume(bank, resume).sentences
    return [
        _Sentence(id=f"s{index}", where=place.where, number=place.number, item=item)
        for index, (place, item) in enumerate(zip(places, items, strict=True), start=1)
    ]


# --- Replacements ---


def _base_wording(
    base: TailoredResume, failing: list[_Sentence], final: dict[str, _Sentence | None]
) -> list[_Sentence]:
    """For each failing sentence, the unused base sentence that shares most of its facts.

    Skipped when other sentences already cover the shared facts, which would repeat them. A role
    with no bullets left takes any unused base bullet.
    """
    base_items = {SUMMARY: base.summary}
    base_items |= {entry.entry_id: entry.bullets for entry in base.experience + base.projects}
    roles = {entry.entry_id for entry in base.experience}
    chosen: list[_Sentence] = []
    for item in failing:
        kept = [
            other
            for other in [*final.values(), *chosen]
            if other is not None and other.where == item.where
        ]
        used = {other.item.text for other in kept}
        covered = {source for other in kept for source in other.item.source_ids}
        cited = set(item.item.source_ids)
        needed = not kept and (item.where in roles or item.where == SUMMARY)

        def shared(candidate: SourcedText, cited: set[str] = cited) -> int:
            return len(cited & set(candidate.source_ids))

        options = [
            option
            for option in base_items.get(item.where, [])
            if option.text not in used and (needed or (cited & set(option.source_ids)) - covered)
        ]
        if options:
            chosen.append(replace(item, item=max(options, key=shared), findings=()))
    return chosen


def _fact_wording(
    bank: ExperienceBank, failing: list[_Sentence], final: dict[str, _Sentence | None]
) -> list[_Sentence]:
    """One fact, word for word, for each role that would otherwise have no bullets."""
    filled = {item.where for item in final.values() if item is not None}
    roles = {item.id for item in bank.experience}
    chosen = []
    for item in failing:
        if item.where in filled or item.where not in roles:
            continue
        facts = [fact for fact in bank.all_facts() if fact.parent_id == item.where]
        facts.sort(key=lambda fact: fact.id not in item.item.source_ids)
        for fact in facts:
            wording = SourcedText(text=fact.text, source_ids=[fact.id])
            findings = tuple(rule_check(bank, wording, entry_id=item.where))
            candidate = replace(item, item=wording, findings=findings)
            if not candidate.failed:
                chosen.append(candidate)
                filled.add(item.where)
                break
    return chosen


def _rebuild(resume: TailoredResume, final: dict[str, _Sentence | None]) -> TailoredResume:
    kept: dict[str, list[SourcedText]] = {}
    for item in final.values():
        if item is not None:
            kept.setdefault(item.where, []).append(item.item)
    missing = [entry.entry_id for entry in resume.experience if entry.entry_id not in kept]
    if missing:
        # Only possible when every fact of a role breaks a rule, such as `do_not_claim`.
        raise LLMOutputError(f"No usable bullet is left for: {', '.join(missing)}")

    def entries(items: list[ResumeEntry]) -> list[ResumeEntry]:
        return [
            ResumeEntry(entry_id=item.entry_id, bullets=kept[item.entry_id])
            for item in items
            if item.entry_id in kept
        ]

    return TailoredResume(
        summary=kept[SUMMARY],
        experience=entries(resume.experience),
        projects=entries(resume.projects),
        skill_ids=resume.skill_ids,
    )


# --- Terminal output ---


def format_report(report: VerifierReport) -> list[str]:
    counts = ", ".join(f"{report.count(action)} {action.value}" for action in Action)
    lines = [f"FACT CHECK ({counts})", *(f"  {note}" for note in report.notes)]
    for item in report.sentences:
        place = f"{item.where} {item.number}"
        if item.action != Action.KEPT:
            lines.append(f"  {item.action.value.upper()} {place}: {item.original}")
            lines += [f"      why: {reason}" for reason in item.reasons]
            if item.text is not None:
                lines.append(f"      now: {item.text}")
        lines += [f"  LOOK AGAIN at {place}: {warning}" for warning in item.warnings]
    return lines
