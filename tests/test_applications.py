"""S9.3: recording applications I submitted myself."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from talent_radar.cli import app
from talent_radar.db.models import Application, Draft, DraftStatus, DraftType, Job, JobStatus
from talent_radar.pipeline.tracking import (
    TrackingError,
    add_business_days,
    record_application,
    shortlist_job,
)

MONDAY = date(2026, 12, 21)


def add_job(session: Session, name: str = "one", **overrides: object) -> Job:
    values: dict[str, object] = {
        "company_name": "Acme Labs",
        "source": "greenhouse",
        "source_job_id": name,
        "url": f"https://example.com/{name}",
        "title": f"Engineer {name}",
        "description_text": "Build APIs.",
        "dedupe_key": name,
        "description_hash": "a" * 64,
        "status": JobStatus.SHORTLISTED,
    }
    values.update(overrides)
    job = Job(**values)  # type: ignore[arg-type]
    session.add(job)
    session.flush()
    return job


def saved(session: Session) -> Application:
    return session.scalars(select(Application)).one()


@pytest.mark.parametrize(
    ("start", "expected"),
    [
        (date(2026, 12, 21), date(2026, 12, 28)),  # Monday to Monday
        (date(2026, 12, 23), date(2026, 12, 30)),  # Wednesday to Wednesday
        (date(2026, 12, 25), date(2027, 1, 1)),  # Friday to Friday
        (date(2026, 12, 26), date(2027, 1, 1)),  # Saturday to Friday
        (date(2026, 12, 27), date(2027, 1, 1)),  # Sunday to Friday
    ],
)
def test_follow_up_date_skips_weekends(start: date, expected: date) -> None:
    assert add_business_days(start, 5) == expected


@pytest.mark.db
@pytest.mark.parametrize(
    "status",
    [JobStatus.APPROVED, JobStatus.SHORTLISTED, JobStatus.SCORED, JobStatus.FILTERED_OUT],
)
def test_records_the_application(db_session: Session, status: JobStatus) -> None:
    job = add_job(db_session, status=status, status_reason="old reason")

    message = record_application(
        db_session,
        job.id,
        channel="referral",
        contact="Sam",
        note="via meetup",
        applied_on=MONDAY,
    )

    application = saved(db_session)
    assert job.status == JobStatus.APPLIED
    assert application.job_id == job.id
    assert application.applied_at.astimezone().date() == MONDAY
    assert application.next_follow_up_at.astimezone().date() == date(2026, 12, 28)
    assert (application.channel, application.contact_name) == ("referral", "Sam")
    assert application.notes == "via meetup"
    assert "applied 2026-12-21 (referral), follow up 2026-12-28" in message


@pytest.mark.db
def test_defaults_are_today_company_site_and_the_shortlist_note(db_session: Session) -> None:
    job = add_job(db_session, status=JobStatus.SCORED)
    shortlist_job(db_session, job.id, "great team")

    record_application(db_session, job.id)

    application = saved(db_session)
    assert application.applied_at.astimezone().date() == date.today()
    assert application.channel == "company site"
    assert application.notes == "great team"


@pytest.mark.db
def test_a_filter_reason_is_not_saved_as_a_note(db_session: Session) -> None:
    job = add_job(db_session, status=JobStatus.FILTERED_OUT, status_reason="title: excluded")

    record_application(db_session, job.id)

    assert saved(db_session).notes is None


@pytest.mark.db
def test_running_it_again_corrects_only_what_is_given(db_session: Session) -> None:
    job = add_job(db_session)
    record_application(db_session, job.id, channel="referral", note="keep me", applied_on=MONDAY)

    unchanged = record_application(db_session, job.id)
    updated = record_application(db_session, job.id, applied_on=MONDAY + timedelta(days=1))

    application = saved(db_session)
    assert "already marked applied" in unchanged
    assert "application updated" in updated
    assert application.applied_at.astimezone().date() == date(2026, 12, 22)
    assert application.next_follow_up_at.astimezone().date() == date(2026, 12, 29)
    assert (application.channel, application.notes) == ("referral", "keep me")
    assert job.status_reason == "applied 2026-12-22 (referral), follow up 2026-12-29"


@pytest.mark.db
@pytest.mark.parametrize(
    "status",
    [
        JobStatus.NEW,
        JobStatus.REPLIED,
        JobStatus.FOLLOW_UP_DUE,
        JobStatus.CLOSED,
    ],
)
def test_other_statuses_are_refused(db_session: Session, status: JobStatus) -> None:
    job = add_job(db_session, status=status)

    with pytest.raises(TrackingError, match=f"status is {status.value}"):
        record_application(db_session, job.id)

    assert job.status == status
    assert db_session.scalars(select(Application)).all() == []


@pytest.mark.db
def test_applying_with_my_own_resume_leaves_the_draft_unapproved(db_session: Session) -> None:
    job = add_job(db_session, status=JobStatus.DRAFT_READY, status_reason="my note")
    draft = Draft(job_id=job.id, type=DraftType.RESUME, content={})
    db_session.add(draft)

    record_application(db_session, job.id)

    assert job.status == JobStatus.APPLIED
    assert saved(db_session).notes == "my note"
    assert draft.status != DraftStatus.APPROVED


@pytest.mark.db
def test_duplicates_future_dates_and_unknown_jobs_are_refused(db_session: Session) -> None:
    main = add_job(db_session, "main")
    copy = add_job(db_session, "copy", status=JobStatus.DUPLICATE, canonical_job_id=main.id)

    with pytest.raises(TrackingError, match=f"copy of #{main.id}"):
        record_application(db_session, copy.id)
    with pytest.raises(TrackingError, match="future"):
        record_application(db_session, main.id, applied_on=date.today() + timedelta(days=1))
    with pytest.raises(TrackingError, match="no job"):
        record_application(db_session, 2**31 - 1)

    assert main.status == JobStatus.SHORTLISTED


@pytest.mark.db
def test_cli(db_session: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    @contextmanager
    def fake_scope() -> Iterator[Session]:
        yield db_session

    monkeypatch.setattr("talent_radar.cli.session_scope", fake_scope)
    job = add_job(db_session)
    runner = CliRunner()
    wide = {"COLUMNS": "200"}

    done = runner.invoke(app, ["mark-applied", str(job.id), "--date", "2026-12-21"])
    listed = runner.invoke(app, ["jobs", "list", "--status", "applied"], env=wide)
    unknown = runner.invoke(app, ["mark-applied", str(2**31 - 1)])
    bad_date = runner.invoke(app, ["mark-applied", str(job.id), "--date", "yesterday"])

    assert done.exit_code == 0, done.output
    assert "marked applied" in done.output
    assert "applied 2026-12-21 (company site), follow up 2026-12-28" in listed.output
    assert unknown.exit_code == 1
    assert "no job with this ID" in unknown.output
    assert bad_date.exit_code == 2
