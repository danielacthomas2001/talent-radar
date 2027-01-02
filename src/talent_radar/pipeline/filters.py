"""Hard filters and same-title location grouping (S5.3).

Rules are conservative: if a check cannot tell, the job passes. LLM scoring is S5.4.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from difflib import SequenceMatcher
from typing import Protocol

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from talent_radar.db.models import Job, JobStatus, RemoteType, Run, RunKind
from talent_radar.db.repository import ACTED_ON_STATUSES, transition_status
from talent_radar.pipeline.dedupe import normalize_dedupe_part
from talent_radar.profile import ExperienceBank, Person, Preferences

SALARY_HOURLY_GUARD = 20_000
# Soft wording ("you might thrive if you have 5+ years") excuses this many years over the max.
SOFT_YEARS_MARGIN = 1
# Same-title postings less alike than this (0 to 1, by word) are treated as different roles.
SAME_ROLE_SIMILARITY = 0.85

_REMOTE_US = re.compile(
    r"remote[\s\-]*\(?\s*(us|usa|u\.s\.a?\.?|united states)\s*\)?"
    r"|(us|usa|united states)[\s\-]*remote",
    re.IGNORECASE,
)
# Words that name no particular place. A location made only of these is too vague to reject.
_VAGUE_LOCATION = re.compile(
    r"\bu\.s\.(?:a\.?)?"
    r"|\b(?:n/?a|tbd|tba|remote|friendly|travel|required|hybrid|on[\s-]?site|in[\s-]?office"
    r"|offices?|hq|headquarters|anywhere|flexible|various|multiple|locations?|distributed"
    r"|global|worldwide|nationwide|united states(?: of america)?|usa?|usca|north america"
    r"|americas|east|west|central|coast|within|the|only|based|work|from|home)\b",
    re.IGNORECASE,
)
_LETTER = re.compile(r"[^\W\d_]")
# "or"/"and" stay lowercase so "Portland, OR" and "US-OR-Remote" (Oregon) are not split.
_LOCATION_SEPARATOR = re.compile(r"[|;/&]|\s+(?:or|and)\s+")
# "CA" is California in "Menlo Park, CA" and "US-CA-Menlo Park", but Canada in
# "CA-Ontario-Toronto" and "Toronto, CA". Ontario is left out: it is also a California city.
_CALIFORNIA_CODE = re.compile(r"\bus-ca\b|(?<!-)\bca\b(?!-)", re.IGNORECASE)
_CANADIAN_PLACE = re.compile(
    r"\b(canada|toronto|vancouver|montr[eé]al|ottawa|calgary|edmonton|waterloo|qu[eé]bec"
    r"|british columbia|alberta)\b",
    re.IGNORECASE,
)
_YEARS_PLUS = re.compile(
    r"\b(\d+)\s*\+\s*(?:years?|yrs?)\b",
    re.IGNORECASE,
)
_YEARS_RANGE = re.compile(
    r"\b\d+\s*[-–—]\s*\d+\s*(?:years?|yrs?)\b",
    re.IGNORECASE,
)
# "Founded 15+ years ago" is company history, not a requirement.
_YEARS_AGO = re.compile(r"\s*ago\b", re.IGNORECASE)
_PREFERRED_NEAR = re.compile(
    r"preferred|or equivalent|a plus|nice to have|bonus",
    re.IGNORECASE,
)
# Section lead-ins, used to tell how firmly a bulleted "N+ years" is meant.
_OPTIONAL_SECTION = re.compile(
    r"strong candidates (?:may|might)|preferred (?:qualifications|experience|skills)"
    r"|nice[\s-]to[\s-]haves?|bonus",
    re.IGNORECASE,
)
_SOFT_SECTION = re.compile(
    r"\bideally\b|thrive in this role|(?:may|might) be a (?:\w+ )?fit"
    r"|(?:might look|looks?) (?:something )?like",
    re.IGNORECASE,
)
_FIRM_SECTION = re.compile(
    r"requirements?|qualifications?|required|must[\s-]haves?|responsibilities"
    r"|what you (?:have|need|bring)|what you'll (?:need|bring|do)"
    r"|what we(?:'re)? (?:look|require)|who you are|about you|in this role",
    re.IGNORECASE,
)
_SECTION_MAX_CHARS = 80
# Clearance already held, e.g. "Active TS/SCI clearance" or "active secret security clearance".
_ACTIVE_CLEARANCE = re.compile(
    r"\b(?:active|current)\s+(?:[\w./]+\s+){0,6}?clearance\b", re.IGNORECASE
)
# Text after it that means the clearance can be obtained later, or is only a plus.
_CLEARANCE_NOT_REQUIRED = re.compile(
    r"\bor\b.*\b(?:eligib\w*|willing\w*|ability|able|obtain)\b"
    r"|beneficial|desirable|desired|preferred|a plus|nice to have|bonus|not (?:required|necessary)",
    re.IGNORECASE,
)
_CLEARANCE_VALUED_SECTION = re.compile(r"what we value", re.IGNORECASE)
_NO_SPONSORSHIP = re.compile(
    r"no(?:t)?\s+(?:visa\s+)?sponsorship|will not sponsor|unable to sponsor|"
    r"cannot sponsor|sponsorship is not available|without sponsorship",
    re.IGNORECASE,
)
_NEEDS_SPONSORSHIP_ONLY = re.compile(
    r"must (?:require|need) (?:visa )?sponsorship|sponsorship required for (?:the )?candidate",
    re.IGNORECASE,
)
_CITIZEN_REQUIRED = re.compile(
    r"u\.?s\.?\s+citizen(?:ship)? required|must be a u\.?s\.?\s+citizen",
    re.IGNORECASE,
)

# Extra labels that count as a match for a preference entry.
_LOCATION_ALIASES: dict[str, tuple[str, ...]] = {
    # Bare "NY" is left out: "Buffalo, NY" is New York State, not New York City.
    "new york": ("new york", "nyc", "brooklyn", "manhattan", "queens", "bronx", "ny office"),
    "remote-us": ("remote-us", "remote us"),
    "miami": ("miami",),
    "south florida": (
        "south florida",
        "fort lauderdale",
        "ft lauderdale",
        "ft. lauderdale",
        "boca raton",
        "west palm beach",
        "palm beach",
        "coral gables",
        "doral",
        "aventura",
        "hollywood, fl",
        "hollywood fl",
    ),
    "chicago": ("chicago",),
    "california": (
        "california",
        "san francisco",
        "los angeles",
        "san diego",
        "san jose",
        "oakland",
        "palo alto",
        "mountain view",
        "sunnyvale",
        "santa clara",
        "irvine",
        "sacramento",
        "bay area",
        "silicon valley",
        "menlo park",
        "redwood city",
        "san mateo",
        "foster city",
        "burlingame",
        "san bruno",
        "cupertino",
        "fremont",
        "berkeley",
        "emeryville",
        "santa monica",
        "culver city",
        "el segundo",
        "pasadena",
        "costa mesa",
    ),
}


class FilterableJob(Protocol):
    title: str
    location: str | None
    remote_type: RemoteType
    description_text: str
    salary_max: int | None


@dataclass(frozen=True)
class RuleResult:
    rule: str
    passed: bool
    reason: str


Rule = Callable[[FilterableJob, Preferences, Person], RuleResult]


@dataclass
class FilterRunResult:
    checked: int = 0
    passed: int = 0
    filtered_out: int = 0
    duplicate: int = 0
    refiltered: int = 0
    dry_run: bool = False
    by_rule: dict[str, int] = field(default_factory=dict)
    run_id: int | None = None

    def counts(self) -> dict[str, int]:
        counts = {
            "checked": self.checked,
            "passed": self.passed,
            "filtered_out": self.filtered_out,
            "duplicate": self.duplicate,
            "refiltered": self.refiltered,
        }
        counts.update({f"rule_{name}": count for name, count in self.by_rule.items()})
        return counts


def apply_rules(
    job: FilterableJob, bank: ExperienceBank, rules: tuple[Rule, ...] | None = None
) -> RuleResult:
    """Return the first failing rule, or a pass from the last rule. Uses all rules by default."""
    last = RuleResult(rule="salary", passed=True, reason="passed")
    for rule in RULES if rules is None else rules:
        last = rule(job, bank.preferences, bank.person)
        if not last.passed:
            return last
    return last


def rule_title(job: FilterableJob, preferences: Preferences, person: Person) -> RuleResult:
    del person
    title = job.title
    if not any(_contains_phrase(title, keyword) for keyword in preferences.title_include):
        return RuleResult("title", False, "missing title_include keyword")
    # Wanted phrases are set aside first, so excluding "staff" keeps "Member of Technical Staff".
    remainder = _remove_phrases(title, preferences.title_include)
    for keyword in preferences.title_exclude:
        if _contains_phrase(remainder, keyword):
            return RuleResult("title", False, f"excluded title keyword {keyword!r}")
    return RuleResult("title", True, "title matches")


def rule_location(job: FilterableJob, preferences: Preferences, person: Person) -> RuleResult:
    del person
    location = (job.location or "").strip()
    if not location:
        return RuleResult("location", True, "location unknown")

    if _matches_preference(location, preferences.locations):
        return RuleResult("location", True, "location matches preferences")
    if _is_vague_location(location):
        return RuleResult("location", True, "location is remote or names no specific place")
    return RuleResult("location", False, f"location {location!r} is outside preferences")


def rule_exclude_phrases(
    job: FilterableJob, preferences: Preferences, person: Person
) -> RuleResult:
    del person
    haystack = f"{job.title}\n{job.description_text}".lower()
    for phrase in preferences.exclude_phrases:
        if phrase.lower() in haystack:
            return RuleResult("exclude_phrases", False, f"matched {phrase!r}")
    return RuleResult("exclude_phrases", True, "no excluded phrase")


def rule_clearance(job: FilterableJob, preferences: Preferences, person: Person) -> RuleResult:
    """Fail when a clearance must already be held. Willingness to obtain one passes."""
    del preferences
    if "clearance" in person.work_authorization.lower():
        return RuleResult("clearance", True, "clearance status is stated in the profile")
    text = f"{job.title}\n{job.description_text}"
    for match in _ACTIVE_CLEARANCE.finditer(text):
        rest_of_line = text[match.end() :].split("\n", 1)[0]
        if _CLEARANCE_NOT_REQUIRED.search(rest_of_line):
            continue
        if _section_firmness(text, match.start()) != "firm" or _is_valued_only(text, match.start()):
            continue
        return RuleResult("clearance", False, f"requires {' '.join(match.group().split())!r}")
    return RuleResult("clearance", True, "no clearance needed up front")


def rule_sponsorship(job: FilterableJob, preferences: Preferences, person: Person) -> RuleResult:
    del preferences
    text = f"{job.title}\n{job.description_text}"
    needs_sponsorship = _person_needs_sponsorship(person)
    if needs_sponsorship and _NO_SPONSORSHIP.search(text):
        return RuleResult("sponsorship", False, "posting does not offer needed sponsorship")
    if not needs_sponsorship and _NEEDS_SPONSORSHIP_ONLY.search(text):
        return RuleResult("sponsorship", False, "posting requires a sponsorship need")
    if _CITIZEN_REQUIRED.search(text) and "citizen" not in person.work_authorization.lower():
        return RuleResult("sponsorship", False, "posting requires US citizenship")
    return RuleResult("sponsorship", True, "work authorization fits or is unclear")


def rule_seniority(job: FilterableJob, preferences: Preferences, person: Person) -> RuleResult:
    del person
    text = f"{job.title}\n{job.description_text}"
    for match in _YEARS_PLUS.finditer(text):
        years = int(match.group(1))
        if years <= preferences.max_years_required:
            continue
        if _YEARS_AGO.match(text, match.end()):
            continue
        # Stay on the same line, so "Master's preferred" above does not make the years optional.
        before = text[max(0, match.start() - 40) : match.start()].rpartition("\n")[2]
        after = text[match.end() : match.end() + 40].partition("\n")[0]
        window = f"{before}{match.group()}{after}"
        if _PREFERRED_NEAR.search(window) or _YEARS_RANGE.search(window):
            continue
        firmness = _section_firmness(text, match.start())
        if firmness == "optional":
            continue
        if firmness == "soft" and years <= preferences.max_years_required + SOFT_YEARS_MARGIN:
            continue
        return RuleResult(
            "seniority",
            False,
            f"asks for {years}+ years; max is {preferences.max_years_required}",
        )
    return RuleResult("seniority", True, "seniority unclear or within range")


def rule_salary(job: FilterableJob, preferences: Preferences, person: Person) -> RuleResult:
    del person
    floor = preferences.min_base_salary
    posted_max = job.salary_max
    if floor is None or posted_max is None or posted_max < SALARY_HOURLY_GUARD:
        return RuleResult("salary", True, "salary unknown or floor unset")
    if posted_max < floor:
        return RuleResult("salary", False, f"posted max {posted_max} is below {floor}")
    return RuleResult("salary", True, "salary meets floor")


RULES = (
    rule_title,
    rule_location,
    rule_exclude_phrases,
    rule_clearance,
    rule_sponsorship,
    rule_seniority,
    rule_salary,
)
# Rules that need no job description, for checking a company's board (S16.2).
BOARD_RULES = (rule_title, rule_location)


def run_filters(
    session: Session,
    bank: ExperienceBank,
    *,
    dry_run: bool = False,
    refilter: bool = False,
) -> FilterRunResult:
    """Filter active `new` jobs, then group same-title passers as location duplicates."""
    result = FilterRunResult(
        dry_run=dry_run,
        by_rule={rule.__name__.removeprefix("rule_"): 0 for rule in RULES},
    )
    run = None
    if not dry_run:
        run = Run(kind=RunKind.SCORE, counts={}, errors=[])
        session.add(run)
        session.flush()
        result.run_id = run.id

    if refilter:
        result.refiltered = _reopen_filtered(session, dry_run=dry_run)

    statuses = [JobStatus.NEW]
    if refilter and dry_run:
        statuses.append(JobStatus.FILTERED_OUT)
    jobs = list(
        session.scalars(
            select(Job)
            .where(Job.status.in_(statuses), Job.is_active.is_(True))
            .order_by(Job.first_seen_at.asc(), Job.id.asc())
        ).all()
    )
    survivors: list[Job] = []
    for job in jobs:
        result.checked += 1
        outcome = apply_rules(job, bank)
        if outcome.passed:
            survivors.append(job)
            continue
        result.filtered_out += 1
        result.by_rule[outcome.rule] = result.by_rule.get(outcome.rule, 0) + 1
        if not dry_run:
            transition_status(
                job, JobStatus.FILTERED_OUT, reason=f"{outcome.rule}: {outcome.reason}"
            )

    result.duplicate = _group_location_duplicates(session, survivors, dry_run=dry_run)
    result.passed = len(survivors) - result.duplicate
    if run is not None:
        run.finished_at = datetime.now(UTC)
        run.counts = result.counts()
        session.flush()
    return result


def format_filter_summary(result: FilterRunResult) -> str:
    heading = "score dry-run" if result.dry_run else "score summary"
    lines = [heading]
    for rule in RULES:
        name = rule.__name__.removeprefix("rule_")
        lines.append(f"  {name:<16} {result.by_rule.get(name, 0)}")
    lines.extend(
        [
            f"  {'checked':<16} {result.checked}",
            f"  {'passed':<16} {result.passed}",
            f"  {'filtered_out':<16} {result.filtered_out}",
            f"  {'duplicate':<16} {result.duplicate}",
            f"  {'refiltered':<16} {result.refiltered}",
        ]
    )
    return "\n".join(lines)


def _reopen_filtered(session: Session, *, dry_run: bool) -> int:
    jobs = list(
        session.scalars(
            select(Job).where(Job.status == JobStatus.FILTERED_OUT, Job.is_active.is_(True))
        ).all()
    )
    if dry_run:
        return len(jobs)
    for job in jobs:
        transition_status(job, JobStatus.NEW, reason="refilter")
    session.flush()
    return len(jobs)


def _group_location_duplicates(session: Session, jobs: list[Job], *, dry_run: bool) -> int:
    """Mark repeats of the same role as duplicates of the job that stands for it.

    A role matches on company, normalized title and a similar description. Jobs already scored
    or acted on count too, so a city posted later isn't scored as a new role.
    """
    canonicals: dict[tuple[str, str], list[Job]] = defaultdict(list)
    for job in _already_assessed(session, jobs):
        canonicals[_role_key(job)].append(job)

    duplicates = 0
    for job in sorted(jobs, key=lambda item: (item.first_seen_at, item.id)):
        known = canonicals[_role_key(job)]
        canonical = next((item for item in known if _is_same_role(item, job)), None)
        if canonical is None:
            known.append(job)
            continue
        duplicates += 1
        if not dry_run:
            transition_status(job, JobStatus.DUPLICATE, reason="same role, another location")
            job.canonical_job_id = canonical.id
    return duplicates


def _already_assessed(session: Session, jobs: list[Job]) -> list[Job]:
    """Live scored jobs, and any I acted on, from the same companies as `jobs`."""
    names = {job.company_name for job in jobs}
    company_ids = {job.company_id for job in jobs if job.company_id is not None}
    return list(
        session.scalars(
            select(Job)
            .where(
                or_(Job.company_id.in_(company_ids), Job.company_name.in_(names)),
                or_(
                    and_(Job.status == JobStatus.SCORED, Job.is_active.is_(True)),
                    Job.status.in_(ACTED_ON_STATUSES),
                ),
            )
            .order_by(Job.first_seen_at.asc(), Job.id.asc())
        ).all()
    )


def _role_key(job: Job) -> tuple[str, str]:
    company = str(job.company_id) if job.company_id is not None else job.company_name.lower()
    return company, normalize_dedupe_part(job.title)


def _is_same_role(first: Job, second: Job) -> bool:
    if first.description_text == second.description_text:
        return True
    matcher = SequenceMatcher(
        None, first.description_text.split(), second.description_text.split(), autojunk=False
    )
    return matcher.ratio() >= SAME_ROLE_SIMILARITY


def _phrase_pattern(phrase: str) -> re.Pattern[str] | None:
    parts = [re.escape(part) for part in phrase.split()]
    if not parts:
        return None
    return re.compile(r"\b" + r"\s+".join(parts) + r"\b", re.IGNORECASE)


def _contains_phrase(text: str, phrase: str) -> bool:
    pattern = _phrase_pattern(phrase)
    return pattern is not None and pattern.search(text) is not None


def _remove_phrases(text: str, phrases: list[str]) -> str:
    """Drop multi-word phrases from `text`; single words are left alone."""
    for phrase in phrases:
        pattern = _phrase_pattern(phrase)
        if pattern is not None and len(phrase.split()) > 1:
            text = pattern.sub(" ", text)
    return text


def _section_firmness(text: str, position: int) -> str:
    """Return `optional`, `soft` or `firm` from the closest lead-in at or above `position`."""
    before = text[:position].replace("\u2019", "'")
    for index, line in enumerate(reversed(before.split("\n"))):
        # Index 0 is the sentence holding the match, so any length counts there.
        if index > 0 and len(line) > _SECTION_MAX_CHARS:
            continue
        if _OPTIONAL_SECTION.search(line):
            return "optional"
        if _SOFT_SECTION.search(line):
            return "soft"
        if _FIRM_SECTION.search(line):
            return "firm"
    return "firm"


def _is_valued_only(text: str, position: int) -> bool:
    """True when the closest short heading above `position` lists what is valued, not required."""
    for line in reversed(text[:position].split("\n")[:-1]):
        if _CLEARANCE_VALUED_SECTION.search(line):
            return True
        if len(line) <= _SECTION_MAX_CHARS and _FIRM_SECTION.search(line):
            return False
    return False


def _preference_aliases(preference: str) -> tuple[str, ...]:
    key = preference.strip().lower()
    aliases = _LOCATION_ALIASES.get(key, ())
    return (key, *aliases)


def location_mentions(location: str, place: str) -> bool:
    """True when `location` names `place`, e.g. "Brooklyn, NY" for "New York"."""
    return _matches_preference(location, [place])


def _matches_preference(location: str, preferences: list[str]) -> bool:
    lowered = location.lower()
    for preference in preferences:
        for alias in _preference_aliases(preference):
            if alias in {"remote-us", "remote us"}:
                if _REMOTE_US.search(lowered):
                    return True
                continue
            if re.search(rf"\b{re.escape(alias)}\b", lowered):
                return True
        if preference.strip().lower() == "california" and _mentions_california_code(location):
            return True
    return False


def _mentions_california_code(location: str) -> bool:
    return any(
        _CALIFORNIA_CODE.search(part) and not _CANADIAN_PLACE.search(part)
        for part in _LOCATION_SEPARATOR.split(location)
    )


def _is_vague_location(location: str) -> bool:
    """True when the location, or one of its alternatives, names no specific place."""
    parts = [location, *_LOCATION_SEPARATOR.split(location)]
    return any(
        part.strip() and not _LETTER.search(_VAGUE_LOCATION.sub(" ", part)) for part in parts
    )


def _person_needs_sponsorship(person: Person) -> bool:
    text = person.work_authorization.lower()
    if "no sponsorship" in text or "citizen" in text or "permanent resident" in text:
        return False
    return "sponsorship" in text
