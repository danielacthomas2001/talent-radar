"""Score jobs that passed the hard filters against the experience bank (S5.4).

The LLM collects evidence, `fit.py` checks it and computes the score. Every job is committed on
its own, so a crash loses only the calls in progress (`SCORE_CONCURRENCY` at most).
"""

from __future__ import annotations

import logging
import threading
from collections import deque
from collections.abc import Callable
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from talent_radar.config import ConfigError, Settings
from talent_radar.db.models import (
    Assessment,
    Company,
    FitDecision,
    Job,
    JobStatus,
    Run,
    RunKind,
)
from talent_radar.db.repository import transition_status
from talent_radar.llm.call_log import CallRecord, DbCallLogger
from talent_radar.llm.client import (
    BudgetExceeded,
    LLMOutputError,
    _start_of_today,
    build_llm_client,
)
from talent_radar.llm.prompts import LoadedPrompt, PromptError, load_prompt
from talent_radar.pipeline.filters import _matches_preference
from talent_radar.pipeline.fit import FitResult, JobEvidence, check_evidence, score_evidence
from talent_radar.profile import ExperienceBank

logger = logging.getLogger(__name__)

# Divides the prompt file into the part shared by every job (cached) and the per-job part.
JOB_MARKER = "<!-- job -->"
# Provider failures in a row (network, rate limit, bad key) before the run gives up.
MAX_PROVIDER_FAILURES = 3


@dataclass(frozen=True)
class AssessPrompt:
    """The rendered prefix every job shares, and the template for one job."""

    system: str
    job: LoadedPrompt

    @property
    def version(self) -> str:
        return self.job.prompt_version


@dataclass(frozen=True)
class ScoredJob:
    job_id: int
    company: str
    title: str
    url: str
    fit: FitResult


@dataclass
class ScoreRunResult:
    pending: int = 0
    errored: int = 0
    provider_failures: int = 0
    remaining: int = 0
    cost_usd: Decimal = Decimal(0)  # this run
    spent_today_usd: Decimal = Decimal(0)  # every logged call since midnight
    stopped: str | None = None  # why the run ended early
    budget_reached: bool = False
    scored: list[ScoredJob] = field(default_factory=list)
    errors: list[dict[str, Any]] = field(default_factory=list)
    run_id: int | None = None

    def counts(self) -> dict[str, int]:
        decisions = {
            decision.value: sum(item.fit.decision == decision for item in self.scored)
            for decision in FitDecision
        }
        return {
            "to_score": self.pending,
            "scored": len(self.scored),
            **decisions,
            "errored": self.errored,
            "provider_failures": self.provider_failures,
            "remaining": self.remaining,
            "budget_reached": int(self.budget_reached),
        }


class _BufferedCallLogger:
    """Collects call records from worker threads for the main thread to save.

    A database session can't be shared between threads, so `log()` and `cost_since()`, which
    workers call, only touch memory. `save()` and the constructor are for the main thread.
    """

    def __init__(self, session: Session) -> None:
        self._db = DbCallLogger(session)
        self._lock = threading.Lock()
        self._unsaved: list[CallRecord] = []
        self.saved: list[CallRecord] = []
        self._day = _start_of_today()
        self._spent_in_db = self._db.cost_since(self._day)

    def log(self, record: CallRecord) -> None:
        with self._lock:
            self._unsaved.append(record)

    def cost_since(self, start: datetime) -> Decimal:
        with self._lock:
            # After midnight the stored total is yesterday's, until the next save refreshes it.
            in_db = self._spent_in_db if start == self._day else Decimal(0)
            return in_db + _total_cost([r for r in self._unsaved if r.created_at >= start])

    def save(self, job_id: int) -> list[CallRecord]:
        """Write a finished job's records to the database and return them."""
        with self._lock:
            records = [record for record in self._unsaved if record.job_id == job_id]
        for record in records:
            self._db.log(record)
        day = _start_of_today()
        spent = self._db.cost_since(day)
        # Swap both together, so no record is ever missing from `cost_since()`.
        with self._lock:
            self._unsaved = [record for record in self._unsaved if record.job_id != job_id]
            self._day, self._spent_in_db = day, spent
        self.saved.extend(records)
        return records


def build_assess_prompt(
    bank: ExperienceBank, *, today: date | None = None, prompt: LoadedPrompt | None = None
) -> AssessPrompt:
    loaded = prompt if prompt is not None else load_prompt("assess")
    # Split before filling anything in, so text from a posting can't move the boundary.
    shared, marker, per_job = loaded.text.partition(JOB_MARKER)
    if not marker:
        raise PromptError(f"Prompt {loaded.prompt_version} needs a {JOB_MARKER} line")

    history = [f"- {item.title}, {item.company} ({item.dates})" for item in bank.experience]
    history += [f"- {item.degree}, {item.school} ({item.dates})" for item in bank.education]
    system = replace(loaded, text=shared).render(
        today=(today or date.today()).isoformat(),
        location=bank.person.location,
        work_authorization=bank.person.work_authorization,
        target_roles=", ".join(bank.preferences.target_roles) or "not specified",
        history="\n".join(history),
        facts="\n".join(f"{fact.id} [{fact.tier.value}] {fact.text}" for fact in bank.all_facts()),
        skills="\n".join(
            f"- {skill.name}: {', '.join(skill.evidence) or 'no supporting facts'}"
            for skill in bank.skills
        ),
    )
    return AssessPrompt(system=system.strip(), job=replace(loaded, text=per_job.strip()))


def render_job(prompt: AssessPrompt, job: Job, locations: list[str]) -> str:
    return prompt.job.render(
        company=job.company_name,
        title=job.title,
        locations="; ".join(locations) or "not listed",
        pay=_format_pay(job),
        description=job.description_text,
    )


def judge(
    bank: ExperienceBank, job: Job, locations: list[str], evidence: JobEvidence
) -> tuple[JobEvidence, FitResult]:
    """Check the model's evidence about `job`, then score it."""
    checked = check_evidence(evidence, bank, f"{job.title}\n{job.description_text}")
    preferred_city = bank.preferences.locations[:1]
    in_city = any(_matches_preference(place, preferred_city) for place in locations)
    return checked, score_evidence(checked, in_preferred_city=in_city)


def reopen_errored(session: Session) -> int:
    """Move `errored` jobs back to `new`, so the filters and scorer see them again."""
    jobs = session.scalars(select(Job).where(Job.status == JobStatus.ERRORED)).all()
    for job in jobs:
        transition_status(job, JobStatus.NEW, reason="retry after error")
    session.flush()
    return len(jobs)


def run_scoring(
    session: Session,
    settings: Settings,
    bank: ExperienceBank,
    *,
    limit: int | None = None,
    max_cost_usd: float | None = None,
    rescore: bool = False,
    run_id: int | None = None,
    on_progress: Callable[[int, int, Decimal], None] | None = None,
) -> ScoreRunResult:
    """Score active `new` jobs, best companies first. Run `run_filters()` before this.

    `run_id` adds the results to an existing run (the filter step's). `rescore` also scores
    jobs that already have an assessment, adding a new one and keeping the old.
    `on_progress(done, total, cost_so_far)` is called after each job.

    `SCORE_CONCURRENCY` calls run at once. When the run stops early, or on Ctrl+C, calls already
    in progress are finished and saved, because they are paid for either way.
    """
    calls = _BufferedCallLogger(session)
    client = build_llm_client(settings, calls, max_cost_usd=max_cost_usd)
    prompt = build_assess_prompt(bank)
    model = settings.model_for_stage("assess")

    run = session.get(Run, run_id) if run_id is not None else None
    if run is None:
        run = Run(kind=RunKind.SCORE, counts={}, errors=[])
        session.add(run)
        session.flush()
    jobs = _jobs_to_score(session, rescore=rescore)
    _mark_companies_matched(session, jobs)
    result = ScoreRunResult(pending=len(jobs), run_id=run.id)
    session.commit()

    batch = jobs if limit is None else jobs[:limit]
    waiting = deque(batch)
    in_progress: dict[Future[JobEvidence], tuple[Job, list[str]]] = {}
    done = 0
    failures_in_a_row = 0

    # Workers only call the LLM. Everything that touches the session stays on this thread.
    with ThreadPoolExecutor(max_workers=settings.score_concurrency) as pool:
        while True:
            # The first job runs alone, so the rest can reuse the profile it puts in the cache.
            slots = settings.score_concurrency if done else 1
            while waiting and result.stopped is None and len(in_progress) < slots:
                job = waiting.popleft()
                locations = _all_locations(session, job)
                future = pool.submit(
                    client.complete_structured,
                    render_job(prompt, job, locations),
                    JobEvidence,
                    stage="assess",
                    system=prompt.system,
                    prompt_version=prompt.version,
                    job_id=job.id,
                    run_id=run.id,
                )
                in_progress[future] = (job, locations)
            if not in_progress:
                break
            try:
                finished, _ = wait(in_progress, return_when=FIRST_COMPLETED)
            except KeyboardInterrupt:
                if result.stopped is not None:
                    raise  # second Ctrl+C: don't wait
                result.stopped = "interrupted"
                logger.warning("stopping", extra={"calls_in_progress": len(in_progress)})
                continue

            for future in finished:
                job, locations = in_progress.pop(future)
                records = calls.save(job.id)
                try:
                    evidence, fit = judge(bank, job, locations, future.result())
                except BudgetExceeded as error:
                    # Calls already in progress can hit the limit too; one report is enough.
                    if not result.budget_reached:
                        result.budget_reached = True
                        result.errors.append({"error": str(error)})
                    result.stopped = result.stopped or str(error)
                    session.commit()
                    continue
                except LLMOutputError as error:
                    failures_in_a_row = 0
                    result.errored += 1
                    result.errors.append({"job_id": job.id, "error": str(error)})
                    # A failed re-score leaves the job's earlier assessment standing.
                    if job.status == JobStatus.NEW:
                        transition_status(job, JobStatus.ERRORED, reason=str(error))
                except (ConfigError, SQLAlchemyError):
                    raise
                except Exception as error:
                    # The provider failed, not this job, so it stays `new` for the next run.
                    failures_in_a_row += 1
                    result.provider_failures += 1
                    message = (records[-1].error if records else None) or type(error).__name__
                    result.errors.append({"job_id": job.id, "error": message})
                    logger.warning(
                        "scoring call failed", extra={"job_id": job.id, "error": message}
                    )
                    if failures_in_a_row >= MAX_PROVIDER_FAILURES and result.stopped is None:
                        result.stopped = f"{failures_in_a_row} LLM calls failed in a row: {message}"
                else:
                    failures_in_a_row = 0
                    session.add(_to_assessment(job, evidence, fit, records, model, prompt.version))
                    if job.status == JobStatus.NEW:
                        transition_status(job, JobStatus.SCORED)
                    result.scored.append(
                        ScoredJob(job.id, job.company_name, job.title, job.url, fit)
                    )
                session.commit()
                done += 1
                if on_progress is not None:
                    on_progress(done, len(batch), _total_cost(calls.saved))

    result.remaining = result.pending - len(result.scored) - result.errored
    result.cost_usd = _total_cost(calls.saved)
    result.spent_today_usd = calls.cost_since(_start_of_today())
    run.counts = {**(run.counts or {}), **result.counts()}
    run.errors = [*(run.errors or []), *result.errors]
    run.total_cost_usd = (run.total_cost_usd or Decimal(0)) + result.cost_usd
    run.finished_at = datetime.now(UTC)
    session.commit()
    return result


def format_score_summary(result: ScoreRunResult, *, top: int = 20) -> str:
    lines = ["fit scoring"]
    lines.extend(f"  {name:<18} {count}" for name, count in result.counts().items())
    lines.append(f"  {'cost':<18} ${result.cost_usd:.4f}")
    lines.append(f"  {'spent today':<18} ${result.spent_today_usd:.4f}")
    if result.stopped:
        lines.append(f"  stopped early: {result.stopped}")
    order = [FitDecision.APPLY, FitDecision.MAYBE]
    best = sorted(
        (item for item in result.scored if item.fit.decision in order),
        key=lambda item: (order.index(item.fit.decision), -item.fit.score),
    )
    if best:
        lines.append("best matches")
    for item in best[:top]:
        note = f" ({'; '.join(item.fit.reasons)})" if item.fit.reasons else ""
        lines.append(
            f"  {item.fit.score:>3} {item.fit.decision.value:<6} "
            f"#{item.job_id} {item.company}: {item.title}{note}"
        )
    return "\n".join(lines)


def _total_cost(records: list[CallRecord]) -> Decimal:
    return sum((record.cost_usd for record in records), Decimal(0))


def _jobs_to_score(session: Session, *, rescore: bool) -> list[Job]:
    statuses = [JobStatus.NEW, JobStatus.SCORED] if rescore else [JobStatus.NEW]
    return list(
        session.scalars(
            select(Job)
            .outerjoin(Company, Job.company_id == Company.id)
            .where(Job.status.in_(statuses), Job.is_active.is_(True))
            .order_by(
                Company.priority.desc().nulls_last(),
                func.coalesce(Job.posted_at, Job.first_seen_at).desc(),
                Job.id.asc(),
            )
        ).all()
    )


def _mark_companies_matched(session: Session, jobs: list[Job]) -> None:
    ids = {job.company_id for job in jobs if job.company_id and job.status == JobStatus.NEW}
    now = datetime.now(UTC)
    for company in session.scalars(select(Company).where(Company.id.in_(ids))):
        company.last_matched_at = now


def _all_locations(session: Session, job: Job) -> list[str]:
    """The job's location plus those of live postings grouped under it."""
    others = session.scalars(
        select(Job.location)
        .where(
            Job.canonical_job_id == job.id,
            Job.status == JobStatus.DUPLICATE,
            Job.is_active.is_(True),
        )
        .order_by(Job.id)
    ).all()
    return list(dict.fromkeys(place for place in [job.location, *others] if place))


def _to_assessment(
    job: Job,
    evidence: JobEvidence,
    fit: FitResult,
    calls: list[CallRecord],
    model: str,
    prompt_version: str,
) -> Assessment:
    return Assessment(
        job_id=job.id,
        model=model,
        prompt_version=prompt_version,
        fit_score=fit.score,
        decision=fit.decision,
        decision_reasons=fit.reasons,
        evidence=evidence.model_dump(mode="json"),
        matches=[
            {"requirement": item.text, "status": item.status, "fact_ids": item.fact_ids}
            for item in evidence.requirements
            if item.status != "missing"
        ],
        gaps=[item.text for item in evidence.requirements if item.status == "missing"],
        red_flags=evidence.red_flags,
        level_estimate=evidence.level_estimate,
        reasoning=evidence.reasoning,
        tokens_in=sum(call.tokens_in for call in calls),
        tokens_out=sum(call.tokens_out for call in calls),
        cost_usd=_total_cost(calls),
    )


def _format_pay(job: Job) -> str:
    amounts = [f"${value:,}" for value in (job.salary_min, job.salary_max) if value]
    return " to ".join(amounts) or "not listed"
