"""Lever public postings adapter.

Endpoint (verified 2026-12-18, no auth):
    GET https://api.lever.co/v0/postings/{site}?mode=json

Response: a JSON array of postings (not wrapped in an object). An unpaginated
request returned the full Palantir board (315 postings). Fields used per posting:
    id                UUID string; used as `source_job_id`
    text              str; job title
    hostedUrl         str; public posting URL
    categories        {location, allLocations, team, commitment, ...}
    description       str; HTML intro / company blurb
    lists             list of {text, content}; content is HTML list items
    additional        str; HTML closing blurb
    createdAt         int; Unix epoch milliseconds
    workplaceType     str; "remote" | "hybrid" | "onsite" | "unspecified" (optional)
    salaryRange       {min, max, currency, interval}; optional, already in whole units

An unknown site returns 404 `{"ok": false, "error": "Document not found"}`.
"""

from __future__ import annotations

from datetime import UTC, datetime

from pydantic import BaseModel, ConfigDict, ValidationError

from talent_radar.db.models import RemoteType
from talent_radar.sources.base import JobPosting, RawJob
from talent_radar.sources.http import HttpClient, HttpError
from talent_radar.sources.text import html_to_text, normalize_location

POSTINGS_API_URL = "https://api.lever.co/v0/postings/{site}"
SALARY_CURRENCY = "USD"
ANNUAL_INTERVAL = "per-year-salary"

_WORKPLACE_TYPES = {
    "remote": RemoteType.REMOTE,
    "hybrid": RemoteType.HYBRID,
    "onsite": RemoteType.ONSITE,
    "on-site": RemoteType.ONSITE,
}


class _Categories(BaseModel):
    model_config = ConfigDict(extra="ignore")

    location: str | None = None
    allLocations: list[str] | None = None


class _ListSection(BaseModel):
    model_config = ConfigDict(extra="ignore")

    text: str | None = None
    content: str | None = None


class _SalaryRange(BaseModel):
    model_config = ConfigDict(extra="ignore")

    min: int | None = None
    max: int | None = None
    currency: str | None = None
    interval: str | None = None


class _LeverPosting(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str
    text: str
    hostedUrl: str
    categories: _Categories | None = None
    description: str | None = None
    lists: list[_ListSection] | None = None
    additional: str | None = None
    createdAt: int | None = None
    workplaceType: str | None = None
    salaryRange: _SalaryRange | None = None


class LeverAdapter:
    """Fetches and normalizes one company's Lever postings."""

    name = "lever"

    def __init__(self, site: str, company_name: str, http: HttpClient) -> None:
        self.site = site
        self.company_name = company_name
        self._http = http

    def fetch(self) -> list[RawJob]:
        url = POSTINGS_API_URL.format(site=self.site)
        response = self._http.get(url, params={"mode": "json"})
        if response.status_code != 200:
            raise HttpError(
                f"Lever site '{self.site}' returned HTTP {response.status_code}",
                status_code=response.status_code,
            )
        try:
            postings = response.json()
        except ValueError as error:
            raise HttpError(
                f"Lever site '{self.site}' returned an unexpected body",
                status_code=response.status_code,
            ) from error
        if not isinstance(postings, list):
            raise HttpError(
                f"Lever site '{self.site}' returned a non-list body",
                status_code=response.status_code,
            )
        raws = []
        for posting in postings:
            try:
                source_job_id = str(posting["id"])
            except (KeyError, TypeError) as error:
                raise HttpError(
                    f"Lever site '{self.site}' returned a posting without an id",
                    status_code=response.status_code,
                ) from error
            raws.append(RawJob(source=self.name, source_job_id=source_job_id, payload=posting))
        return raws

    def normalize(self, raw: RawJob) -> JobPosting:
        try:
            posting = _LeverPosting.model_validate(raw.payload)
        except ValidationError as error:
            raise ValueError(
                f"Lever posting {raw.source_job_id} on '{self.site}' is malformed: {error}"
            ) from error

        location = normalize_location(_location_text(posting.categories))
        salary_min, salary_max = _usd_annual_salary(posting.salaryRange)
        return JobPosting(
            source=self.name,
            source_job_id=posting.id,
            company_name=self.company_name,
            title=posting.text.strip(),
            url=posting.hostedUrl,
            location=location.location,
            remote_type=_remote_type(posting.workplaceType, location.remote_type),
            description_text=_description_text(posting),
            posted_at=_posted_at(posting.createdAt),
            salary_min=salary_min,
            salary_max=salary_max,
        )


def _location_text(categories: _Categories | None) -> str | None:
    if categories is None:
        return None
    if categories.allLocations:
        return " | ".join(part for part in categories.allLocations if part)
    return categories.location


def _remote_type(workplace_type: str | None, fallback: RemoteType) -> RemoteType:
    if not workplace_type:
        return fallback
    return _WORKPLACE_TYPES.get(workplace_type.strip().lower(), fallback)


def _description_text(posting: _LeverPosting) -> str:
    parts: list[str] = []
    if posting.description:
        parts.append(posting.description)
    for section in posting.lists or []:
        if section.text:
            parts.append(section.text)
        if section.content:
            parts.append(section.content)
    if posting.additional:
        parts.append(posting.additional)
    return html_to_text("\n".join(parts))


def _posted_at(created_at_ms: int | None) -> datetime | None:
    if created_at_ms is None:
        return None
    return datetime.fromtimestamp(created_at_ms / 1000, tz=UTC)


def _usd_annual_salary(salary: _SalaryRange | None) -> tuple[int | None, int | None]:
    """Whole-dollar annual USD bounds.

    `jobs` has no currency or pay-interval column, so non-USD and non-annual
    ranges (hourly, biweekly) are dropped rather than stored as annual dollars.
    """
    if salary is None:
        return None, None
    if salary.currency != SALARY_CURRENCY or salary.interval != ANNUAL_INTERVAL:
        return None, None
    return salary.min, salary.max
