"""Shared models and protocol for every job source adapter.

Adapters fetch opaque `RawJob` payloads from a board or feed, then `normalize`
them into `JobPosting` records that ingest (S2.5) upserts into the database.
"""

from datetime import datetime
from typing import Any, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

from talent_radar.db.models import RemoteType


class RawJob(BaseModel):
    """One posting as returned by a source, before field mapping."""

    model_config = ConfigDict(extra="forbid")

    source: str = Field(min_length=1)
    source_job_id: str = Field(min_length=1)
    payload: Any


class JobPosting(BaseModel):
    """Normalized posting ready for dedupe keys and DB upsert."""

    model_config = ConfigDict(extra="forbid")

    source: str = Field(min_length=1)
    source_job_id: str = Field(min_length=1)
    company_name: str = Field(min_length=1)
    title: str = Field(min_length=1)
    url: str = Field(min_length=1)
    location: str | None = None
    remote_type: RemoteType = RemoteType.UNKNOWN
    description_text: str = ""
    posted_at: datetime | None = None
    salary_min: int | None = None
    salary_max: int | None = None


@runtime_checkable
class SourceAdapter(Protocol):
    """Common interface every job source implements."""

    name: str

    def fetch(self) -> list[RawJob]:
        """Download raw postings from the source."""
        ...

    def normalize(self, raw: RawJob) -> JobPosting:
        """Map one raw posting into the shared normalized shape."""
        ...
