"""S14.0: the local jobs page."""

from __future__ import annotations

import socket
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from talent_radar.db.models import Application, Assessment, FitDecision, Job, JobStatus
from talent_radar.pipeline.tracking import TrackingError, close_job, record_application
from talent_radar.web.app import create_app
from talent_radar.web.server import HOST, PortInUse, listen
from test_tracking import add_job

PORT = 8765
ORIGIN = f"http://127.0.0.1:{PORT}"

pytestmark = pytest.mark.db


@pytest.fixture
def client(db_session: Session) -> TestClient:
    """The page, sharing the test's session. Commits and rolls back like `session_scope()`."""

    @contextmanager
    def scope() -> Iterator[Session]:
        try:
            yield db_session
            db_session.commit()
        except Exception:
            db_session.rollback()
            raise

    return TestClient(create_app(PORT, scope), base_url=ORIGIN, headers={"Origin": ORIGIN})


def shown(client: TestClient, query: str = "", *jobs: Job) -> list[str]:
    """Which of `jobs` are on the page, in page order."""
    page = client.get(f"/{query}")
    assert page.status_code == 200
    found = {job.source_job_id: page.text.find(f'id="job-{job.id}"') for job in jobs}
    return sorted((name for name, at in found.items() if at >= 0), key=lambda name: found[name])


# --- Listing ---


def test_matches_shows_live_scored_jobs_in_the_digest_order(
    client: TestClient, db_session: Session
) -> None:
    now = datetime.now(UTC)
    maybe, skip = FitDecision.MAYBE, FitDecision.SKIP
    jobs = [
        add_job(db_session, "maybe", score=88, decision=maybe, posted_at=now),
        add_job(db_session, "old", score=90, posted_at=now - timedelta(days=60)),
        add_job(db_session, "fresh", score=72, posted_at=now),
        add_job(db_session, "skip", score=89, decision=skip),
        add_job(db_session, "gone", score=90, is_active=False),
        add_job(db_session, "picked", score=90, status=JobStatus.SHORTLISTED),
        add_job(db_session, "closed", score=90, status=JobStatus.CLOSED),
    ]

    assert shown(client, "", *jobs) == ["fresh", "old", "maybe"]
    assert shown(client, "?min_score=80", *jobs) == ["old", "maybe"]
    assert shown(client, "?min_score=", *jobs) == ["fresh", "old", "maybe"]
    assert shown(client, "?tab=shortlisted", *jobs) == ["picked"]


def test_old_matches_are_listed_last(client: TestClient, db_session: Session) -> None:
    now = datetime.now(UTC)
    jobs = [
        add_job(db_session, "years old", score=95, posted_at=now - timedelta(days=700)),
        add_job(db_session, "months old", score=90, posted_at=now - timedelta(days=200)),
        add_job(db_session, "maybe", score=60, decision=FitDecision.MAYBE, posted_at=now),
    ]

    assert shown(client, "", *jobs) == ["maybe", "months old", "years old"]


def test_a_match_shows_its_details(client: TestClient, db_session: Session) -> None:
    job = add_job(db_session, "one", score=81, decision=FitDecision.MAYBE)
    assessment = db_session.scalars(select(Assessment)).one()
    assessment.reasoning = "Strong Python match. Second sentence."
    assessment.decision_reasons = ["asks for 4 years"]
    add_job(
        db_session,
        "copy",
        status=JobStatus.DUPLICATE,
        canonical_job_id=job.id,
        location="Remote - US",
    )

    text = client.get("/").text

    assert "81 maybe" in text
    assert "Strong Python match." in text and "Second sentence" not in text
    assert "Note: asks for 4 years" in text
    assert "New York, NY; Remote - US" in text
    assert 'href="https://example.com/one"' in text


def test_show_more_loads_the_next_jobs(client: TestClient, db_session: Session) -> None:
    jobs = [add_job(db_session, f"j{n}", score=80) for n in range(3)]

    page = client.get("/?limit=2&min_score=70").text

    assert "Showing 2 of 3" in page
    assert f"/?tab=matches&amp;min_score=70&amp;limit=52#job-{jobs[1].id}" in page
    assert "Show more" not in client.get("/?limit=3").text


def test_shortlisted_keeps_unscored_and_off_board_jobs(
    client: TestClient, db_session: Session
) -> None:
    job = add_job(
        db_session, "one", status=JobStatus.SHORTLISTED, status_reason="good team", is_active=False
    )

    assert shown(client, "?tab=shortlisted", job) == ["one"]
    text = client.get("/?tab=shortlisted").text
    assert "off board" in text and "not scored" in text and "My note: good team" in text


def test_applied_is_newest_first_with_its_details(client: TestClient, db_session: Session) -> None:
    older, newer = add_job(db_session, "older", score=95), add_job(db_session, "newer", score=60)
    record_application(db_session, older.id, applied_on=date(2026, 12, 1), contact="Sam", note="hi")
    record_application(db_session, newer.id, applied_on=date(2026, 12, 8))

    assert shown(client, "?tab=applied", older, newer) == ["newer", "older"]
    text = client.get("/?tab=applied").text
    assert "applied 2026-12-01 (company site), follow up 2026-12-08" in text
    assert "contact: Sam" in text and "My note: hi" in text


def test_posting_text_is_escaped_and_only_web_links_are_clickable(
    client: TestClient, db_session: Session
) -> None:
    add_job(
        db_session,
        "one",
        score=80,
        title="<script>alert(1)</script>",
        company_name='"><img src=x>',
        url="javascript:alert(1)",
    )

    text = client.get("/").text

    assert "&lt;script&gt;alert(1)" in text
    assert "<script>alert" not in text and "<img" not in text and "javascript:" not in text


@pytest.mark.parametrize("tab", ["matches", "shortlisted", "applied"])
def test_the_page_only_offers_to_record_things(
    client: TestClient, db_session: Session, tab: str
) -> None:
    """Hard rule 1: no button submits an application."""
    add_job(db_session, "match", score=80)
    add_job(db_session, "picked", status=JobStatus.SHORTLISTED)
    record_application(db_session, add_job(db_session, "sent").id)

    text = client.get(f"/?tab={tab}").text
    actions = {part.split('"')[0] for part in text.split('data-action="')[1:]}

    assert actions <= {"shortlist", "applied", "close", "generate", "approve"}
    assert text.count(' action="') == 1 and 'method="get" action="/"' in text  # the score filter


# --- Buttons ---


def test_shortlist_saves_the_note(client: TestClient, db_session: Session) -> None:
    job = add_job(db_session, "one", score=80)

    response = client.post(f"/jobs/{job.id}/shortlist", json={"note": " great team "})

    assert response.status_code == 200
    assert "shortlisted" in response.json()["message"]
    assert (job.status, job.status_reason) == (JobStatus.SHORTLISTED, "great team")


def test_mark_applied_saves_the_details(client: TestClient, db_session: Session) -> None:
    job = add_job(db_session, "one", score=80)
    details = {"applied_on": "2026-12-21", "channel": "referral", "contact": "Sam", "note": "hi"}

    response = client.post(f"/jobs/{job.id}/applied", json=details)

    assert response.status_code == 200
    assert "follow up 2026-12-28" in response.json()["message"]
    saved = db_session.scalars(select(Application)).one()
    assert (saved.channel, saved.contact_name, saved.notes) == ("referral", "Sam", "hi")
    assert job.status == JobStatus.APPLIED


def test_mark_applied_with_empty_fields_uses_the_defaults(
    client: TestClient, db_session: Session
) -> None:
    job = add_job(db_session, "one", status=JobStatus.SHORTLISTED, status_reason="my note")

    client.post(f"/jobs/{job.id}/applied", json={"channel": "", "contact": " ", "note": ""})

    saved = db_session.scalars(select(Application)).one()
    assert (saved.channel, saved.contact_name, saved.notes) == ("company site", None, "my note")
    assert saved.applied_at.astimezone().date() == date.today()


def test_an_out_of_date_page_keeps_the_saved_date(client: TestClient, db_session: Session) -> None:
    job = add_job(db_session, "one", score=80)
    record_application(db_session, job.id, applied_on=date(2026, 12, 1))

    response = client.post(f"/jobs/{job.id}/applied", json={"channel": "", "note": ""})

    assert "already marked applied" in response.json()["message"]
    saved = db_session.scalars(select(Application)).one()
    assert saved.applied_at.astimezone().date() == date(2026, 12, 1)


def test_not_interested_closes_the_job(client: TestClient, db_session: Session) -> None:
    job = add_job(db_session, "one", score=80)

    response = client.post(f"/jobs/{job.id}/close")

    assert response.status_code == 200
    assert (job.status, job.status_reason) == (JobStatus.CLOSED, "not interested")
    assert shown(client, "", job) == []


@pytest.mark.parametrize("status", [JobStatus.APPLIED, JobStatus.NEW, JobStatus.DUPLICATE])
def test_only_open_matches_can_be_closed(db_session: Session, status: JobStatus) -> None:
    job = add_job(db_session, "one", status=status)

    with pytest.raises(TrackingError, match=f"status is {status.value}"):
        close_job(db_session, job.id)

    assert job.status == status


@pytest.mark.parametrize("action", ["shortlist", "applied"])
def test_a_refused_change_is_explained_and_not_saved(
    client: TestClient, db_session: Session, action: str
) -> None:
    job = add_job(db_session, "one", status=JobStatus.CLOSED)
    db_session.commit()

    response = client.post(f"/jobs/{job.id}/{action}", json={})

    assert response.status_code == 409
    assert "because its status is closed" in response.json()["message"]
    db_session.refresh(job)
    assert job.status == JobStatus.CLOSED
    assert db_session.scalars(select(Application)).all() == []


def test_bad_input_gets_a_message(client: TestClient, db_session: Session) -> None:
    job = add_job(db_session, "one", score=80)
    db_session.commit()
    tomorrow = str(date.today() + timedelta(days=1))

    future = client.post(f"/jobs/{job.id}/applied", json={"applied_on": tomorrow})
    not_a_date = client.post(f"/jobs/{job.id}/applied", json={"applied_on": "soon"})
    unknown = client.post("/jobs/999999999/shortlist", json={})

    assert (future.status_code, not_a_date.status_code, unknown.status_code) == (409, 422, 409)
    assert "in the future" in future.json()["message"]
    assert "applied_on" in not_a_date.json()["message"]
    assert "no job with this ID" in unknown.json()["message"]
    db_session.refresh(job)
    assert job.status == JobStatus.SCORED


# --- Safety ---


@pytest.mark.parametrize(
    "headers",
    [
        {"Host": "evil.example"},
        {"Host": f"evil.example:{PORT}", "Origin": f"http://evil.example:{PORT}"},
        {"Host": "127.0.0.1:9999"},
        {"Origin": "https://evil.example"},
        {"Origin": "null"},
        {"Origin": "http://127.0.0.1:9999"},
        {"Origin": ""},
    ],
)
@pytest.mark.parametrize("action", ["shortlist", "applied", "close"])
def test_other_sites_cannot_change_anything(
    client: TestClient, db_session: Session, headers: dict[str, str], action: str
) -> None:
    job = add_job(db_session, "one", score=80)

    response = client.post(f"/jobs/{job.id}/{action}", json={}, headers=headers)

    assert response.status_code in {400, 403}
    assert job.status == JobStatus.SCORED
    assert db_session.scalars(select(Application)).all() == []


def test_a_change_without_an_origin_is_refused(client: TestClient, db_session: Session) -> None:
    job = add_job(db_session, "one", score=80)
    del client.headers["Origin"]

    assert client.post(f"/jobs/{job.id}/shortlist", json={}).status_code == 403
    assert job.status == JobStatus.SCORED


def test_a_foreign_host_cannot_read_the_page(client: TestClient) -> None:
    assert client.get("/", headers={"Host": "evil.example"}).status_code == 400
    assert client.get("/", headers={"Host": f"localhost:{PORT}"}).status_code == 200


def test_other_sites_cannot_frame_the_page(client: TestClient) -> None:
    policy = client.get("/").headers["Content-Security-Policy"]

    assert "frame-ancestors 'none'" in policy and "script-src 'self';" in policy
    assert client.get("/static/jobs.js").status_code == 200


def test_it_listens_on_this_computer_only_and_reports_a_busy_port() -> None:
    with listen(0) as listener:
        address, port = listener.getsockname()
        assert address == HOST == "127.0.0.1"
        assert listener.family == socket.AF_INET
        with pytest.raises(PortInUse):
            listen(port)


def test_a_finished_draft_stays_in_shortlisted(client: TestClient, db_session: Session) -> None:
    job = add_job(db_session, "one", status=JobStatus.DRAFT_READY, status_reason="my note")
    other = add_job(db_session, "two", status=JobStatus.SHORTLISTED)

    text = client.get("/?tab=shortlisted").text

    assert set(shown(client, "?tab=shortlisted", job, other)) == {"one", "two"}
    assert text.count("draft ready") == 1
    assert "My note: my note" in text


def test_changing_the_note_or_closing_works_on_a_finished_draft(
    client: TestClient, db_session: Session
) -> None:
    job = add_job(db_session, "one", status=JobStatus.DRAFT_READY)

    client.post(f"/jobs/{job.id}/shortlist", json={"note": "new"})
    assert (job.status, job.status_reason) == (JobStatus.DRAFT_READY, "new")

    client.post(f"/jobs/{job.id}/close")
    assert job.status == JobStatus.CLOSED
