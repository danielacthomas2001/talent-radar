"""The jobs page: a list of jobs, and buttons that call `pipeline/tracking.py`.

It records what I decide and writes resumes for me to download. Nothing here contacts an employer
or submits an application.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import date
from pathlib import Path as FilePath
from typing import Annotated

from fastapi import FastAPI, Path, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from jinja2 import Environment, PackageLoader, StrictUndefined
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field
from sqlalchemy.orm import Session

from talent_radar.config import ConfigError, Settings, get_settings
from talent_radar.db.models import JobStatus
from talent_radar.db.session import session_scope
from talent_radar.pipeline.drafts import DraftError, approve_draft, approved_resume, preview_pdf
from talent_radar.pipeline.tailor import require_tailorable, tailor_job
from talent_radar.pipeline.tracking import (
    DEFAULT_CHANNEL,
    TrackingError,
    _find_job,
    close_job,
    record_application,
    shortlist_job,
)
from talent_radar.profile import ExperienceBank, load_profile
from talent_radar.render.pdf import RenderError
from talent_radar.resume import BaseResume, load_base_resume
from talent_radar.web.generate import ResumeQueue
from talent_radar.web.listing import Tab, get_card, list_tab

PAGE_SIZE = 50
MAX_ID = 2**31 - 1  # the largest ID the database can hold

_SECURITY_HEADERS = {
    # Only our own script and styles run, and no other site can put the page in a frame.
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
        "img-src data:; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",
    "Cache-Control": "no-store",
}


def _blank_to_none(value: object) -> object:
    return (value.strip() or None) if isinstance(value, str) else value


OptionalText = Annotated[str | None, BeforeValidator(_blank_to_none)]
JobId = Annotated[int, Path(ge=1, le=MAX_ID)]
# The limits sit on the `int`, because they can't be checked on the None an empty box becomes.
Score = Annotated[int, Field(ge=0, le=100)]
MinScore = Annotated[Score | None, BeforeValidator(_blank_to_none), Query()]


class ShortlistRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    note: OptionalText = None


class AppliedRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Left out unless I picked a date, so an out-of-date page can't replace a saved one.
    applied_on: Annotated[date | None, BeforeValidator(_blank_to_none)] = None
    channel: OptionalText = None
    contact: OptionalText = None
    note: OptionalText = None


class GenerateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    note: OptionalText = None


class ApproveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    draft_id: int  # the one on the page, so I can't approve a newer one I haven't seen


@dataclass(frozen=True)
class ResumeFiles:
    settings: Settings
    bank: ExperienceBank
    base: BaseResume


def load_resume_files() -> ResumeFiles:
    """Read again for every request, so edits to the bank count without a restart."""
    return ResumeFiles(get_settings(), load_profile(), load_base_resume())


def create_app(
    port: int,
    scope: Callable[[], AbstractContextManager[Session]] = session_scope,
    load_files: Callable[[], ResumeFiles] = load_resume_files,
) -> FastAPI:
    """The app for `port`, which decides the `Host` and `Origin` values it accepts."""
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.mount("/static", StaticFiles(directory=FilePath(__file__).parent / "static"))
    environment = Environment(
        loader=PackageLoader("talent_radar", "web/templates"),
        autoescape=True,
        undefined=StrictUndefined,
        trim_blocks=True,
        lstrip_blocks=True,
    )
    template = environment.get_template("jobs.html.j2")
    card_template = environment.get_template("card.html.j2")

    def write_resume(job_id: int, on_progress: Callable[[str], None]) -> None:
        files = load_files()
        with scope() as session:
            tailor_job(
                session, files.settings, files.bank, files.base, job_id, on_progress=on_progress
            )

    resumes = ResumeQueue(write_resume)
    app.state.resumes = resumes
    hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}

    @app.middleware("http")
    async def guard(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        """Refuse other sites: a foreign `Host` (DNS rebinding) or a foreign `Origin`."""
        host = request.headers.get("host", "")
        response: Response
        if host not in hosts:
            response = PlainTextResponse("Unknown host", status_code=400)
        elif (
            request.method not in {"GET", "HEAD"}
            and request.headers.get("origin") != f"http://{host}"
        ):
            response = JSONResponse(
                {"message": "Refused: this request didn't come from the jobs page"}, status_code=403
            )
        else:
            response = await call_next(request)
        response.headers.update(_SECURITY_HEADERS)
        return response

    @app.exception_handler(TrackingError)
    async def refused(_: Request, error: TrackingError) -> JSONResponse:
        return JSONResponse({"message": str(error)}, status_code=409)

    @app.exception_handler(ConfigError)
    @app.exception_handler(RenderError)
    async def not_set_up(_: Request, error: Exception) -> JSONResponse:
        return JSONResponse({"message": str(error)}, status_code=409)

    @app.exception_handler(RequestValidationError)
    async def invalid(_: Request, error: RequestValidationError) -> JSONResponse:
        problems = [f"{item['loc'][-1]}: {item['msg']}" for item in error.errors()]
        return JSONResponse({"message": "; ".join(problems)}, status_code=422)

    @app.get("/", response_class=HTMLResponse)
    def page(
        tab: Tab = Tab.MATCHES,
        min_score: MinScore = None,
        limit: Annotated[int, Query(ge=1, le=10_000)] = PAGE_SIZE,
    ) -> str:
        with scope() as session:
            jobs, total = list_tab(session, tab, min_score=min_score, limit=limit)
        return template.render(
            tabs=list(Tab),
            tab=tab,
            jobs=jobs,
            total=total,
            min_score=min_score,
            next_limit=limit + PAGE_SIZE,
            default_channel=DEFAULT_CHANNEL,
            progress={job.job_id: resumes.get(job.job_id) for job in jobs},
        )

    @app.post("/jobs/{job_id}/shortlist")
    def shortlist(job_id: JobId, body: ShortlistRequest) -> dict[str, str]:
        with scope() as session:
            return {"message": shortlist_job(session, job_id, body.note)}

    @app.post("/jobs/{job_id}/applied")
    def applied(job_id: JobId, body: AppliedRequest) -> dict[str, str]:
        with scope() as session:
            message = record_application(
                session,
                job_id,
                channel=body.channel,
                contact=body.contact,
                note=body.note,
                applied_on=body.applied_on,
            )
        return {"message": message}

    @app.post("/jobs/{job_id}/close")
    def close(job_id: JobId) -> dict[str, str]:
        with scope() as session:
            return {"message": close_job(session, job_id)}

    @app.get("/jobs/{job_id}/card", response_class=HTMLResponse)
    def card(job_id: JobId) -> str:
        """One card as the Shortlisted tab shows it, to replace the one on the page."""
        with scope() as session:
            job = get_card(session, job_id)
        return card_template.render(
            job=job,
            tab=Tab.SHORTLISTED,
            default_channel=DEFAULT_CHANNEL,
            progress={job_id: resumes.get(job_id)},
        )

    @app.post("/jobs/{job_id}/generate")
    def generate(job_id: JobId, body: GenerateRequest) -> dict[str, str]:
        """Start writing a resume. Shortlists the job first if needed."""

        def prepare() -> None:
            with scope() as session:
                job, label = _find_job(session, job_id)
                if job.status == JobStatus.SCORED or body.note is not None:
                    shortlist_job(session, job_id, body.note)
                require_tailorable(job, label)  # raising undoes the line above

        started = resumes.start(job_id, prepare)
        return {"message": "Writing a resume" if started else "Already writing this resume"}

    @app.get("/jobs/{job_id}/progress")
    def progress(job_id: JobId) -> dict[str, str | bool]:
        """Reads memory only, because the page asks every two seconds."""
        now = resumes.get(job_id)
        if now is None:
            return {"active": False, "failed": True, "message": "The page was restarted. Try again"}
        return {"active": now.active, "failed": now.failed, "message": now.message}

    @app.get("/jobs/{job_id}/preview")
    def preview(job_id: JobId) -> Response:
        with scope() as session:
            pdf = preview_pdf(session, load_files().bank, job_id)
        return _pdf(pdf, f"DRAFT-{job_id}.pdf", download=False)

    @app.post("/jobs/{job_id}/approve")
    def approve(job_id: JobId, body: ApproveRequest) -> dict[str, str]:
        now = resumes.get(job_id)
        if now is not None and now.active:
            raise DraftError(f"#{job_id}: a new resume is being written. Wait for it, then reload")
        files = load_files()
        with scope() as session:
            message = approve_draft(session, files.settings, files.bank, job_id, body.draft_id)
        return {"message": message, "download": f"/jobs/{job_id}/resume"}

    @app.get("/jobs/{job_id}/resume")
    def resume(job_id: JobId) -> Response:
        files = load_files()
        with scope() as session:
            pdf, name = approved_resume(session, files.settings, files.bank, job_id)
        return _pdf(pdf, name, download=True)

    return app


def _pdf(content: bytes, name: str, *, download: bool) -> Response:
    """`name` must be plain ASCII without quotes."""
    kind = "attachment" if download else "inline"
    return Response(
        content,
        media_type="application/pdf",
        headers={"Content-Disposition": f'{kind}; filename="{name}"'},
    )
