"""Build and render the daily digest (S6.1). `notify/` sends it.

`build_digest()` only reads. Call `record_digest()` once the digest has been delivered, so a
preview or a failed send doesn't use up the jobs in it.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from jinja2 import Environment, PackageLoader, StrictUndefined
from sqlalchemy import ColumnElement, case, func, select
from sqlalchemy.orm import Session

from talent_radar.db.models import (
    Assessment,
    Draft,
    DraftStatus,
    FitDecision,
    Job,
    JobStatus,
    Run,
    RunKind,
)
from talent_radar.db.repository import latest_assessment_ids
from talent_radar.pipeline.assess import _all_locations

# Jobs posted longer ago than each of these go below all newer ones, whatever their decision.
# They are never hidden, because some companies keep one posting up for years while they hire.
AGE_CUTOFFS_DAYS = (90, 365)
# Order within `apply`, then within `maybe`, for jobs in the same age group: points for a job
# posted right now, which halve every `RECENCY_HALF_LIFE_DAYS`, plus the fit score (0 to 100)
# times its weight.
RECENCY_POINTS = 60
RECENCY_HALF_LIFE_DAYS = 14
SCORE_WEIGHT = 0.4

_RULE_PREFIX = "rule_"
# A sentence ends at punctuation, but not inside "U.S. Government" or "e.g. Python".
_SENTENCE_END = re.compile(r"(?<=[.!?])(?<!\.[A-Za-z]\.)\s+")
_WEB_URL = re.compile(r"https?://\S+", re.IGNORECASE)
_MARKDOWN_SPECIAL = re.compile(r"([\\`*_\[\]<>|])")


@dataclass(frozen=True)
class DigestJob:
    job_id: int
    company: str
    title: str
    url: str
    score: int
    decision: str
    reason: str
    caveats: list[str]  # why the decision is lower than the score suggests
    locations: list[str]  # its own, then those of live postings grouped under it

    @property
    def link(self) -> str | None:
        """The posting's URL if it is a plain web address, so nothing else becomes clickable."""
        return self.url if _WEB_URL.fullmatch(self.url) else None


@dataclass(frozen=True)
class DigestDraft:
    draft_id: int
    type: str
    company: str
    title: str


@dataclass(frozen=True)
class Digest:
    built_at: datetime
    jobs: list[DigestJob]
    more_jobs: int  # eligible jobs that didn't fit; they stay eligible for the next digest
    drafts: list[DigestDraft]
    filtered: dict[str, int]  # rule name -> jobs dropped since the last digest
    budget_reached: bool
    waiting_to_score: int
    problems: list[str] = field(default_factory=list)  # what went wrong earlier in a daily run


def build_digest(
    session: Session, *, top_n: int, now: datetime | None = None, problems: Sequence[str] = ()
) -> Digest:
    """Collect the best matches not shown before, and what happened since the last digest."""
    built_at = now or datetime.now(UTC)
    past_digests = session.scalars(
        select(Run).where(Run.kind == RunKind.DIGEST).order_by(Run.started_at)
    ).all()
    shown = {job_id for run in past_digests for job_id in (run.counts or {}).get("job_ids", [])}
    jobs, eligible = _top_jobs(session, shown, top_n, built_at)
    score_runs = _score_runs_since(session, past_digests[-1].started_at if past_digests else None)
    return Digest(
        built_at=built_at,
        jobs=jobs,
        more_jobs=eligible - len(jobs),
        drafts=_waiting_drafts(session),
        filtered=_filter_counts(score_runs),
        budget_reached=_budget_reached(score_runs),
        waiting_to_score=session.scalar(
            select(func.count())
            .select_from(Job)
            .where(Job.status == JobStatus.NEW, Job.is_active.is_(True))
        )
        or 0,
        problems=list(problems),
    )


def record_digest(session: Session, digest: Digest) -> Run:
    """Save that `digest` was delivered. Its jobs won't appear in a later one."""
    run = Run(
        kind=RunKind.DIGEST,
        started_at=digest.built_at,
        finished_at=datetime.now(UTC),
        counts={
            "jobs": len(digest.jobs),
            "more_jobs": digest.more_jobs,
            "drafts": len(digest.drafts),
            "job_ids": [job.job_id for job in digest.jobs],
        },
        errors=[],
    )
    session.add(run)
    session.flush()
    return run


def render_html(digest: Digest) -> str:
    return _render("digest.html.j2", digest, autoescape=True)


def render_markdown(digest: Digest) -> str:
    return _render("digest.md.j2", digest, autoescape=False)


def _top_jobs(
    session: Session, shown: set[int], top_n: int, now: datetime
) -> tuple[list[DigestJob], int]:
    """The best `top_n` jobs, and how many were eligible in total."""
    eligible = (
        select(Job, Assessment)
        .join(Assessment, Assessment.job_id == Job.id)
        .where(
            Assessment.id.in_(latest_assessment_ids()),
            Assessment.decision != FitDecision.SKIP,
            Job.status == JobStatus.SCORED,
            Job.is_active.is_(True),
            Job.id.not_in(shown),
        )
    )
    total = session.scalar(select(func.count()).select_from(eligible.subquery())) or 0
    rows = session.execute(eligible.order_by(*match_order(now), Job.id).limit(top_n)).all()
    jobs = [
        DigestJob(
            job_id=job.id,
            company=job.company_name,
            title=job.title,
            url=job.url,
            score=assessment.fit_score,
            decision=assessment.decision.value,
            reason=_first_sentence(assessment.reasoning),
            caveats=list(assessment.decision_reasons or []),
            locations=_all_locations(session, job),
        )
        for job, assessment in rows
    ]
    return jobs, total


def match_order(now: datetime) -> list[ColumnElement[Any]]:
    """Age group, then `apply` before `maybe` before unscored, then recency mixed with score."""
    age_days = _age_days(now)
    newest_first = [(age_days <= cutoff, group) for group, cutoff in enumerate(AGE_CUTOFFS_DAYS)]
    return [
        case(*newest_first, else_=len(AGE_CUTOFFS_DAYS)),
        case(
            (Assessment.decision == FitDecision.APPLY, 0),
            (Assessment.decision == FitDecision.MAYBE, 1),
            else_=2,
        ),
        _rank(age_days).desc().nulls_last(),
    ]


def _age_days(now: datetime) -> ColumnElement[Any]:
    """Days since a job was posted (else first seen). A future date counts as today."""
    posted = func.coalesce(Job.posted_at, Job.first_seen_at)
    return func.greatest(func.extract("epoch", now - posted) / 86400.0, 0)


def _rank(age_days: ColumnElement[Any]) -> ColumnElement[float]:
    """Mixes how recently a job was posted with its fit score."""
    recency = func.power(0.5, age_days / RECENCY_HALF_LIFE_DAYS)
    return RECENCY_POINTS * recency + SCORE_WEIGHT * Assessment.fit_score


def _waiting_drafts(session: Session) -> list[DigestDraft]:
    rows = session.execute(
        select(Draft, Job)
        .join(Job, Draft.job_id == Job.id)
        .where(
            Draft.status == DraftStatus.DRAFT,
            Job.is_active.is_(True),
            # An unchecked draft leaves its job `shortlisted`, so it isn't ready to look at.
            Job.status == JobStatus.DRAFT_READY,
        )
        .order_by(Draft.created_at, Draft.id)
    ).all()
    return [
        DigestDraft(draft.id, draft.type.value, job.company_name, job.title) for draft, job in rows
    ]


def _score_runs_since(session: Session, since: datetime | None) -> list[Run]:
    """Scoring runs started after `since`, oldest first. All of them if there was no digest."""
    statement = select(Run).where(Run.kind == RunKind.SCORE).order_by(Run.started_at, Run.id)
    if since is not None:
        statement = statement.where(Run.started_at > since)
    return list(session.scalars(statement).all())


def _filter_counts(runs: list[Run]) -> dict[str, int]:
    totals: Counter[str] = Counter()
    for run in runs:
        for name, count in (run.counts or {}).items():
            if name.startswith(_RULE_PREFIX) and count:
                totals[name.removeprefix(_RULE_PREFIX)] += count
    return dict(sorted(totals.items(), key=lambda item: (-item[1], item[0])))


def _budget_reached(runs: list[Run]) -> bool:
    """Whether the latest finished scoring hit the limit. Killed runs never saved an answer."""
    outcomes = [(run.counts or {}).get("budget_reached") for run in runs]
    finished = [outcome for outcome in outcomes if outcome is not None]
    return bool(finished and finished[-1])


def _first_sentence(text: str) -> str:
    return _SENTENCE_END.split(" ".join(text.split()), maxsplit=1)[0]


def _escape_markdown(text: str) -> str:
    return _MARKDOWN_SPECIAL.sub(r"\\\1", " ".join(text.split()))


def _markdown_url(url: str) -> str:
    """Encode the characters that would end a Markdown link early."""
    return url.replace("(", "%28").replace(")", "%29")


def _render(template: str, digest: Digest, *, autoescape: bool) -> str:
    environment = Environment(
        loader=PackageLoader("talent_radar", "render/templates"),
        autoescape=autoescape,
        undefined=StrictUndefined,
        trim_blocks=True,
        lstrip_blocks=True,
        keep_trailing_newline=True,
    )
    environment.filters["md"] = _escape_markdown
    environment.filters["md_url"] = _markdown_url
    day = digest.built_at.astimezone()  # my local date, not UTC's
    return environment.get_template(template).render(
        digest=digest, day=f"{day:%A, %B} {day.day}, {day.year}"
    )
