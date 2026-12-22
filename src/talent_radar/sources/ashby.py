"""Ashby public job board adapter.

Endpoint (verified 2026-12-19, no auth):
    GET https://api.ashbyhq.com/posting-api/job-board/{board}
        ?includeCompensation=true   include the `compensation` object

Response: `{"jobs": [...], "apiVersion": 1}`. Fields used per job:
    id                      UUID string; used as `source_job_id`
    title                   str
    jobUrl                  str; public posting URL
    location                str; primary location
    secondaryLocations      list of {location, address}; optional extra locations
    descriptionHtml         str; HTML description
    publishedAt             ISO-8601 with offset
    workplaceType           str; "Remote" | "Hybrid" | "OnSite" (optional)
    isListed                bool; unlisted jobs are skipped
    compensation            optional, present only with includeCompensation=true:
        compensationTiers[].components[] with
            compensationType  "Salary" | "EquityCashValue" | "Bonus" | ...
            interval          "1 YEAR" | "1 MONTH" | "1 HOUR" | "NONE"
            currencyCode      "USD" | "GBP" | ...
            minValue, maxValue  number or null; fractional for hourly pay (62.98)
                                and equity percentages (0.1)

An unknown board returns 404 with the plain-text body `Not Found`.
"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, ValidationError

from talent_radar.db.models import RemoteType
from talent_radar.sources.base import JobPosting, RawJob
from talent_radar.sources.http import HttpClient, HttpError
from talent_radar.sources.text import html_to_text, normalize_location

BOARD_API_URL = "https://api.ashbyhq.com/posting-api/job-board/{board}"
SALARY_CURRENCY = "USD"
ANNUAL_INTERVAL = "1 YEAR"
SALARY_TYPE = "Salary"

_WORKPLACE_TYPES = {
    "remote": RemoteType.REMOTE,
    "hybrid": RemoteType.HYBRID,
    "onsite": RemoteType.ONSITE,
    "on-site": RemoteType.ONSITE,
}


class _SecondaryLocation(BaseModel):
    model_config = ConfigDict(extra="ignore")

    location: str | None = None


class _CompensationComponent(BaseModel):
    model_config = ConfigDict(extra="ignore")

    compensationType: str | None = None
    interval: str | None = None
    currencyCode: str | None = None
    minValue: float | None = None
    maxValue: float | None = None


class _CompensationTier(BaseModel):
    model_config = ConfigDict(extra="ignore")

    components: list[_CompensationComponent] | None = None


class _Compensation(BaseModel):
    model_config = ConfigDict(extra="ignore")

    compensationTiers: list[_CompensationTier] | None = None


class _AshbyJob(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str
    title: str
    jobUrl: str
    location: str | None = None
    secondaryLocations: list[_SecondaryLocation] | None = None
    descriptionHtml: str | None = None
    publishedAt: datetime | None = None
    workplaceType: str | None = None
    isListed: bool | None = None
    compensation: _Compensation | None = None


class AshbyAdapter:
    """Fetches and normalizes one company's Ashby job board."""

    name = "ashby"

    def __init__(self, board: str, company_name: str, http: HttpClient) -> None:
        self.board = board
        self.company_name = company_name
        self._http = http

    def fetch(self) -> list[RawJob]:
        url = BOARD_API_URL.format(board=self.board)
        response = self._http.get(url, params={"includeCompensation": "true"})
        if response.status_code != 200:
            raise HttpError(
                f"Ashby board '{self.board}' returned HTTP {response.status_code}",
                status_code=response.status_code,
            )
        try:
            jobs = response.json()["jobs"]
        except (ValueError, KeyError, TypeError) as error:
            raise HttpError(
                f"Ashby board '{self.board}' returned an unexpected body",
                status_code=response.status_code,
            ) from error
        if not isinstance(jobs, list):
            raise HttpError(
                f"Ashby board '{self.board}' returned a non-list 'jobs'",
                status_code=response.status_code,
            )

        raws = []
        for job in jobs:
            if isinstance(job, dict) and job.get("isListed") is False:
                continue
            try:
                source_job_id = str(job["id"])
            except (KeyError, TypeError) as error:
                raise HttpError(
                    f"Ashby board '{self.board}' returned a job without an id",
                    status_code=response.status_code,
                ) from error
            raws.append(RawJob(source=self.name, source_job_id=source_job_id, payload=job))
        return raws

    def normalize(self, raw: RawJob) -> JobPosting:
        try:
            job = _AshbyJob.model_validate(raw.payload)
        except ValidationError as error:
            raise ValueError(
                f"Ashby job {raw.source_job_id} on '{self.board}' is malformed: {error}"
            ) from error

        location = normalize_location(_location_text(job))
        salary_min, salary_max = _usd_annual_salary(job.compensation)
        return JobPosting(
            source=self.name,
            source_job_id=job.id,
            company_name=self.company_name,
            title=job.title.strip(),
            url=job.jobUrl,
            location=location.location,
            remote_type=_remote_type(job.workplaceType, location.remote_type),
            description_text=html_to_text(job.descriptionHtml or ""),
            posted_at=job.publishedAt,
            salary_min=salary_min,
            salary_max=salary_max,
        )


def _location_text(job: _AshbyJob) -> str | None:
    parts: list[str] = []
    if job.location:
        parts.append(job.location)
    for secondary in job.secondaryLocations or []:
        if secondary.location and secondary.location not in parts:
            parts.append(secondary.location)
    return " | ".join(parts) if parts else None


def _remote_type(workplace_type: str | None, fallback: RemoteType) -> RemoteType:
    if not workplace_type:
        return fallback
    return _WORKPLACE_TYPES.get(workplace_type.strip().lower(), fallback)


def _usd_annual_salary(compensation: _Compensation | None) -> tuple[int | None, int | None]:
    """Whole-dollar annual USD salary bounds from the first matching component.

    Equity, bonus, non-USD, and non-annual amounts are ignored. `jobs` has no
    currency or pay-interval column.
    """
    if compensation is None:
        return None, None
    for tier in compensation.compensationTiers or []:
        for component in tier.components or []:
            if (
                component.compensationType == SALARY_TYPE
                and component.currencyCode == SALARY_CURRENCY
                and component.interval == ANNUAL_INTERVAL
            ):
                return _whole_dollars(component.minValue), _whole_dollars(component.maxValue)
    return None, None


def _whole_dollars(value: float | None) -> int | None:
    return None if value is None else int(value)
