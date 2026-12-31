"""The jobs page: a list of jobs, and buttons that call `pipeline/tracking.py`.

It records what I decide. Nothing here contacts an employer or submits an application.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from contextlib import AbstractContextManager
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

from talent_radar.db.session import session_scope
from talent_radar.pipeline.tracking import (
    DEFAULT_CHANNEL,
    TrackingError,
    close_job,
    record_application,
    shortlist_job,
)
from talent_radar.web.listing import Tab, list_tab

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


def create_app(
    port: int, scope: Callable[[], AbstractContextManager[Session]] = session_scope
) -> FastAPI:
    """The app for `port`, which decides the `Host` and `Origin` values it accepts."""
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.mount("/static", StaticFiles(directory=FilePath(__file__).parent / "static"))
    template = Environment(
        loader=PackageLoader("talent_radar", "web/templates"),
        autoescape=True,
        undefined=StrictUndefined,
        trim_blocks=True,
        lstrip_blocks=True,
    ).get_template("jobs.html.j2")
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

    return app
