"""Greenhouse public job board adapter.

Endpoint (verified 2026-12-18, no auth):
    GET https://boards-api.greenhouse.io/v1/boards/{board_token}/jobs
        ?content=true          include the job description
        &pay_transparency=true include `pay_input_ranges`

Response: `{"jobs": [...], "meta": {"total": N}}`. Fields used per job:
    id                int; unique per board, used as `source_job_id`
    title             str
    absolute_url      str; public posting URL
    location.name     str; free text, e.g. "San Francisco, CA | New York City, NY"
    content           str; HTML that is itself HTML-escaped ("&lt;p&gt;...")
    first_published   ISO-8601 with offset; used as `posted_at`
    updated_at        ISO-8601 with offset; fallback for `posted_at`
    pay_input_ranges  list of {min_cents, max_cents, currency_type, title}; may be empty

An unknown board token returns 404 `{"status": 404, "error": "Job not found"}`.
"""

from __future__ import annotations

import html
from datetime import datetime

from pydantic import BaseModel, ConfigDict, ValidationError

from talent_radar.sources.base import JobPosting, RawJob
from talent_radar.sources.http import HttpClient, HttpError
from talent_radar.sources.text import html_to_text, normalize_location

BOARD_API_URL = "https://boards-api.greenhouse.io/v1/boards/{board_token}/jobs"
SALARY_CURRENCY = "USD"


class _Location(BaseModel):
    name: str | None = None


class _PayRange(BaseModel):
    min_cents: int | None = None
    max_cents: int | None = None
    currency_type: str | None = None


class _GreenhouseJob(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: int
    title: str
    absolute_url: str
    location: _Location | None = None
    content: str | None = None
    first_published: datetime | None = None
    updated_at: datetime | None = None
    pay_input_ranges: list[_PayRange] | None = None


class GreenhouseAdapter:
    """Fetches and normalizes one company's Greenhouse board."""

    name = "greenhouse"

    def __init__(
        self, board_token: str, company_name: str, http: HttpClient, *, with_content: bool = True
    ) -> None:
        """`with_content=False` leaves out descriptions and pay, for a much smaller response."""
        self.board_token = board_token
        self.company_name = company_name
        self._http = http
        self._with_content = with_content

    def fetch(self) -> list[RawJob]:
        url = BOARD_API_URL.format(board_token=self.board_token)
        params = {"content": "true", "pay_transparency": "true"} if self._with_content else None
        response = self._http.get(url, params=params)
        if response.status_code != 200:
            raise HttpError(
                f"Greenhouse board '{self.board_token}' returned HTTP {response.status_code}",
                status_code=response.status_code,
            )
        try:
            jobs = response.json()["jobs"]
        except (ValueError, KeyError, TypeError) as error:
            raise HttpError(
                f"Greenhouse board '{self.board_token}' returned an unexpected body",
                status_code=response.status_code,
            ) from error
        if not isinstance(jobs, list):
            raise HttpError(
                f"Greenhouse board '{self.board_token}' returned a non-list 'jobs'",
                status_code=response.status_code,
            )
        return [RawJob(source=self.name, source_job_id=str(job["id"]), payload=job) for job in jobs]

    def normalize(self, raw: RawJob) -> JobPosting:
        try:
            job = _GreenhouseJob.model_validate(raw.payload)
        except ValidationError as error:
            raise ValueError(
                f"Greenhouse job {raw.source_job_id} on '{self.board_token}' is malformed: {error}"
            ) from error

        location = normalize_location(job.location.name if job.location else None)
        salary_min, salary_max = _usd_salary(job.pay_input_ranges or [])
        return JobPosting(
            source=self.name,
            source_job_id=str(job.id),
            company_name=self.company_name,
            title=job.title.strip(),
            url=job.absolute_url,
            location=location.location,
            remote_type=location.remote_type,
            description_text=html_to_text(html.unescape(job.content or "")),
            posted_at=job.first_published or job.updated_at,
            salary_min=salary_min,
            salary_max=salary_max,
        )


def _usd_salary(ranges: list[_PayRange]) -> tuple[int | None, int | None]:
    """Whole-dollar bounds of the first USD range.

    `jobs` has no currency column, so non-USD ranges are dropped rather than stored as dollars.
    """
    for pay in ranges:
        if pay.currency_type == SALARY_CURRENCY:
            return _dollars(pay.min_cents), _dollars(pay.max_cents)
    return None, None


def _dollars(cents: int | None) -> int | None:
    return None if cents is None else cents // 100
