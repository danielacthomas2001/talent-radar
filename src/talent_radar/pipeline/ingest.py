"""Seed watchlist import and ATS board ingest."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml
from sqlalchemy import select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from talent_radar.config import Company as SeedCompany
from talent_radar.config import ConfigError, load_companies
from talent_radar.db.models import Company, Job, JobStatus, PollTier, Run, RunKind
from talent_radar.db.repository import ACTED_ON_STATUSES, transition_status, upsert_job
from talent_radar.pipeline.dedupe import hash_description, make_dedupe_key
from talent_radar.sources.ashby import AshbyAdapter
from talent_radar.sources.base import JobPosting, SourceAdapter
from talent_radar.sources.greenhouse import GreenhouseAdapter
from talent_radar.sources.http import HttpClient
from talent_radar.sources.lever import LeverAdapter

logger = logging.getLogger(__name__)

AdapterFactory = Callable[[Company, HttpClient], SourceAdapter]

_DEFAULT_PRIORITY = 100


@dataclass
class IngestResult:
    """Counts and per-company errors from one ingest run."""

    fetched: int = 0
    new: int = 0
    updated: int = 0
    duplicate: int = 0
    errors: int = 0
    companies_polled: int = 0
    companies_failed: int = 0
    first_poll_companies: int = 0
    closed: int = 0
    reactivated: int = 0
    reopened: int = 0
    error_details: list[dict[str, Any]] = field(default_factory=list)
    run_id: int | None = None

    def counts(self) -> dict[str, int]:
        return {
            "fetched": self.fetched,
            "new": self.new,
            "updated": self.updated,
            "duplicate": self.duplicate,
            "errors": self.errors,
            "companies_polled": self.companies_polled,
            "companies_failed": self.companies_failed,
            "first_poll_companies": self.first_poll_companies,
            "closed": self.closed,
            "reactivated": self.reactivated,
            "reopened": self.reopened,
        }


def default_adapter_factory(company: Company, http: HttpClient) -> SourceAdapter:
    if company.ats_type == "greenhouse":
        return GreenhouseAdapter(company.ats_slug, company.name, http)
    if company.ats_type == "lever":
        return LeverAdapter(company.ats_slug, company.name, http)
    if company.ats_type == "ashby":
        return AshbyAdapter(company.ats_slug, company.name, http)
    raise ConfigError(f"Unsupported ats_type {company.ats_type!r} for company {company.name!r}")


def import_seed_companies(session: Session, path: Path) -> int:
    """Upsert `config/companies.yaml` into `companies`. Never deletes rows.

    Seed rows are pinned with `discovered_via=seed`. Omitted YAML `notes` or
    `priority` leave the existing DB values alone. An explicit `notes: null`
    clears notes. `poll_tier` is set to `hot` only on insert.
    """
    seeds = load_companies(path)
    raw_entries = _raw_company_entries(path)
    imported = 0
    for seed, raw in zip(seeds, raw_entries, strict=True):
        _upsert_seed_company(session, seed, raw if isinstance(raw, dict) else {})
        imported += 1
    session.flush()
    return imported


def run_ingest(
    session: Session,
    *,
    companies_path: Path,
    http: HttpClient,
    adapter_factory: AdapterFactory = default_adapter_factory,
) -> IngestResult:
    """Import the seed list, poll every watchlist company, and upsert jobs."""
    run = Run(kind=RunKind.INGEST, counts={}, errors=[])
    session.add(run)
    session.flush()

    result = IngestResult(run_id=run.id)
    import_seed_companies(session, companies_path)

    companies = list(
        session.scalars(select(Company).order_by(Company.priority.desc(), Company.id.asc())).all()
    )
    for company in companies:
        result.companies_polled += 1
        try:
            _ingest_company(session, company, http, adapter_factory, result)
        except Exception as error:
            result.companies_failed += 1
            result.errors += 1
            detail = {
                "company": company.name,
                "ats_type": company.ats_type,
                "ats_slug": company.ats_slug,
                "error": str(error),
            }
            result.error_details.append(detail)
            logger.warning("Ingest failed for %s: %s", company.name, error)

    _reopen_orphaned_duplicates(session, result)

    run.finished_at = datetime.now(UTC)
    run.counts = result.counts()
    run.errors = result.error_details
    session.flush()
    return result


def _raw_company_entries(path: Path) -> list[Any]:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ConfigError(f"Company watchlist not found: {path}") from None
    except yaml.YAMLError as error:
        raise ConfigError(f"{path.name}: invalid YAML: {error}") from None
    entries = data.get("companies") if isinstance(data, dict) else None
    if not isinstance(entries, list):
        raise ConfigError(f"{path.name}: expected a top-level 'companies:' list")
    return entries


def _upsert_seed_company(session: Session, seed: SeedCompany, raw: dict[str, Any]) -> Company:
    existing = session.scalar(
        select(Company).where(Company.ats_type == seed.ats_type, Company.ats_slug == seed.ats_slug)
    )
    if existing is None:
        company = Company(
            name=seed.name,
            ats_type=seed.ats_type,
            ats_slug=seed.ats_slug,
            careers_url=seed.careers_url,
            notes=seed.notes,
            pinned=True,
            discovered_via="seed",
            priority=seed.priority if seed.priority is not None else _DEFAULT_PRIORITY,
            poll_tier=PollTier.HOT,
        )
        session.add(company)
        return company

    existing.name = seed.name
    existing.careers_url = seed.careers_url
    existing.pinned = True
    existing.discovered_via = "seed"
    if "notes" in raw:
        existing.notes = seed.notes
    if "priority" in raw and seed.priority is not None:
        existing.priority = seed.priority
    return existing


def _ingest_company(
    session: Session,
    company: Company,
    http: HttpClient,
    adapter_factory: AdapterFactory,
    result: IngestResult,
) -> None:
    first_poll = company.last_polled_at is None
    adapter = adapter_factory(company, http)
    raw_jobs = adapter.fetch()
    result.fetched += len(raw_jobs)
    seen_ids = {raw.source_job_id for raw in raw_jobs}

    for raw in raw_jobs:
        try:
            posting = adapter.normalize(raw)
            # A savepoint per job: if the database rejects one, only that job is rolled back.
            with session.begin_nested():
                _store_posting(session, company, posting, result)
        except Exception as error:
            message = _error_message(error)
            result.errors += 1
            result.error_details.append(
                {
                    "company": company.name,
                    "ats_type": company.ats_type,
                    "ats_slug": company.ats_slug,
                    "source_job_id": raw.source_job_id,
                    "error": message,
                }
            )
            logger.warning(
                "Skipping job %s from %s: %s",
                raw.source_job_id,
                company.name,
                message,
            )

    _close_missing_jobs(session, company, seen_ids, result)
    if first_poll:
        result.first_poll_companies += 1
    company.last_polled_at = datetime.now(UTC)
    session.flush()


def _error_message(error: Exception) -> str:
    """The error text, without the SQL and full job row SQLAlchemy adds to database errors."""
    if isinstance(error, DBAPIError) and error.orig is not None:
        return str(error.orig)
    return str(error)


def _close_missing_jobs(
    session: Session,
    company: Company,
    seen_ids: set[str],
    result: IngestResult,
) -> None:
    """Mark this company's active jobs inactive when a successful fetch omitted them."""
    active_jobs = session.scalars(
        select(Job).where(Job.company_id == company.id, Job.is_active.is_(True))
    ).all()
    for job in active_jobs:
        if job.source_job_id not in seen_ids:
            job.is_active = False
            result.closed += 1


def _store_posting(
    session: Session,
    company: Company,
    posting: JobPosting,
    result: IngestResult,
) -> None:
    dedupe_key = make_dedupe_key(posting.company_name, posting.title, posting.location)
    description_hash = hash_description(posting.description_text)
    existing = session.scalar(
        select(Job).where(Job.source == posting.source, Job.source_job_id == posting.source_job_id)
    )
    previous_hash = existing.description_hash if existing is not None else None
    was_inactive = existing is not None and not existing.is_active

    job = Job(
        company_id=company.id,
        company_name=posting.company_name,
        source=posting.source,
        source_job_id=posting.source_job_id,
        url=posting.url,
        title=posting.title,
        location=posting.location,
        remote_type=posting.remote_type,
        salary_min=posting.salary_min,
        salary_max=posting.salary_max,
        description_text=posting.description_text,
        posted_at=posting.posted_at,
        is_active=True,
        dedupe_key=dedupe_key,
        description_hash=description_hash,
        status=JobStatus.NEW,
    )
    saved = upsert_job(session, job)

    if existing is None:
        canonical = _find_cross_source_canonical(session, saved)
        if canonical is not None:
            transition_status(saved, JobStatus.DUPLICATE, reason="exact cross-source duplicate")
            saved.canonical_job_id = canonical.id
            session.flush()
            result.duplicate += 1
        else:
            result.new += 1
        return

    if was_inactive:
        result.reactivated += 1
    if previous_hash != description_hash:
        result.updated += 1


def _find_cross_source_canonical(session: Session, job: Job) -> Job | None:
    """The earliest matching job from another source that can still stand in for `job`."""
    matches = session.scalars(
        select(Job)
        .where(
            Job.dedupe_key == job.dedupe_key,
            Job.source != job.source,
            Job.id != job.id,
        )
        .order_by(Job.first_seen_at.asc(), Job.id.asc())
    ).all()
    for match in matches:
        canonical = _resolve_canonical(session, match)
        if _can_be_canonical(canonical):
            return canonical
    return None


def _can_be_canonical(job: Job) -> bool:
    """False if hiding other postings behind `job` would hide the role from me.

    That is the case when `job` is off its board and I never acted on it.
    """
    return job.is_active or job.status in ACTED_ON_STATUSES


def _reopen_orphaned_duplicates(session: Session, result: IngestResult) -> None:
    """Fix live duplicates whose canonical job can't stand in for them any more.

    Each one points to another usable match if there is one, and otherwise goes back to `new`.
    So when several share a canonical job, the earliest reopens and the others point to it.
    """
    duplicates = session.scalars(
        select(Job)
        .where(
            Job.status == JobStatus.DUPLICATE,
            Job.is_active.is_(True),
            Job.canonical_job_id.is_not(None),
        )
        .order_by(Job.first_seen_at.asc(), Job.id.asc())
    ).all()
    for job in duplicates:
        if _can_be_canonical(_resolve_canonical(session, job)):
            continue
        replacement = _find_cross_source_canonical(session, job)
        if replacement is not None:
            job.canonical_job_id = replacement.id
            continue
        transition_status(job, JobStatus.NEW, reason="reopened: the original posting closed")
        job.canonical_job_id = None
        session.flush()  # so the next duplicate can find this one
        result.reopened += 1
    session.flush()


def _resolve_canonical(session: Session, job: Job) -> Job:
    current = job
    seen: set[int] = set()
    while current.canonical_job_id is not None and current.id not in seen:
        seen.add(current.id)
        parent = session.get(Job, current.canonical_job_id)
        if parent is None:
            break
        current = parent
    return current
