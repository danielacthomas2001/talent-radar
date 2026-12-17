"""S1.1: companies and jobs tables."""

from datetime import UTC, datetime

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, inspect, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from talent_radar.db.models import Company, Job, JobStatus, PollTier, RemoteType

pytestmark = pytest.mark.db


def make_company(**overrides: object) -> Company:
    values: dict[str, object] = {
        "name": "Acme Labs",
        "ats_type": "greenhouse",
        "ats_slug": "acme-labs",
        "careers_url": "https://boards.greenhouse.io/acmelabs",
        "notes": None,
    }
    values.update(overrides)
    return Company(**values)  # type: ignore[arg-type]


def make_job(**overrides: object) -> Job:
    values: dict[str, object] = {
        "company_name": "Acme Labs",
        "source": "greenhouse",
        "source_job_id": "gh-100",
        "url": "https://boards.greenhouse.io/acmelabs/jobs/100",
        "title": "Backend Engineer",
        "location": "New York, NY",
        "remote_type": RemoteType.HYBRID,
        "description_text": "Build APIs.",
        "dedupe_key": "acme labs|backend engineer|new york, ny",
        "description_hash": "a" * 64,
        "status": JobStatus.NEW,
    }
    values.update(overrides)
    return Job(**values)  # type: ignore[arg-type]


def test_insert_company_and_job_roundtrip(db_session: Session) -> None:
    company = make_company()
    db_session.add(company)
    db_session.flush()

    job = make_job(company_id=company.id)
    db_session.add(job)
    db_session.flush()

    loaded_company = db_session.get(Company, company.id)
    loaded_job = db_session.scalar(select(Job).where(Job.id == job.id))
    assert loaded_company is not None
    assert loaded_company.name == "Acme Labs"
    assert loaded_company.ats_type == "greenhouse"
    assert loaded_company.pinned is True
    assert loaded_company.discovered_via == "seed"
    assert loaded_company.priority == 100
    assert loaded_company.poll_tier == PollTier.HOT
    assert loaded_company.last_matched_at is None
    assert loaded_company.last_polled_at is None
    assert loaded_company.created_at is not None
    assert loaded_company.updated_at is not None

    assert loaded_job is not None
    assert loaded_job.company_id == company.id
    assert loaded_job.company_name == "Acme Labs"
    assert loaded_job.source == "greenhouse"
    assert loaded_job.source_job_id == "gh-100"
    assert loaded_job.remote_type == RemoteType.HYBRID
    assert loaded_job.status == JobStatus.NEW
    assert loaded_job.is_active is True
    assert loaded_job.first_seen_at is not None
    assert loaded_job.last_seen_at is not None


def test_company_watchlist_metadata_overrides(db_session: Session) -> None:
    matched = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
    company = make_company(
        ats_slug="acme-cold",
        pinned=False,
        discovered_via="yc",
        priority=40,
        poll_tier=PollTier.COLD,
        last_matched_at=matched,
        last_polled_at=matched,
    )
    db_session.add(company)
    db_session.flush()

    loaded = db_session.get(Company, company.id)
    assert loaded is not None
    assert loaded.pinned is False
    assert loaded.discovered_via == "yc"
    assert loaded.priority == 40
    assert loaded.poll_tier == PollTier.COLD
    assert loaded.last_matched_at == matched
    assert loaded.last_polled_at == matched


def test_job_without_watchlist_company(db_session: Session) -> None:
    job = make_job(
        company_id=None,
        company_name="Indie Co",
        source="hn",
        source_job_id="12345:0",
        dedupe_key="indie co|backend engineer|new york, ny",
    )
    db_session.add(job)
    db_session.flush()

    loaded = db_session.get(Job, job.id)
    assert loaded is not None
    assert loaded.company_id is None
    assert loaded.company_name == "Indie Co"


def test_duplicate_source_and_source_job_id_rejected(db_session: Session) -> None:
    db_session.add(make_job(source="greenhouse", source_job_id="dup-1"))
    db_session.flush()

    db_session.add(
        make_job(
            source="greenhouse",
            source_job_id="dup-1",
            url="https://example.com/other",
            title="Other Title",
        )
    )
    with pytest.raises(IntegrityError):
        db_session.flush()
    db_session.rollback()


def test_duplicate_ats_type_and_slug_rejected(db_session: Session) -> None:
    db_session.add(make_company(name="Acme One", ats_type="lever", ats_slug="acme"))
    db_session.flush()

    db_session.add(make_company(name="Acme Two", ats_type="lever", ats_slug="acme"))
    with pytest.raises(IntegrityError):
        db_session.flush()
    db_session.rollback()


def test_job_status_values_match_plan() -> None:
    assert {status.value for status in JobStatus} == {
        "new",
        "filtered_out",
        "duplicate",
        "scored",
        "errored",
        "shortlisted",
        "draft_ready",
        "approved",
        "applied",
        "replied",
        "follow_up_due",
        "closed",
    }


def test_companies_jobs_migration_roundtrip(alembic_config: Config, db_engine: Engine) -> None:
    """Migration 0002 applies and rolls back cleanly, leaving the DB at head."""

    def table_names() -> set[str]:
        return set(inspect(db_engine).get_table_names())

    assert {"companies", "jobs"}.issubset(table_names())

    try:
        command.downgrade(alembic_config, "0001")
        assert "companies" not in table_names()
        assert "jobs" not in table_names()

        command.upgrade(alembic_config, "0002")
        assert {"companies", "jobs"}.issubset(table_names())

        with db_engine.connect() as connection:
            remote_check = connection.scalar(
                text(
                    "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
                    "WHERE conname = 'ck_jobs_remote_type'"
                )
            )
            status_check = connection.scalar(
                text(
                    "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
                    "WHERE conname = 'ck_jobs_status'"
                )
            )
            poll_tier_check = connection.scalar(
                text(
                    "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
                    "WHERE conname = 'ck_companies_poll_tier'"
                )
            )
            slug_unique = connection.scalar(
                text("SELECT 1 FROM pg_constraint WHERE conname = 'uq_companies_ats_type_ats_slug'")
            )
            columns = {
                row[0]
                for row in connection.execute(
                    text(
                        "SELECT column_name FROM information_schema.columns "
                        "WHERE table_name = 'companies'"
                    )
                )
            }
        assert remote_check is not None and "remote" in remote_check
        assert status_check is not None and "follow_up_due" in status_check
        assert poll_tier_check is not None and "hot" in poll_tier_check
        assert slug_unique == 1
        assert {
            "pinned",
            "discovered_via",
            "priority",
            "last_matched_at",
            "last_polled_at",
            "poll_tier",
            "updated_at",
        }.issubset(columns)
    finally:
        command.upgrade(alembic_config, "head")


def test_posted_at_timezone_roundtrip(db_session: Session) -> None:
    posted = datetime(2026, 12, 1, 15, 30, tzinfo=UTC)
    job = make_job(source_job_id="tz-1", posted_at=posted)
    db_session.add(job)
    db_session.flush()

    loaded = db_session.get(Job, job.id)
    assert loaded is not None
    assert loaded.posted_at == posted
    assert loaded.posted_at.tzinfo is not None
