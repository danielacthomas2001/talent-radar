"""S2.5: seed import and ingest against mocked ATS boards."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from talent_radar.db.models import Company, Job, JobStatus, Run, RunKind
from talent_radar.db.repository import transition_status
from talent_radar.pipeline.ingest import import_seed_companies, run_ingest
from talent_radar.sources.http import HttpClient

pytestmark = pytest.mark.db


def write_watchlist(path: Path, companies: list[dict[str, Any]]) -> Path:
    lines = ["companies:"]
    for company in companies:
        lines.append(f"  - name: {company['name']}")
        lines.append(f"    ats_type: {company['ats_type']}")
        lines.append(f"    ats_slug: {company['ats_slug']}")
        lines.append(f"    careers_url: {company['careers_url']}")
        if "notes" in company:
            note = company["notes"]
            lines.append("    notes: null" if note is None else f"    notes: {note}")
        if "priority" in company:
            lines.append(f"    priority: {company['priority']}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def greenhouse_job(
    job_id: int,
    title: str,
    location: str = "New York, NY",
    content: str = "<p>Build APIs.</p>",
) -> dict[str, Any]:
    return {
        "id": job_id,
        "title": title,
        "absolute_url": f"https://job-boards.greenhouse.io/acme/jobs/{job_id}",
        "location": {"name": location},
        "content": content,
        "first_published": "2026-12-01T12:00:00-05:00",
        "updated_at": "2026-12-02T12:00:00-05:00",
        "pay_input_ranges": [],
    }


def lever_job(
    job_id: str,
    title: str,
    location: str = "New York, NY",
) -> dict[str, Any]:
    return {
        "id": job_id,
        "text": title,
        "hostedUrl": f"https://jobs.lever.co/acme/{job_id}",
        "categories": {"location": location, "allLocations": [location]},
        "description": "<p>Build APIs.</p>",
        "createdAt": 1_767_225_600_000,
        "workplaceType": "hybrid",
    }


def mock_http(routes: dict[str, Any]) -> HttpClient:
    def handler(request: httpx.Request) -> httpx.Response:
        key = f"{request.url.host}{request.url.path}"
        if key not in routes:
            return httpx.Response(404, json={"error": "missing"}, request=request)
        payload = routes[key]
        if isinstance(payload, int):
            return httpx.Response(payload, text="error", request=request)
        return httpx.Response(200, json=payload, request=request)

    return HttpClient(
        transport=httpx.MockTransport(handler),
        min_host_delay_seconds=0,
        backoff_seconds=0,
        max_retries=0,
        sleep=lambda _: None,
    )


def test_seed_import_creates_and_updates_without_wiping_omitted_fields(
    db_session: Session, tmp_path: Path
) -> None:
    path = write_watchlist(
        tmp_path / "companies.yaml",
        [
            {
                "name": "Acme",
                "ats_type": "greenhouse",
                "ats_slug": "acme",
                "careers_url": "https://boards.greenhouse.io/acme",
                "notes": "keep me",
                "priority": 150,
            }
        ],
    )
    assert import_seed_companies(db_session, path) == 1
    company = db_session.scalar(select(Company).where(Company.ats_slug == "acme"))
    assert company is not None
    assert company.pinned is True
    assert company.discovered_via == "seed"
    assert company.notes == "keep me"
    assert company.priority == 150

    write_watchlist(
        path,
        [
            {
                "name": "Acme Corp",
                "ats_type": "greenhouse",
                "ats_slug": "acme",
                "careers_url": "https://boards.greenhouse.io/acme",
            }
        ],
    )
    import_seed_companies(db_session, path)
    db_session.refresh(company)
    assert company.name == "Acme Corp"
    assert company.notes == "keep me"
    assert company.priority == 150

    write_watchlist(
        path,
        [
            {
                "name": "Acme Corp",
                "ats_type": "greenhouse",
                "ats_slug": "acme",
                "careers_url": "https://boards.greenhouse.io/acme",
                "notes": None,
                "priority": 180,
            }
        ],
    )
    import_seed_companies(db_session, path)
    db_session.refresh(company)
    assert company.notes is None
    assert company.priority == 180


def test_seed_import_does_not_delete_companies_removed_from_yaml(
    db_session: Session, tmp_path: Path
) -> None:
    path = write_watchlist(
        tmp_path / "companies.yaml",
        [
            {
                "name": "Acme",
                "ats_type": "greenhouse",
                "ats_slug": "acme",
                "careers_url": "https://boards.greenhouse.io/acme",
            },
            {
                "name": "Beta",
                "ats_type": "lever",
                "ats_slug": "beta",
                "careers_url": "https://jobs.lever.co/beta",
            },
        ],
    )
    import_seed_companies(db_session, path)
    write_watchlist(
        path,
        [
            {
                "name": "Acme",
                "ats_type": "greenhouse",
                "ats_slug": "acme",
                "careers_url": "https://boards.greenhouse.io/acme",
            }
        ],
    )
    import_seed_companies(db_session, path)
    slugs = set(db_session.scalars(select(Company.ats_slug)).all())
    assert slugs == {"acme", "beta"}


def test_second_ingest_creates_no_duplicates(db_session: Session, tmp_path: Path) -> None:
    path = write_watchlist(
        tmp_path / "companies.yaml",
        [
            {
                "name": "Acme",
                "ats_type": "greenhouse",
                "ats_slug": "acme",
                "careers_url": "https://boards.greenhouse.io/acme",
                "priority": 200,
            }
        ],
    )
    board = {"jobs": [greenhouse_job(1, "Backend Engineer"), greenhouse_job(2, "AI Engineer")]}
    http = mock_http({"boards-api.greenhouse.io/v1/boards/acme/jobs": board})

    first = run_ingest(db_session, companies_path=path, http=http)
    second = run_ingest(db_session, companies_path=path, http=http)

    assert first.new == 2
    assert first.first_poll_companies == 1
    assert second.new == 0
    assert second.updated == 0
    assert second.first_poll_companies == 0
    assert second.closed == 0
    assert db_session.scalar(select(func.count()).select_from(Job)) == 2
    company = db_session.scalar(select(Company).where(Company.ats_slug == "acme"))
    assert company is not None
    assert company.last_polled_at is not None


def test_changed_description_counts_as_updated(db_session: Session, tmp_path: Path) -> None:
    path = write_watchlist(
        tmp_path / "companies.yaml",
        [
            {
                "name": "Acme",
                "ats_type": "greenhouse",
                "ats_slug": "acme",
                "careers_url": "https://boards.greenhouse.io/acme",
            }
        ],
    )
    first_board = {"jobs": [greenhouse_job(1, "Backend Engineer", content="<p>Old text.</p>")]}
    second_board = {"jobs": [greenhouse_job(1, "Backend Engineer", content="<p>New text.</p>")]}
    run_ingest(
        db_session,
        companies_path=path,
        http=mock_http({"boards-api.greenhouse.io/v1/boards/acme/jobs": first_board}),
    )
    result = run_ingest(
        db_session,
        companies_path=path,
        http=mock_http({"boards-api.greenhouse.io/v1/boards/acme/jobs": second_board}),
    )

    job = db_session.scalar(select(Job).where(Job.source_job_id == "1"))
    assert result.new == 0
    assert result.updated == 1
    assert job is not None
    assert "New text." in job.description_text
    assert job.status == JobStatus.NEW


def test_failed_company_is_logged_and_others_still_ingest(
    db_session: Session, tmp_path: Path
) -> None:
    path = write_watchlist(
        tmp_path / "companies.yaml",
        [
            {
                "name": "Broken",
                "ats_type": "greenhouse",
                "ats_slug": "broken",
                "careers_url": "https://boards.greenhouse.io/broken",
                "priority": 300,
            },
            {
                "name": "Acme",
                "ats_type": "lever",
                "ats_slug": "acme",
                "careers_url": "https://jobs.lever.co/acme",
                "priority": 100,
            },
        ],
    )
    http = mock_http(
        {
            "boards-api.greenhouse.io/v1/boards/broken/jobs": 503,
            "api.lever.co/v0/postings/acme": [lever_job("lev-1", "Backend Engineer")],
        }
    )
    result = run_ingest(db_session, companies_path=path, http=http)

    assert result.companies_failed == 1
    assert result.new == 1
    assert result.errors == 1
    run = db_session.get(Run, result.run_id)
    assert run is not None
    assert run.kind == RunKind.INGEST
    assert run.errors[0]["company"] == "Broken"
    broken = db_session.scalar(select(Company).where(Company.ats_slug == "broken"))
    acme = db_session.scalar(select(Company).where(Company.ats_slug == "acme"))
    assert broken is not None and broken.last_polled_at is None
    assert acme is not None and acme.last_polled_at is not None
    assert db_session.scalar(select(func.count()).select_from(Job)) == 1


def test_cross_source_duplicate_points_to_earlier_job(db_session: Session, tmp_path: Path) -> None:
    path = write_watchlist(
        tmp_path / "companies.yaml",
        [
            {
                "name": "Acme",
                "ats_type": "greenhouse",
                "ats_slug": "acme-gh",
                "careers_url": "https://boards.greenhouse.io/acme",
                "priority": 200,
            },
            {
                "name": "Acme",
                "ats_type": "lever",
                "ats_slug": "acme-lever",
                "careers_url": "https://jobs.lever.co/acme",
                "priority": 100,
            },
        ],
    )
    http = mock_http(
        {
            "boards-api.greenhouse.io/v1/boards/acme-gh/jobs": {
                "jobs": [greenhouse_job(1, "Backend Engineer", location="New York, NY")]
            },
            "api.lever.co/v0/postings/acme-lever": [
                lever_job("lev-1", "Backend Engineer", location="New York, NY")
            ],
        }
    )
    result = run_ingest(db_session, companies_path=path, http=http)

    jobs = list(db_session.scalars(select(Job).order_by(Job.id)).all())
    assert result.new == 1
    assert result.duplicate == 1
    assert len(jobs) == 2
    canonical, duplicate = jobs
    assert canonical.source == "greenhouse"
    assert canonical.status == JobStatus.NEW
    assert duplicate.source == "lever"
    assert duplicate.status == JobStatus.DUPLICATE
    assert duplicate.canonical_job_id == canonical.id


GREENHOUSE_ACME = "boards-api.greenhouse.io/v1/boards/acme/jobs"
LEVER_ACME = "api.lever.co/v0/postings/acme"
ASHBY_ACME = "api.ashbyhq.com/posting-api/job-board/acme"


def _acme_on_every_ats(tmp_path: Path) -> Path:
    """Acme on all three boards, polled in the order Greenhouse, Lever, Ashby."""
    return write_watchlist(
        tmp_path / "companies.yaml",
        [
            {
                "name": "Acme",
                "ats_type": ats_type,
                "ats_slug": "acme",
                "careers_url": "https://acme.test/careers",
                "priority": priority,
            }
            for ats_type, priority in [("greenhouse", 300), ("lever", 200), ("ashby", 100)]
        ],
    )


def test_new_posting_is_not_a_duplicate_of_an_inactive_job(
    db_session: Session, tmp_path: Path
) -> None:
    path = _acme_on_every_ats(tmp_path)
    empty = {GREENHOUSE_ACME: {"jobs": []}, LEVER_ACME: [], ASHBY_ACME: {"jobs": []}}
    first = {**empty, GREENHOUSE_ACME: {"jobs": [greenhouse_job(1, "Backend Engineer")]}}
    second = {**empty, LEVER_ACME: [lever_job("lev-1", "Backend Engineer")]}
    run_ingest(db_session, companies_path=path, http=mock_http(first))
    result = run_ingest(db_session, companies_path=path, http=mock_http(second))

    reposted = db_session.scalar(select(Job).where(Job.source_job_id == "lev-1"))
    assert result.closed == 1
    assert result.new == 1
    assert result.duplicate == 0
    assert reposted is not None
    assert reposted.status == JobStatus.NEW
    assert reposted.canonical_job_id is None


def _same_role_on(*sources: str) -> HttpClient:
    """The same Acme role on the given boards; the other boards are empty."""
    ashby = {
        "id": "ash-1",
        "title": "Backend Engineer",
        "jobUrl": "https://jobs.ashbyhq.com/acme/ash-1",
        "location": "New York, NY",
    }
    greenhouse = [greenhouse_job(1, "Backend Engineer")] if "greenhouse" in sources else []
    lever = [lever_job("lev-1", "Backend Engineer")] if "lever" in sources else []
    return mock_http(
        {
            GREENHOUSE_ACME: {"jobs": greenhouse},
            LEVER_ACME: lever,
            ASHBY_ACME: {"jobs": [ashby] if "ashby" in sources else []},
        }
    )


def _job(session: Session, source_job_id: str) -> Job:
    job = session.scalar(select(Job).where(Job.source_job_id == source_job_id))
    assert job is not None
    return job


@pytest.mark.parametrize("status", [JobStatus.NEW, JobStatus.SCORED, JobStatus.FILTERED_OUT])
def test_duplicate_reopens_when_the_original_closes(
    db_session: Session, tmp_path: Path, status: JobStatus
) -> None:
    path = _acme_on_every_ats(tmp_path)
    run_ingest(db_session, companies_path=path, http=_same_role_on("greenhouse", "lever"))
    original, duplicate = _job(db_session, "1"), _job(db_session, "lev-1")
    assert duplicate.status == JobStatus.DUPLICATE
    if status != JobStatus.NEW:
        transition_status(original, status)

    result = run_ingest(db_session, companies_path=path, http=_same_role_on("lever"))
    assert result.reopened == 1
    assert duplicate.status == JobStatus.NEW
    assert duplicate.canonical_job_id is None
    assert original.status == status

    again = run_ingest(db_session, companies_path=path, http=_same_role_on("lever"))
    assert again.reopened == 0


def test_only_the_earliest_of_several_duplicates_reopens(
    db_session: Session, tmp_path: Path
) -> None:
    path = _acme_on_every_ats(tmp_path)
    everywhere = _same_role_on("greenhouse", "lever", "ashby")
    run_ingest(db_session, companies_path=path, http=everywhere)
    result = run_ingest(db_session, companies_path=path, http=_same_role_on("lever", "ashby"))

    lever, ashby = _job(db_session, "lev-1"), _job(db_session, "ash-1")
    assert result.reopened == 1
    assert lever.status == JobStatus.NEW
    assert ashby.status == JobStatus.DUPLICATE
    assert ashby.canonical_job_id == lever.id


def _apply_to(job: Job) -> None:
    for status in (
        JobStatus.SCORED,
        JobStatus.SHORTLISTED,
        JobStatus.DRAFT_READY,
        JobStatus.APPROVED,
        JobStatus.APPLIED,
    ):
        transition_status(job, status)


def test_duplicate_of_a_job_i_applied_to_stays_hidden(db_session: Session, tmp_path: Path) -> None:
    path = _acme_on_every_ats(tmp_path)
    run_ingest(db_session, companies_path=path, http=_same_role_on("greenhouse", "lever"))
    original = _job(db_session, "1")
    _apply_to(original)

    # Greenhouse closes, Lever stays up, and Ashby posts the role for the first time.
    result = run_ingest(db_session, companies_path=path, http=_same_role_on("lever", "ashby"))
    assert original.is_active is False
    assert result.reopened == 0
    assert result.new == 0
    for source_job_id in ("lev-1", "ash-1"):
        job = _job(db_session, source_job_id)
        assert job.status == JobStatus.DUPLICATE
        assert job.canonical_job_id == original.id


def test_role_is_visible_once_when_a_repost_replaces_the_original(
    db_session: Session, tmp_path: Path
) -> None:
    """Lever duplicates Greenhouse, Greenhouse closes, then Ashby posts the same role."""
    path = _acme_on_every_ats(tmp_path)
    run_ingest(db_session, companies_path=path, http=_same_role_on("greenhouse", "lever"))
    run_ingest(db_session, companies_path=path, http=_same_role_on("lever", "ashby"))

    visible = db_session.scalars(
        select(Job).where(Job.is_active.is_(True), Job.status == JobStatus.NEW)
    ).all()
    assert [job.source_job_id for job in visible] == ["ash-1"]
    lever = _job(db_session, "lev-1")
    assert lever.status == JobStatus.DUPLICATE
    assert lever.canonical_job_id == visible[0].id


def test_job_rejected_by_the_database_does_not_abort_the_run(
    db_session: Session, tmp_path: Path
) -> None:
    """Postgres can't store NUL characters, so the second job fails on insert."""
    path = _acme_on_every_ats(tmp_path)
    board = {
        "jobs": [
            greenhouse_job(1, "Backend Engineer"),
            greenhouse_job(2, "Bad\x00Engineer"),
            greenhouse_job(3, "AI Engineer"),
        ]
    }
    routes = {
        GREENHOUSE_ACME: board,
        LEVER_ACME: [lever_job("lev-1", "Platform Engineer")],
        ASHBY_ACME: {"jobs": []},
    }
    result = run_ingest(db_session, companies_path=path, http=mock_http(routes))

    stored = set(db_session.scalars(select(Job.source_job_id)).all())
    assert stored == {"1", "3", "lev-1"}
    assert result.new == 3
    assert result.errors == 1
    assert result.companies_failed == 0
    run = db_session.get(Run, result.run_id)
    assert run is not None
    assert run.finished_at is not None
    assert run.errors[0]["source_job_id"] == "2"
    polled = db_session.scalars(select(Company.last_polled_at)).all()
    assert all(at is not None for at in polled)


def test_malformed_job_is_skipped_without_failing_company(
    db_session: Session, tmp_path: Path
) -> None:
    path = write_watchlist(
        tmp_path / "companies.yaml",
        [
            {
                "name": "Acme",
                "ats_type": "greenhouse",
                "ats_slug": "acme",
                "careers_url": "https://boards.greenhouse.io/acme",
            }
        ],
    )
    bad = greenhouse_job(2, "Broken")
    del bad["title"]
    board = {"jobs": [greenhouse_job(1, "Backend Engineer"), bad]}
    result = run_ingest(
        db_session,
        companies_path=path,
        http=mock_http({"boards-api.greenhouse.io/v1/boards/acme/jobs": board}),
    )

    assert result.new == 1
    assert result.errors == 1
    assert result.companies_failed == 0
    assert db_session.scalar(select(func.count()).select_from(Job)) == 1


def _acme_watchlist(tmp_path: Path) -> Path:
    return write_watchlist(
        tmp_path / "companies.yaml",
        [
            {
                "name": "Acme",
                "ats_type": "greenhouse",
                "ats_slug": "acme",
                "careers_url": "https://boards.greenhouse.io/acme",
            }
        ],
    )


def test_job_missing_from_successful_fetch_becomes_inactive(
    db_session: Session, tmp_path: Path
) -> None:
    path = _acme_watchlist(tmp_path)
    first = {"jobs": [greenhouse_job(1, "Backend Engineer"), greenhouse_job(2, "AI Engineer")]}
    second = {"jobs": [greenhouse_job(1, "Backend Engineer")]}
    run_ingest(
        db_session,
        companies_path=path,
        http=mock_http({"boards-api.greenhouse.io/v1/boards/acme/jobs": first}),
    )
    result = run_ingest(
        db_session,
        companies_path=path,
        http=mock_http({"boards-api.greenhouse.io/v1/boards/acme/jobs": second}),
    )

    kept = db_session.scalar(select(Job).where(Job.source_job_id == "1"))
    closed = db_session.scalar(select(Job).where(Job.source_job_id == "2"))
    assert result.closed == 1
    assert kept is not None and kept.is_active is True
    assert closed is not None and closed.is_active is False
    assert closed.status == JobStatus.NEW


def test_failed_fetch_leaves_jobs_active(db_session: Session, tmp_path: Path) -> None:
    path = _acme_watchlist(tmp_path)
    board = {"jobs": [greenhouse_job(1, "Backend Engineer")]}
    run_ingest(
        db_session,
        companies_path=path,
        http=mock_http({"boards-api.greenhouse.io/v1/boards/acme/jobs": board}),
    )
    result = run_ingest(
        db_session,
        companies_path=path,
        http=mock_http({"boards-api.greenhouse.io/v1/boards/acme/jobs": 503}),
    )

    job = db_session.scalar(select(Job).where(Job.source_job_id == "1"))
    company = db_session.scalar(select(Company).where(Company.ats_slug == "acme"))
    assert result.companies_failed == 1
    assert result.closed == 0
    assert job is not None and job.is_active is True
    assert company is not None and company.last_polled_at is not None


def test_reappearing_job_becomes_active_again(db_session: Session, tmp_path: Path) -> None:
    path = _acme_watchlist(tmp_path)
    present = {"jobs": [greenhouse_job(1, "Backend Engineer")]}
    missing = {"jobs": []}
    run_ingest(
        db_session,
        companies_path=path,
        http=mock_http({"boards-api.greenhouse.io/v1/boards/acme/jobs": present}),
    )
    run_ingest(
        db_session,
        companies_path=path,
        http=mock_http({"boards-api.greenhouse.io/v1/boards/acme/jobs": missing}),
    )
    job = db_session.scalar(select(Job).where(Job.source_job_id == "1"))
    assert job is not None and job.is_active is False
    transition_status(job, JobStatus.SCORED)
    db_session.flush()

    result = run_ingest(
        db_session,
        companies_path=path,
        http=mock_http({"boards-api.greenhouse.io/v1/boards/acme/jobs": present}),
    )
    db_session.refresh(job)
    assert result.reactivated == 1
    assert result.new == 0
    assert job.is_active is True
    assert job.status == JobStatus.SCORED


def test_first_poll_keeps_old_role_as_new(db_session: Session, tmp_path: Path) -> None:
    path = _acme_watchlist(tmp_path)
    old = greenhouse_job(1, "Backend Engineer")
    old["first_published"] = "2026-11-19T12:00:00-05:00"
    result = run_ingest(
        db_session,
        companies_path=path,
        http=mock_http({"boards-api.greenhouse.io/v1/boards/acme/jobs": {"jobs": [old]}}),
    )

    job = db_session.scalar(select(Job).where(Job.source_job_id == "1"))
    assert result.first_poll_companies == 1
    assert result.new == 1
    assert job is not None
    assert job.status == JobStatus.NEW
    assert job.status_reason is None
    assert job.posted_at is not None


def test_malformed_job_still_on_board_is_not_closed(db_session: Session, tmp_path: Path) -> None:
    path = _acme_watchlist(tmp_path)
    good = greenhouse_job(1, "Backend Engineer")
    run_ingest(
        db_session,
        companies_path=path,
        http=mock_http({"boards-api.greenhouse.io/v1/boards/acme/jobs": {"jobs": [good]}}),
    )
    broken = greenhouse_job(1, "Backend Engineer")
    del broken["title"]
    result = run_ingest(
        db_session,
        companies_path=path,
        http=mock_http({"boards-api.greenhouse.io/v1/boards/acme/jobs": {"jobs": [broken]}}),
    )

    job = db_session.scalar(select(Job).where(Job.source_job_id == "1"))
    assert result.errors == 1
    assert result.closed == 0
    assert job is not None and job.is_active is True
