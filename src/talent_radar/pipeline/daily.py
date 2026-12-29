"""The daily run (S6.4): ingest, then filter and score, then send the digest.

Each stage has its own session, so a failure undoes only that stage's unsaved work and the next
stage still runs. The digest says what went wrong before it.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy.orm import Session

from talent_radar.config import ConfigError, Settings
from talent_radar.db.models import Run, RunKind
from talent_radar.notify.deliver import Delivery, notifiers_for, send_digest
from talent_radar.pipeline.assess import ScoreRunResult, run_scoring
from talent_radar.pipeline.filters import run_filters
from talent_radar.pipeline.ingest import IngestResult, run_ingest
from talent_radar.profile import load_profile
from talent_radar.sources.http import HttpClient

logger = logging.getLogger(__name__)

SessionScope = Callable[[], AbstractContextManager[Session]]

STAGES = ("ingest", "score", "digest")
_MAX_PROBLEM_LENGTH = 300


@dataclass
class DailyResult:
    ingest: IngestResult | None = None
    score: ScoreRunResult | None = None
    delivery: Delivery | None = None
    failures: dict[str, str] = field(default_factory=dict)  # stage -> what went wrong
    problems: list[str] = field(default_factory=list)  # shown at the top of the digest
    interrupted: bool = False

    def fail(self, stage: str, message: str) -> None:
        message = " ".join(message.split())
        if len(message) > _MAX_PROBLEM_LENGTH:
            message = message[: _MAX_PROBLEM_LENGTH - 3] + "..."
        self.failures[stage] = message
        self.problems.append(f"The {stage} stage failed: {message}")
        logger.error("stage failed", extra={"stage": stage, "error": message})


def run_daily(
    session_scope: SessionScope,
    settings: Settings,
    http: HttpClient,
    *,
    max_cost_usd: float | None = None,
    on_progress: Callable[[int, int, Decimal], None] | None = None,
) -> DailyResult:
    """Run every stage in order. Failures are reported in the result, not raised."""
    started_at = datetime.now(UTC)
    result = DailyResult()

    try:
        with session_scope() as session:
            result.ingest = run_ingest(session, companies_path=settings.companies_path, http=http)
    except Exception as error:
        result.ingest = None  # rolled back
        _stage_crashed(result, "ingest", error)
    else:
        _check_ingest(result, result.ingest)

    try:
        with session_scope() as session:
            bank = load_profile(settings.resolved_profile_path)
            filtered = run_filters(session, bank)
            session.commit()  # keep the filter results even if scoring fails
            result.score = run_scoring(
                session,
                settings,
                bank,
                max_cost_usd=max_cost_usd,
                run_id=filtered.run_id,
                on_progress=on_progress,
            )
    except Exception as error:
        _stage_crashed(result, "score", error)
    else:
        _check_score(result, result.score)

    if not result.interrupted:
        try:
            notifiers = notifiers_for(settings)
            with session_scope() as session:
                result.delivery = send_digest(
                    session, notifiers, top_n=settings.digest_top_n, problems=result.problems
                )
        except Exception as error:
            _stage_crashed(result, "digest", error)
        else:
            failed = result.delivery.failed
            if failed:
                result.fail("digest", "; ".join(f"{name}: {why}" for name, why in failed.items()))

    _save_summary(session_scope, result, started_at)
    return result


def _check_ingest(result: DailyResult, ingest: IngestResult) -> None:
    """`run_ingest()` doesn't raise when boards can't be reached, even if none can."""
    failed, polled = ingest.companies_failed, ingest.companies_polled
    if failed and failed == polled:
        result.fail("ingest", f"none of the {polled} companies could be checked")
    elif failed:
        result.problems.append(f"{failed} of {polled} companies couldn't be checked.")


def _check_score(result: DailyResult, score: ScoreRunResult) -> None:
    """`run_scoring()` doesn't raise when the provider keeps failing; it stops early."""
    if score.stopped == "interrupted":
        result.interrupted = True
        result.fail("score", "interrupted")
    elif score.stopped and not score.budget_reached:  # the digest has its own budget note
        result.fail("score", f"{score.remaining:,} jobs still to score. {score.stopped}")


def _stage_crashed(result: DailyResult, stage: str, error: Exception) -> None:
    logger.error("stage crashed", extra={"stage": stage}, exc_info=error)
    # Config problems have messages written for me. Others could hold a URL or a secret.
    expected = isinstance(error, ConfigError)
    result.fail(stage, str(error) if expected else f"unexpected {type(error).__name__}")


def _save_summary(session_scope: SessionScope, result: DailyResult, started_at: datetime) -> None:
    """Add one `run` row. The stages have their own rows, which hold the detailed counts."""
    outcomes = {stage: "failed" if stage in result.failures else "ok" for stage in STAGES}
    if result.interrupted:
        outcomes["digest"] = "skipped"
    run = Run(
        kind=RunKind.RUN,
        started_at=started_at,
        finished_at=datetime.now(UTC),
        counts={
            "stages": outcomes,
            "new_jobs": result.ingest.new if result.ingest else 0,
            "scored": len(result.score.scored) if result.score else 0,
            "digest_jobs": (
                len(result.delivery.digest.jobs) if result.delivery and result.delivery.sent else 0
            ),
        },
        errors=[{"stage": stage, "error": error} for stage, error in result.failures.items()],
        total_cost_usd=result.score.cost_usd if result.score else None,
    )
    try:
        with session_scope() as session:
            session.add(run)
    except Exception:
        # The digest may already be out, so a missing summary mustn't look like a failed run.
        logger.exception("could not save the run summary")
