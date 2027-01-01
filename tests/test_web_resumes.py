"""S14.5: generating, previewing, approving and downloading resumes on the jobs page."""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from io import BytesIO
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from httpx import Response
from pypdf import PdfReader
from sqlalchemy import select
from sqlalchemy.orm import Session

from fakes import FakeLLMClient
from talent_radar.config import Settings
from talent_radar.db.models import Application, Draft, DraftStatus, Job, JobStatus
from talent_radar.llm.client import LLMOutputError
from talent_radar.pipeline import drafts as drafts_module
from talent_radar.pipeline.tailor import REPLACED
from talent_radar.profile import ExperienceBank, load_profile
from talent_radar.render.pdf import render_resume
from talent_radar.resume import (
    BaseResume,
    assemble_resume,
    build_base_resume,
    load_base_resume,
)
from talent_radar.web.app import ResumeFiles, create_app
from test_resume_queue import wait
from test_tracking import add_job

PORT = 8765
ORIGIN = f"http://127.0.0.1:{PORT}"
PROFILE_DIR = Path(__file__).resolve().parents[1] / "profile"
SECRET = "Project Bluebird"  # in the example bank's never_mention

pytestmark = pytest.mark.db


@pytest.fixture
def files(tmp_path: Path) -> ResumeFiles:
    settings = Settings(
        _env_file=None,
        database_url="postgresql+psycopg://u:p@localhost:5432/db",
        llm_model_default="claude-haiku-5-5",
        llm_model_tailor="claude-opus-5-6",
        llm_api_key="test-key",
        project_root=tmp_path,
    )
    bank = load_profile(PROFILE_DIR / "experience_bank.example.yaml")
    return ResumeFiles(settings, bank, load_base_resume(PROFILE_DIR / "base_resume.example.yaml"))


@pytest.fixture
def client(
    db_session: Session, files: ResumeFiles, fake_llm: FakeLLMClient
) -> Iterator[TestClient]:
    """The page with a fake LLM that returns the base resume and finds nothing wrong.

    The background thread shares the test's session. Keeping loaded values after a commit means
    that reading `job.id` here doesn't query the database while that thread is using it.
    """
    db_session.expire_on_commit = False
    fake_llm.set_response("tailor", answer(files.bank, files.base))
    results = [{"id": f"s{n}", "issues": [], "supported": True} for n in range(1, 40)]
    fake_llm.set_response("verify", {"results": results})

    @contextmanager
    def scope() -> Iterator[Session]:
        try:
            yield db_session
            db_session.commit()
        except Exception:
            db_session.rollback()
            raise

    app = create_app(PORT, scope, lambda: files)
    yield TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN})
    for job_id in app.state.resumes.active():
        wait(app.state.resumes, job_id)


def answer(bank: ExperienceBank, base: BaseResume) -> dict[str, Any]:
    return {
        "resume": build_base_resume(bank, base).model_dump(mode="json"),
        "notes": {"angle": "APIs first.", "stretches": [], "questions": []},
    }


def generate(client: TestClient, job: Job, note: str = "") -> dict[str, Any]:
    """Generate a resume and wait for it. Returns the final progress."""
    response = client.post(f"/jobs/{job.id}/generate", json={"note": note})
    assert response.status_code == 200, response.text
    wait(client.app.state.resumes, job.id)  # type: ignore[attr-defined]
    return client.get(f"/jobs/{job.id}/progress").json()


def approve(client: TestClient, job: Job, draft: Draft) -> Response:
    return client.post(f"/jobs/{job.id}/approve", json={"draft_id": draft.id})


def all_drafts(session: Session) -> list[Draft]:
    return list(session.scalars(select(Draft).order_by(Draft.id)))


def text_of(pdf: bytes) -> str:
    return " ".join(page.extract_text() for page in PdfReader(BytesIO(pdf)).pages)


class Gate:
    """Holds the fake LLM until `open()`, so a test can act while a resume is being written."""

    def __init__(self, fake_llm: FakeLLMClient, monkeypatch: pytest.MonkeyPatch) -> None:
        self._started, self._open = threading.Event(), threading.Event()
        answer_now = fake_llm.complete_structured

        def held(*args: Any, **kwargs: Any) -> Any:
            self._started.set()
            assert self._open.wait(10)
            return answer_now(*args, **kwargs)

        monkeypatch.setattr(fake_llm, "complete_structured", held)

    def wait_until_writing(self) -> None:
        assert self._started.wait(10)

    def open(self) -> None:
        self._open.set()


@pytest.fixture
def gate(
    client: TestClient, fake_llm: FakeLLMClient, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Gate]:
    """Opened before `client` cleans up, even if the test fails."""
    gate = Gate(fake_llm, monkeypatch)
    yield gate
    gate.open()


# --- The whole way ---


def test_generate_preview_approve_download_and_apply(
    client: TestClient, db_session: Session, tmp_path: Path
) -> None:
    job = add_job(db_session, "one", score=80, company_name="Café & Co.")

    assert generate(client, job, "lead with APIs") == {
        "active": False,
        "failed": False,
        "message": "Resume ready",
    }
    [draft] = all_drafts(db_session)
    assert (job.status, job.status_reason) == (JobStatus.DRAFT_READY, "lead with APIs")
    card = client.get(f"/jobs/{job.id}/card").text
    assert "draft ready" in card and "1 page, fact-checked" in card
    assert f'name="draft_id" value="{draft.id}"' in card

    preview = client.get(f"/jobs/{job.id}/preview")
    assert preview.headers["Content-Type"] == "application/pdf"
    assert preview.headers["Content-Disposition"].startswith("inline")
    assert "DRAFT" in text_of(preview.content)
    assert client.get(f"/jobs/{job.id}/resume").status_code == 409  # not approved yet

    approved = approve(client, job, draft)
    assert approved.status_code == 200
    assert approved.json()["download"] == f"/jobs/{job.id}/resume"
    assert (job.status, job.status_reason) == (JobStatus.APPROVED, "lead with APIs")
    assert draft.status == DraftStatus.APPROVED
    assert draft.rendered_path == f"output/resumes/{job.id}-cafe-co-engineer-one.pdf"

    for _ in range(2):  # it can be downloaded again
        download = client.get(f"/jobs/{job.id}/resume")
        assert download.headers["Content-Disposition"] == (
            'attachment; filename="Alex_Rivera_Resume_Cafe_Co.pdf"'
        )
        assert download.content == (tmp_path / draft.rendered_path).read_bytes()
    assert "DRAFT" not in text_of(download.content)
    page = client.get("/?tab=shortlisted").text
    assert "resume approved" in page and "Download resume" in page

    assert client.post(f"/jobs/{job.id}/applied", json={}).status_code == 200
    assert job.status == JobStatus.APPLIED
    assert db_session.scalars(select(Application)).one().notes == "lead with APIs"
    assert "Download resume" in client.get("/?tab=applied").text


def test_the_watermark_does_not_change_the_layout(files: ResumeFiles) -> None:
    resume = assemble_resume(files.bank, build_base_resume(files.bank, files.base))

    final, draft = render_resume(resume), render_resume(resume, draft=True)

    assert (final.page_count, final.space_left) == (draft.page_count, draft.space_left)
    assert "DRAFT" in text_of(draft.pdf) and "DRAFT" not in text_of(final.pdf)


# --- Generating ---


def test_a_second_request_while_writing_starts_nothing(
    client: TestClient, db_session: Session, fake_llm: FakeLLMClient, gate: Gate
) -> None:
    job = add_job(db_session, "one", score=80)
    client.post(f"/jobs/{job.id}/generate", json={})
    gate.wait_until_writing()

    again = client.post(f"/jobs/{job.id}/generate", json={})
    progress = client.get(f"/jobs/{job.id}/progress").json()
    page = client.get("/?tab=shortlisted").text

    assert again.json()["message"] == "Already writing this resume"
    assert progress == {"active": True, "failed": False, "message": "drafting"}
    assert "data-generating" in page  # so a reloaded page keeps showing progress
    gate.open()
    wait(client.app.state.resumes, job.id)  # type: ignore[attr-defined]
    assert [call["stage"] for call in fake_llm.calls] == ["tailor", "verify"]
    assert len(all_drafts(db_session)) == 1


def test_another_job_waits_its_turn(client: TestClient, db_session: Session, gate: Gate) -> None:
    first, second = add_job(db_session, "one", score=80), add_job(db_session, "two", score=80)
    client.post(f"/jobs/{first.id}/generate", json={})
    gate.wait_until_writing()

    client.post(f"/jobs/{second.id}/generate", json={})

    assert "waiting" in client.get(f"/jobs/{second.id}/progress").json()["message"]
    gate.open()
    wait(client.app.state.resumes, second.id)  # type: ignore[attr-defined]
    assert {draft.job_id for draft in all_drafts(db_session)} == {first.id, second.id}


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"status": JobStatus.CLOSED}, "its status is closed"),
        ({"status": JobStatus.APPLIED}, "its status is applied"),
        ({"is_active": False}, "no longer on the company's board"),
    ],
)
def test_a_job_that_cannot_have_a_resume_is_refused(
    client: TestClient, db_session: Session, fake_llm: FakeLLMClient, overrides, message: str
) -> None:
    job = add_job(db_session, "one", score=80, **overrides)
    db_session.commit()
    before = job.status

    response = client.post(f"/jobs/{job.id}/generate", json={"note": ""})

    assert response.status_code == 409
    assert message in response.json()["message"]
    db_session.refresh(job)
    assert job.status == before  # a match that left the board isn't shortlisted either
    assert fake_llm.calls == []


def test_a_failure_is_shown_and_can_be_tried_again(
    client: TestClient, db_session: Session, files: ResumeFiles, fake_llm: FakeLLMClient
) -> None:
    good = answer(files.bank, files.base)
    fake_llm.set_response("tailor", [LLMOutputError("cut off"), good])
    job = add_job(db_session, "one", score=80)

    failed = generate(client, job)

    assert failed["failed"] and "no draft was saved. cut off" in failed["message"]
    assert job.status == JobStatus.SHORTLISTED
    assert "no draft was saved. cut off" in client.get("/?tab=shortlisted").text
    assert not generate(client, job)["failed"]
    assert job.status == JobStatus.DRAFT_READY


def test_progress_after_a_restart_says_so(client: TestClient, db_session: Session) -> None:
    job = add_job(db_session, "one", status=JobStatus.SHORTLISTED)

    progress = client.get(f"/jobs/{job.id}/progress").json()

    assert (progress["active"], progress["failed"]) == (False, True)
    assert "restarted" in progress["message"]


def test_generating_again_replaces_an_approved_resume_only_when_it_works(
    client: TestClient, db_session: Session, files: ResumeFiles, fake_llm: FakeLLMClient
) -> None:
    good = answer(files.bank, files.base)
    fake_llm.set_response("tailor", [good, LLMOutputError("cut off"), good])
    job = add_job(db_session, "one", score=80)
    generate(client, job, "my note")
    approve(client, job, all_drafts(db_session)[0])

    assert generate(client, job)["failed"]
    assert job.status == JobStatus.APPROVED
    assert client.get(f"/jobs/{job.id}/resume").status_code == 200

    assert not generate(client, job)["failed"]
    old, new = all_drafts(db_session)
    assert (old.status, old.rejection_reason) == (DraftStatus.REJECTED, REPLACED)
    assert new.status == DraftStatus.DRAFT
    assert (job.status, job.status_reason) == (JobStatus.DRAFT_READY, "my note")
    assert client.get(f"/jobs/{job.id}/resume").status_code == 409


# --- Approving ---


def no_report(draft: Draft, files: ResumeFiles) -> None:
    draft.verifier_report = None


def unsupported_number(draft: Draft, files: ResumeFiles) -> None:
    content = dict(draft.content)
    summary = [{**content["resume"]["summary"][0], "text": "Served 987654 users."}]
    draft.content = {**content, "resume": {**content["resume"], "summary": summary}}


def confidential_header(draft: Draft, files: ResumeFiles) -> None:
    files.bank.experience[0].location = SECRET.replace(" ", "\n")


def deleted_fact(draft: Draft, files: ResumeFiles) -> None:
    for entry in [*files.bank.experience, *files.bank.projects]:
        entry.facts.clear()


def unreadable(draft: Draft, files: ResumeFiles) -> None:
    draft.content = {"resume": "from another version"}


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (no_report, "never fact-checked"),
        (unsupported_number, "987654"),
        (confidential_header, "contains a confidential name"),
        (deleted_fact, "not approved"),
        (unreadable, "can't be read"),
    ],
)
def test_a_draft_that_fails_a_check_is_not_approved(
    client: TestClient,
    db_session: Session,
    files: ResumeFiles,
    tmp_path: Path,
    change: Callable[[Draft, ResumeFiles], None],
    message: str,
) -> None:
    job = add_job(db_session, "one", score=80)
    generate(client, job)
    [draft] = all_drafts(db_session)
    change(draft, files)
    db_session.commit()

    response = approve(client, job, draft)

    assert response.status_code == 409
    assert message in response.json()["message"]
    assert "bluebird" not in response.text.lower()
    db_session.refresh(job)
    assert (job.status, draft.status) == (JobStatus.DRAFT_READY, DraftStatus.DRAFT)
    assert not (tmp_path / "output").exists()


def test_a_resume_over_one_page_is_not_approved(
    client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    job = add_job(db_session, "one", score=80)
    generate(client, job)
    [draft] = all_drafts(db_session)

    def too_long(resume: Any, *, draft: bool = False) -> Any:
        resume.experience[0].bullets[:] = ["One line."] * 90
        return render_resume(resume, draft=draft)

    monkeypatch.setattr(drafts_module, "render_resume", too_long)

    response = approve(client, job, draft)

    assert response.status_code == 409
    assert "not approved, because it's" in response.json()["message"]
    assert job.status == JobStatus.DRAFT_READY


def test_only_the_newest_draft_can_be_approved(client: TestClient, db_session: Session) -> None:
    job, other = add_job(db_session, "one", score=80), add_job(db_session, "two", score=80)
    generate(client, job)
    generate(client, job)
    generate(client, other)
    old, new, others = all_drafts(db_session)

    assert approve(client, job, old).status_code == 409
    assert approve(client, job, others).status_code == 409
    assert approve(client, job, new).status_code == 200
    again = approve(client, job, new)
    assert (again.status_code, "already approved" in again.text) == (200, True)


def test_nothing_is_approved_while_its_replacement_is_written(
    client: TestClient, db_session: Session, fake_llm: FakeLLMClient, monkeypatch
) -> None:
    job = add_job(db_session, "one", score=80)
    generate(client, job)
    draft_id = all_drafts(db_session)[0].id
    gate = Gate(fake_llm, monkeypatch)
    client.post(f"/jobs/{job.id}/generate", json={})
    try:
        gate.wait_until_writing()
        response = client.post(f"/jobs/{job.id}/approve", json={"draft_id": draft_id})
    finally:
        gate.open()

    assert response.status_code == 409
    assert "being written" in response.json()["message"]


def test_a_missing_file_is_explained(
    client: TestClient, db_session: Session, tmp_path: Path
) -> None:
    job = add_job(db_session, "one", score=80)
    generate(client, job)
    [draft] = all_drafts(db_session)
    approve(client, job, draft)
    (tmp_path / str(draft.rendered_path)).unlink()

    response = client.get(f"/jobs/{job.id}/resume")

    assert response.status_code == 409
    assert "is gone" in response.json()["message"]


# --- The card ---


def test_the_card_lists_what_the_checks_did_with_text_escaped(
    client: TestClient, db_session: Session
) -> None:
    job = add_job(db_session, "one", score=80)
    generate(client, job)
    [draft] = all_drafts(db_session)
    report = dict(draft.verifier_report)
    first, second, *rest = report["sentences"]
    first = {**first, "action": "rewritten", "original": "<b>Led</b> it", "reasons": ["too much"]}
    second = {**second, "warnings": ["dropped 'about'"]}
    draft.verifier_report = {**report, "sentences": [first, second, *rest]}
    db_session.commit()

    card = client.get(f"/jobs/{job.id}/card").text

    assert "Worth a second look (1)" in card and "dropped &#39;about&#39;" in card
    assert "What the checks changed (1)" in card and "Why: too much" in card
    assert "&lt;b&gt;Led&lt;/b&gt; it" in card and "<b>" not in card


def test_generate_is_offered_only_where_it_works(client: TestClient, db_session: Session) -> None:
    live = add_job(db_session, "live", status=JobStatus.SHORTLISTED)
    gone = add_job(db_session, "gone", status=JobStatus.SHORTLISTED, is_active=False)

    assert 'data-open="generate"' in client.get(f"/jobs/{live.id}/card").text
    assert 'data-open="generate"' not in client.get(f"/jobs/{gone.id}/card").text


# --- Safety ---


@pytest.mark.parametrize("headers", [{"Host": "evil.example"}, {"Origin": "https://evil.example"}])
def test_other_sites_cannot_generate_or_approve(
    client: TestClient, db_session: Session, fake_llm: FakeLLMClient, headers: dict[str, str]
) -> None:
    job = add_job(db_session, "one", score=80)
    generate(client, job)
    [draft] = all_drafts(db_session)
    paid = len(fake_llm.calls)

    for action, body in [("generate", {}), ("approve", {"draft_id": draft.id})]:
        response = client.post(f"/jobs/{job.id}/{action}", json=body, headers=headers)
        assert response.status_code in {400, 403}

    assert len(fake_llm.calls) == paid
    assert job.status == JobStatus.DRAFT_READY


def test_a_foreign_host_cannot_read_a_resume(client: TestClient, db_session: Session) -> None:
    job = add_job(db_session, "one", score=80)
    generate(client, job)

    for path in ("preview", "resume", "card", "progress"):
        url = f"/jobs/{job.id}/{path}"
        assert client.get(url, headers={"Host": "evil.example"}).status_code == 400
