"""Check each resume sentence against the facts it cites, with rules and no LLM (S8.4).

Rules catch invented numbers, tools and names, banned terms, and unfinished work described as
live. They miss an unknown tool that is lowercase or starts the sentence, because it looks like an
ordinary word. They can't tell whether a real number is attached to the wrong result, or whether the
wording subtly overstates a fact. The LLM check is for that (S8.5).
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from enum import StrEnum

from pydantic import BaseModel, ConfigDict

from talent_radar.profile import BannedTerm, ExperienceBank, Fact, Skill, WorkStatus
from talent_radar.resume import SourcedText, TailoredResume


class Verdict(StrEnum):
    PASS = "pass"
    WARN = "warn"  # worth a second look
    FAIL = "fail"  # must not be used


class Finding(BaseModel):
    """One problem. `reason` may be sent to the LLM, so it never holds a confidential name."""

    model_config = ConfigDict(extra="forbid")

    verdict: Verdict
    rule: str
    reason: str


class SentenceReport(BaseModel):
    """`where` is `summary` or an entry ID, and `number` counts from 1 within it."""

    model_config = ConfigDict(extra="forbid")

    where: str
    number: int
    text: str
    findings: list[Finding]

    @property
    def verdict(self) -> Verdict:
        found = {finding.verdict for finding in self.findings}
        return next((v for v in (Verdict.FAIL, Verdict.WARN) if v in found), Verdict.PASS)


class RuleReport(BaseModel):
    """The rule check of a whole resume, one entry per sentence."""

    model_config = ConfigDict(extra="forbid")

    sentences: list[SentenceReport]

    def count(self, verdict: Verdict) -> int:
        return sum(sentence.verdict == verdict for sentence in self.sentences)


def check_resume(bank: ExperienceBank, resume: TailoredResume) -> RuleReport:
    """Run `rule_check()` on every summary sentence and bullet, in page order."""
    groups: list[tuple[str, str | None, list[SourcedText]]] = [("summary", None, resume.summary)]
    groups += [
        (entry.entry_id, entry.entry_id, entry.bullets)
        for entry in resume.experience + resume.projects
    ]
    return RuleReport(
        sentences=[
            SentenceReport(
                where=where,
                number=number,
                text=item.text,
                findings=rule_check(bank, item, entry_id=entry_id),
            )
            for where, entry_id, items in groups
            for number, item in enumerate(items, start=1)
        ]
    )


def rule_check(
    bank: ExperienceBank, sentence: SourcedText, *, entry_id: str | None = None
) -> list[Finding]:
    """Every problem found in `sentence`. Give a bullet's `entry_id`; leave it out for a summary."""
    known = {fact.id: fact for fact in bank.all_facts()}
    facts = [known[item] for item in sentence.source_ids if item in known]
    source = "\n".join(fact.text for fact in facts)
    text = sentence.text
    confidential = [
        _fail("never_mention", "it contains a confidential name")
        for item in bank.confidential_terms()
        if item.found_in(text)
    ][:1]
    # Hidden from the other rules, because their reasons quote the sentence.
    for item in bank.confidential_terms():
        text = item.removed_from(text)
    return [
        *confidential,
        *_check_sources(sentence, known, entry_id),
        *_check_numbers(text, source),
        *_check_names(text, source, facts, bank),
        *_check_banned_terms(text, bank),
        *_check_release_words(text, facts),
        *_check_risky_words(text, source, facts, bank),
        *_check_style(text),
    ]


def _fail(rule: str, reason: str) -> Finding:
    return Finding(verdict=Verdict.FAIL, rule=rule, reason=reason)


def _warn(rule: str, reason: str) -> Finding:
    return Finding(verdict=Verdict.WARN, rule=rule, reason=reason)


# --- Sources ---


def _check_sources(
    sentence: SourcedText, known: dict[str, Fact], entry_id: str | None
) -> Iterable[Finding]:
    for source_id in sentence.source_ids:
        if source_id not in known:
            yield _fail("source", f"unknown fact id: {source_id}")
        elif entry_id is not None and known[source_id].parent_id != entry_id:
            yield _fail("source", f"{source_id} belongs to another entry")


# --- Numbers ---

_UNITS = [
    "zero",
    "one",
    "two",
    "three",
    "four",
    "five",
    "six",
    "seven",
    "eight",
    "nine",
    "ten",
    "eleven",
    "twelve",
    "thirteen",
    "fourteen",
    "fifteen",
    "sixteen",
    "seventeen",
    "eighteen",
    "nineteen",
]
_TENS = ["twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"]
_WORD_VALUES = {word: value for value, word in enumerate(_UNITS)} | {
    word: value for value, word in enumerate(_TENS, start=2)
}
_WORD_VALUES |= {word: _WORD_VALUES[word] * 10 for word in _TENS}
_SCALES = {"hundred": 100, "thousand": 1_000, "million": 1_000_000, "billion": 1_000_000_000}
_SUFFIXES = {"k": 1_000, "m": 1_000_000, "b": 1_000_000_000}

_SMALL = "|".join([*_UNITS, *_TENS])
_WORD_NUMBER = re.compile(
    rf"\b(?:{_SMALL})(?:[ -](?:{'|'.join(_UNITS[1:10])}))?"
    rf"(?:[ -](?:{'|'.join(_SCALES)}))*\b",
    re.IGNORECASE,
)
# Whole phrases that state a number without digits. Applied before anything else.
_PHRASES = [
    (re.compile(pattern, re.IGNORECASE), digits)
    for pattern, digits in [
        (r"\b(?:doubl(?:ed|es|ing)|twice|two-?fold)\b", " 2x "),
        (r"\b(?:tripl(?:ed|es|ing)|three-?fold)\b", " 3x "),
        (r"\bquadrupl(?:ed|es|ing)\b", " 4x "),
        (r"\b(?:halv(?:ed|es|ing)|(?:in|by|than|over|about|nearly) half)\b", None),
    ]
]
# A letter directly before the digits makes it a name ("GPT-4o", "S3", "5G" is caught after).
_NUMBER = re.compile(
    r"(?<![\w.])(?<![A-Za-z]-)(?P<currency>\$)?(?P<digits>\d[\d,]*(?:\.\d+)?)"
    r"(?:(?P<suffix>[kmb])(?![A-Za-z]))?"
    r"(?:\s?(?P<scale>thousand|million|billion)\b)?"
    r"(?P<unit>\s?%|\s?percent\b|x\b)?(?![A-Za-z0-9])(?P<plus>\+)?",
    re.IGNORECASE,
)
_ABOVE = re.compile(r"(?:over|more than|at least|above|exceeding|upwards of)\s*$", re.IGNORECASE)
_BELOW = re.compile(r"(?:under|less than|fewer than|below|at most|up to)\s*$", re.IGNORECASE)
_ABOUT = re.compile(
    r"(?:about|around|approximately|approx\.?|roughly|nearly|almost|some|~)\s*$", re.IGNORECASE
)


class _Number(BaseModel):
    value: float
    unit: str  # "", "%", "x" or "$"
    bound: str  # "", "above", "below" or "about"
    shown: str

    @property
    def key(self) -> tuple[float, str]:
        return self.value, self.unit


def _numbers(text: str) -> list[_Number]:
    for pattern, digits in _PHRASES:
        text = pattern.sub(digits if digits else _half, text)
    text = _WORD_NUMBER.sub(_word_to_digits, text)
    found = []
    for match in _NUMBER.finditer(text):
        value = float(match["digits"].rstrip(",").replace(",", ""))
        value *= _SUFFIXES.get((match["suffix"] or "").lower(), 1)
        value *= _SCALES.get((match["scale"] or "").lower(), 1)
        unit = (match["unit"] or "").strip().lower().replace("percent", "%")
        before = text[: match.start()]
        bound = ""
        if match["plus"] or _ABOVE.search(before):
            bound = "above"
        elif _BELOW.search(before):
            bound = "below"
        elif _ABOUT.search(before):
            bound = "about"
        found.append(
            _Number(
                value=value,
                unit="$" if match["currency"] else unit,
                bound=bound,
                shown=match.group().strip(),
            )
        )
    return found


def _half(match: re.Match[str]) -> str:
    before, _, _ = match.group().rpartition(" ")
    return f"{before} 50%".strip() if before else "by 50%"


def _word_to_digits(match: re.Match[str]) -> str:
    words = re.split(r"[ -]", match.group().lower())
    # "one" is nearly always a pronoun or an article ("one of", "one schema"), not a count.
    if words == ["one"]:
        return match.group()
    value = 0
    for word in words:
        value = value * _SCALES[word] if word in _SCALES else value + _WORD_VALUES[word]
    return str(value)


def _check_numbers(text: str, source: str) -> Iterable[Finding]:
    cited: dict[tuple[float, str], set[str]] = {}
    for number in _numbers(source):
        cited.setdefault(number.key, set()).add(number.bound)
    for number in _numbers(text):
        bounds = cited.get(number.key)
        if bounds is None:
            yield _fail("number", f"{number.shown} isn't in the cited facts")
        elif number.bound in bounds:
            continue
        elif number.bound in {"above", "below"}:
            yield _fail("number", f"the cited facts don't say {number.bound} {number.shown}")
        elif number.bound == "" and "" not in bounds:
            wording = {"above": "more than", "below": "less than", "about": "about"}
            said = " or ".join(sorted(wording[item] for item in bounds))
            yield _warn("number", f"the cited facts say {said} {number.shown}")


# --- Names of products, companies and tools ---

# Everyday terms that are capitalized but claim nothing. Never add a tool, or a term that could be
# a claim of its own, such as "CEO", "B2B" or "MVP".
GENERAL_TERMS = frozenset(["ai", "llm", "llms", "api", "apis", "ui", "i"])
_TOKEN = re.compile(r"[A-Za-z0-9][\w+#]*(?:[./&-][\w+#]+)*[+#]*")
_AMOUNT = re.compile(r"[\d.,]+[kmb]", re.IGNORECASE)  # "1.5M", checked as a number
_SENTENCE_START = re.compile(r"(?:^|[.!?:]\s+|\n)[\"'(]*$")


def _check_names(
    text: str, source: str, facts: list[Fact], bank: ExperienceBank
) -> Iterable[Finding]:
    cited = {fact.id for fact in facts}
    shown_by_facts = [skill for skill in bank.skills if cited & set(skill.evidence)]
    supported = "\n".join([source, *(skill.name for skill in shown_by_facts)])
    allowed = _words(supported) | GENERAL_TERMS
    reported: set[str] = set()

    # Skills first, whatever their capitalization: "pytest" is a tool and has no capitals.
    for skill in bank.skills:
        for name in _skill_names(skill):
            if name.lower() in GENERAL_TERMS or not _mentions_skill(text, name):
                continue
            if not BannedTerm(term=name).found_in(supported):
                reported |= _words(name)
                yield _fail("name", f"{name} isn't in the cited facts or shown by them")
                break

    for match in _TOKEN.finditer(text):
        word = match.group()
        if not any(letter.isupper() for letter in word) or _AMOUNT.fullmatch(word):
            continue
        plain = word[1:].islower() or len(word) == 1
        if plain and _SENTENCE_START.search(text[: match.start()]):
            continue  # an ordinary first word, such as "Built"
        for part in _split_name(word, allowed):
            if part.lower() not in reported:
                reported.add(part.lower())
                yield _fail("name", f"{part} isn't in the cited facts")


def _words(text: str) -> set[str]:
    """Every word, plus the parts of joined ones: "LangGraph/FastAPI" and "AI-powered"."""
    found: set[str] = set()
    for match in _TOKEN.finditer(text):
        word = match.group().lower()
        found |= {word, *re.split(r"[/&-]", word)}
    return found - {""}


def _split_name(word: str, allowed: set[str]) -> list[str]:
    """The unsupported parts of `word` that look like names."""
    if _is_allowed(word, allowed):
        return []
    parts = re.split(r"[/&-]", word)
    # A model number is part of the name: "GPT-4" doesn't support "GPT-4o".
    if len(parts) == 1 or any(character.isdigit() for character in word):
        return [word]
    return [
        part
        for part in parts
        if any(letter.isupper() for letter in part) and not _is_allowed(part, allowed)
    ]


def _is_allowed(word: str, allowed: set[str]) -> bool:
    word = word.lower()
    return word in allowed or f"{word}s" in allowed or word.removesuffix("s") in allowed


def _skill_names(skill: Skill) -> list[str]:
    """ "Git/GitHub" is two names."""
    parts = skill.name.split("/")
    return parts if len(parts) > 1 and all(len(part) > 2 for part in parts) else [skill.name]


def _mentions_skill(text: str, name: str) -> bool:
    """Short or ordinary-looking names must match exactly: "react to" isn't React."""
    exact = name[1:].islower() and name[:1].isupper() and " " not in name
    return BannedTerm(term=name, case_sensitive=exact or len(name) <= 3).found_in(text)


# --- Banned terms ---


def _check_banned_terms(text: str, bank: ExperienceBank) -> Iterable[Finding]:
    for item in bank.do_not_claim:
        if item.found_in(text):
            yield _fail("do_not_claim", f"{item.term} is on the do_not_claim list")


# --- Unfinished work described as finished ---

_UNFINISHED = {WorkStatus.PROTOTYPE, WorkStatus.IN_DEVELOPMENT}
# "live postings" and "live updates" are fine, so "live" counts only when it means released.
_RELEASED = re.compile(
    r"\b(?:in production|to production|production(?!\s+(?:data|issue|incident|bug)s?\b)"
    r"|shipp(?:ed|ing)|launch(?:ed|ing)|released"
    r"|(?:now|is|are|was|were|went|go|goes|going|currently|already)\s+live"
    r"|live\s+(?:in|on|as|with|for|since|product|platform|system|service|app|tool)\b)\b",
    re.IGNORECASE,
)


def _check_release_words(text: str, facts: list[Fact]) -> Iterable[Finding]:
    match = _RELEASED.search(text)
    if match is None:
        return
    said = match.group().lower()
    unfinished = [fact for fact in facts if fact.status in _UNFINISHED]
    if unfinished:
        listed = ", ".join(f"{fact.id} is {_readable(fact.status)}" for fact in unfinished)
        yield _fail("status", f'"{said}" can\'t be used: {listed}')
    elif not any(fact.status == WorkStatus.LIVE or _RELEASED.search(fact.text) for fact in facts):
        yield _warn("status", f'"{said}": the bank doesn\'t say this work is live')


def _readable(status: WorkStatus | None) -> str:
    return (status or "").replace("_", " ")


# --- Wording that often overstates ---

_RISKY = {
    "led": r"\b(?:led|leading|leads)\b",
    "managed": r"\b(?:managed|managing|manages)\b",
    "architected": r"\b(?:architected|architecting)\b",
    "owned": r"\b(?:owned|owning|owns|ownership)\b",
    "directly with": r"\bdirectly with\b",
}
_LATEST = re.compile(r"\b(?:most recently|currently)\b", re.IGNORECASE)
_MANY_CLIENTS = re.compile(r"\b(?:clients|customers|enterprises|enterprise clients)\b", re.I)


def _check_risky_words(
    text: str, source: str, facts: list[Fact], bank: ExperienceBank
) -> Iterable[Finding]:
    for word, pattern in _RISKY.items():
        if re.search(pattern, text, re.IGNORECASE) and not re.search(
            pattern, source, re.IGNORECASE
        ):
            yield _warn("wording", f'the cited facts don\'t say "{word}"')

    latest = _LATEST.search(text)
    if latest:
        current = {item.id for item in bank.experience if item.dates.endswith("Present")}
        current |= {item.id for item in bank.projects if (item.dates or "").endswith("Present")}
        current = current or {bank.experience[0].id}
        if not any(fact.parent_id in current for fact in facts):
            yield _warn("wording", f'"{latest.group().lower()}" is used for earlier work')

    many = _MANY_CLIENTS.search(text)
    if many and not _MANY_CLIENTS.search(source):
        yield _warn("wording", f'the cited facts don\'t mention several "{many.group().lower()}"')


# --- Style ---

_FILLER = re.compile(
    r"\b(?:passionate|results-driven|leverag(?:ed|ing)|cutting-edge|proven track record"
    r"|spearheaded|synerg(?:y|ies)|seamless(?:ly)?)\b",
    re.IGNORECASE,
)


def _check_style(text: str) -> Iterable[Finding]:
    if "—" in text:
        yield _warn("style", "it has an em dash")
    filler = _FILLER.search(text)
    if filler:
        yield _warn("style", f'"{filler.group().lower()}" is filler')
