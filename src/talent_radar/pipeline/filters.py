"""Hard filters and same-title location grouping (S5.3).

Rules are conservative: if a check cannot tell, the job passes. LLM scoring is S5.4.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Protocol

from sqlalchemy import select
from sqlalchemy.orm import Session

from talent_radar.db.models import Job, JobStatus, RemoteType, Run, RunKind
from talent_radar.db.repository import transition_status
from talent_radar.pipeline.dedupe import normalize_dedupe_part
from talent_radar.profile import ExperienceBank, Person, Preferences

SALARY_HOURLY_GUARD = 20_000

_NON_US_REMOTE = re.compile(
    r"\b(eu|europe|emea|uk|united kingdom|canada|india|latam|apac|australia|germany|ireland)\b",
    re.IGNORECASE,
)
_REMOTE_US = re.compile(
    r"remote[\s\-]*\(?\s*(us|usa|u\.s\.a?\.?|united states)\s*\)?"
    r"|(us|usa|united states)[\s\-]*remote",
    re.IGNORECASE,
)
_BARE_REMOTE = re.compile(r"\bremote\b", re.IGNORECASE)
_YEARS_PLUS = re.compile(
    r"\b(\d+)\s*\+\s*(?:years?|yrs?)\b",
    re.IGNORECASE,
)
_YEARS_RANGE = re.compile(
    r"\b\d+\s*[-–—]\s*\d+\s*(?:years?|yrs?)\b",
    re.IGNORECASE,
)
_PREFERRED_NEAR = re.compile(
    r"preferred|or equivalent|a plus|nice to have|bonus",
    re.IGNORECASE,
)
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
    "new york": ("new york", "nyc", "brooklyn", "manhattan", "queens"),
    "remote-us": ("remote-us", "remote us"),
    "miami": ("miami",),
    "south florida": (
        "south florida",
        "fort lauderdale",
        "boca raton",
        "west palm beach",
        "palm beach",
        "coral gables",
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
    ),
}

# Places we can recognise well enough to reject when they are not preferred.
_KNOWN_OTHER_PLACES = (
    "princeton",
    "seattle",
    "austin",
    "boston",
    "denver",
    "atlanta",
    "dallas",
    "houston",
    "philadelphia",
    "washington",
    "london",
    "toronto",
    "berlin",
    "paris",
    "dublin",
    "amsterdam",
)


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


def apply_rules(job: FilterableJob, bank: ExperienceBank) -> RuleResult:
    """Return the first failing rule, or a pass from the last rule."""
    last = RuleResult(rule="salary", passed=True, reason="passed")
    for rule in RULES:
        last = rule(job, bank.preferences, bank.person)
        if not last.passed:
            return last
    return last


def rule_title(job: FilterableJob, preferences: Preferences, person: Person) -> RuleResult:
    del person
    title = job.title
    if not any(_contains_phrase(title, keyword) for keyword in preferences.title_include):
        return RuleResult("title", False, "missing title_include keyword")
    for keyword in preferences.title_exclude:
        if _contains_phrase(title, keyword):
            return RuleResult("title", False, f"excluded title keyword {keyword!r}")
    return RuleResult("title", True, "title matches")


def rule_location(job: FilterableJob, preferences: Preferences, person: Person) -> RuleResult:
    del person
    location = (job.location or "").strip()
    if not location:
        return RuleResult("location", True, "location unknown")

    lowered = location.lower()
    if _matches_preference(lowered, preferences.locations):
        return RuleResult("location", True, "location matches preferences")

    remoteish = job.remote_type == RemoteType.REMOTE or bool(_BARE_REMOTE.search(location))
    if remoteish:
        if _NON_US_REMOTE.search(location) and not _REMOTE_US.search(location):
            if _has_remote_us(preferences.locations):
                return RuleResult("location", False, "remote role is outside the US")
            return RuleResult("location", True, "non-US remote left for the LLM")
        # Bare "Remote" and Remote-US forms pass.
        return RuleResult("location", True, "remote location accepted")

    if _known_other_place(lowered, preferences.locations):
        return RuleResult("location", False, f"location {location!r} is outside preferences")
    return RuleResult("location", True, "location unclear")


def rule_exclude_phrases(
    job: FilterableJob, preferences: Preferences, person: Person
) -> RuleResult:
    del person
    haystack = f"{job.title}\n{job.description_text}".lower()
    for phrase in preferences.exclude_phrases:
        if phrase.lower() in haystack:
            return RuleResult("exclude_phrases", False, f"matched {phrase!r}")
    return RuleResult("exclude_phrases", True, "no excluded phrase")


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
        window = text[max(0, match.start() - 40) : match.end() + 40]
        if _PREFERRED_NEAR.search(window) or _YEARS_RANGE.search(window):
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
    rule_sponsorship,
    rule_seniority,
    rule_salary,
)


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

    result.duplicate = _group_location_duplicates(survivors, dry_run=dry_run)
    result.passed = len(survivors) - result.duplicate
    if run is not None:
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
    if not result.dry_run:
        lines.append("  scoring is not implemented yet; passing jobs stay new")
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


def _group_location_duplicates(jobs: list[Job], *, dry_run: bool) -> int:
    groups: dict[tuple[str, str], list[Job]] = defaultdict(list)
    for job in jobs:
        company = str(job.company_id) if job.company_id is not None else job.company_name
        groups[(company.lower(), normalize_dedupe_part(job.title))].append(job)

    duplicates = 0
    for group in groups.values():
        if len(group) < 2:
            continue
        canonical = min(group, key=lambda item: (item.first_seen_at, item.id))
        for job in group:
            if job.id == canonical.id:
                continue
            duplicates += 1
            if not dry_run:
                transition_status(job, JobStatus.DUPLICATE, reason="same role, another location")
                job.canonical_job_id = canonical.id
    return duplicates


def _contains_phrase(text: str, phrase: str) -> bool:
    parts = [re.escape(part) for part in phrase.lower().split() if part]
    if not parts:
        return False
    pattern = r"\b" + r"\s+".join(parts) + r"\b"
    return re.search(pattern, text.lower()) is not None


def _preference_aliases(preference: str) -> tuple[str, ...]:
    key = preference.strip().lower()
    aliases = _LOCATION_ALIASES.get(key, ())
    return (key, *aliases)


def _matches_preference(location: str, preferences: list[str]) -> bool:
    for preference in preferences:
        for alias in _preference_aliases(preference):
            if alias in {"remote-us", "remote us"}:
                if _REMOTE_US.search(location):
                    return True
                continue
            if re.search(rf"\b{re.escape(alias)}\b", location):
                return True
        if preference.strip().lower() in {"california"} and re.search(r"\bca\b", location):
            return True
    return False


def _has_remote_us(preferences: list[str]) -> bool:
    return any(item.strip().lower() in {"remote-us", "remote us"} for item in preferences)


def _known_other_place(location: str, preferences: list[str]) -> bool:
    preferred = " ".join(
        alias for preference in preferences for alias in _preference_aliases(preference)
    )
    for place in _KNOWN_OTHER_PLACES:
        if re.search(rf"\b{re.escape(place)}\b", location) and place not in preferred:
            return True
    return False


def _person_needs_sponsorship(person: Person) -> bool:
    text = person.work_authorization.lower()
    if "no sponsorship" in text or "citizen" in text or "permanent resident" in text:
        return False
    return "sponsorship" in text
