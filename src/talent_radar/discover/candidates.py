"""Load companies from downloaded directory files into `discovery_candidates`.

Reads local files only. Candidates aren't polled or scored, and nothing here touches
`companies` or `jobs`.

The YC file is the yc-oss dump: a JSON list with one object per company, closed ones included.
Closed companies often have no website any more, so a company is recognised by its YC `id`
first and by its website second.
"""

import json
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from talent_radar.config import ConfigError, Settings
from talent_radar.db.models import CandidateStatus, DiscoveryCandidate

_MAX_INT = 2**31 - 1  # the largest number the database column can hold


class DiscoverySource(StrEnum):
    YC = "yc"


@dataclass(frozen=True)
class CandidateRecord:
    """One company as a source lists it. None means the source doesn't say."""

    name: str
    raw: dict[str, Any]
    source_id: int | str | None = None  # the source's own ID, found in `raw["id"]`
    website: str | None = None
    careers_url: str | None = None
    ats_type: str | None = None
    ats_slug: str | None = None
    team_size: int | None = None
    locations: list[str] | None = None
    is_hiring: bool | None = None
    closed_as: str | None = None  # why the source no longer counts it as open, e.g. "Acquired"


@dataclass
class CandidateResult:
    added: int = 0
    updated: int = 0
    unchanged: int = 0
    retired: int = 0
    skipped: int = 0  # no website and no job board
    repeated: int = 0  # a second entry for a company already handled in this file


class _YcCompany(BaseModel):
    """The fields we use from one entry. The whole entry is kept as raw metadata."""

    id: int
    name: str = Field(min_length=1)
    status: str = Field(min_length=1)
    website: str | None = None
    team_size: int | None = Field(default=None, le=_MAX_INT)
    all_locations: str | None = None
    isHiring: bool | None = None


def website_domain(url: str | None) -> str | None:
    """The website's host in lower case without `www.`, or None if there isn't a usable one."""
    text = (url or "").strip()
    try:
        host = urlsplit(text if "//" in text else f"//{text}").hostname or ""
    except ValueError:
        return None
    host = host.rstrip(".").removeprefix("www.")
    return host if "." in host else None


def load_yc(path: Path) -> list[CandidateRecord]:
    """Read and validate the whole YC dump. Raises `ConfigError` if any of it is unusable."""
    try:
        entries = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ConfigError(
            f"YC file not found: {path}\nREADME.md (Company discovery) says how to download it."
        ) from None
    except (OSError, ValueError) as error:  # ValueError covers bad JSON and bad UTF-8
        raise ConfigError(f"{path.name}: can't be read as JSON: {error}") from None
    if not isinstance(entries, list) or not entries:
        raise ConfigError(f"{path.name}: expected a list of companies")

    records = []
    for index, entry in enumerate(entries, start=1):
        try:
            company = _YcCompany.model_validate(entry)
        except ValidationError as error:
            name = entry.get("name") if isinstance(entry, dict) else None
            details = "; ".join(
                f"{'.'.join(str(part) for part in e['loc']) or 'entry'}: {e['msg']}"
                for e in error.errors()
            )
            raise ConfigError(f"{path.name}: entry {index} ({name or '?'}): {details}") from None
        size = company.team_size
        locations = [part.strip() for part in (company.all_locations or "").split(";")]
        records.append(
            CandidateRecord(
                name=company.name,
                raw=entry,
                source_id=company.id,
                website=company.website if website_domain(company.website) else None,
                team_size=size if size and size > 0 else None,  # 0 or less means unknown
                locations=[place for place in locations if place] or None,
                is_hiring=company.isHiring,
                closed_as=None if company.status == "Active" else company.status,
            )
        )
    return records


_LOADERS: dict[DiscoverySource, tuple[str, Callable[[Path], list[CandidateRecord]]]] = {
    DiscoverySource.YC: ("yc.json", load_yc),
}


def load_source(source: DiscoverySource, settings: Settings) -> list[CandidateRecord]:
    filename, load = _LOADERS[source]
    return load(settings.discovery_sources_dir / filename)


class _Index:
    """Finds the stored candidate for a record."""

    def __init__(self, rows: Iterable[DiscoveryCandidate], source: str) -> None:
        self._source = source
        self._by_id: dict[int | str, DiscoveryCandidate] = {}
        self._by_domain: dict[str, DiscoveryCandidate] = {}
        self._by_board: dict[tuple[str, str], DiscoveryCandidate] = {}
        for row in rows:
            self.add(row)

    def add(self, row: DiscoveryCandidate) -> None:
        source_id = row.raw_metadata.get(self._source, {}).get("id")
        if source_id is not None:
            self._by_id[source_id] = row
        if row.website_domain:
            self._by_domain[row.website_domain] = row
        if row.ats_type and row.ats_slug:
            self._by_board[row.ats_type, row.ats_slug] = row

    def find(self, record: CandidateRecord) -> DiscoveryCandidate | None:
        if record.source_id is not None and record.source_id in self._by_id:
            return self._by_id[record.source_id]
        domain = website_domain(record.website)
        if domain and domain in self._by_domain:
            return self._by_domain[domain]
        if record.ats_type and record.ats_slug:
            row = self._by_board.get((record.ats_type, record.ats_slug))
            # Two different websites are two companies, even if they share a board.
            if row and not (domain and row.website_domain):
                return row
        return None

    def domain_is_free(self, domain: str) -> bool:
        return domain not in self._by_domain

    def move_domain(self, row: DiscoveryCandidate, old: str | None) -> None:
        if old:
            self._by_domain.pop(old, None)
        self.add(row)


def refresh_candidates(
    session: Session, source: str, records: list[CandidateRecord], *, today: date | None = None
) -> CandidateResult:
    """Add, update and retire candidates from one source's full list."""
    today = today or date.today()
    result = CandidateResult()
    index = _Index(
        session.scalars(select(DiscoveryCandidate).order_by(DiscoveryCandidate.id)), source
    )
    handled: set[DiscoveryCandidate] = set()

    for record in records:
        if record.closed_as:
            continue
        row = index.find(record)
        if row is None:
            if not website_domain(record.website) and not (record.ats_type and record.ats_slug):
                result.skipped += 1
                continue
            row = _new_candidate(source, record)
            session.add(row)
            index.add(row)
            result.added += 1
        elif row in handled:
            result.repeated += 1
            continue
        elif _update(session, index, row, source, record):
            result.updated += 1
        else:
            result.unchanged += 1
        handled.add(row)

    # After the open companies, so a closed one can't retire an open one on the same website.
    for record in records:
        if not record.closed_as:
            continue
        row = index.find(record)
        if row is None or row in handled:
            continue
        handled.add(row)
        if row.status in (CandidateStatus.PROMOTED, CandidateStatus.REJECTED):
            continue
        note = f"Retired {today.isoformat()}: {source} lists it as {record.closed_as}."
        row.status = CandidateStatus.REJECTED
        row.notes = f"{row.notes}\n{note}" if row.notes else note
        result.retired += 1

    session.flush()
    return result


def _new_candidate(source: str, record: CandidateRecord) -> DiscoveryCandidate:
    return DiscoveryCandidate(
        name=record.name,
        website=record.website,
        website_domain=website_domain(record.website),
        careers_url=record.careers_url,
        ats_type=record.ats_type,
        ats_slug=record.ats_slug,
        discovered_via=source,
        team_size=record.team_size,
        locations=record.locations,
        is_hiring=record.is_hiring,
        raw_metadata={source: record.raw},
        status=CandidateStatus.NEW,
    )


def _update(
    session: Session,
    index: _Index,
    row: DiscoveryCandidate,
    source: str,
    record: CandidateRecord,
) -> bool:
    """Apply a record to its stored row and say whether anything changed.

    The source that found a company keeps its facts current. Any other source only fills gaps.
    """
    owner = row.discovered_via == source
    values: dict[str, Any] = {"raw_metadata": {**row.raw_metadata, source: record.raw}}
    for field in ("name", "team_size", "locations", "is_hiring"):
        if owner or getattr(row, field) is None:
            values[field] = getattr(record, field)
    # A probe may have found the board, so a source never replaces or clears it.
    if row.careers_url is None:
        values["careers_url"] = record.careers_url
    if row.ats_type is None and row.ats_slug is None:
        values.update(ats_type=record.ats_type, ats_slug=record.ats_slug)

    old_domain, domain = row.website_domain, website_domain(record.website)
    if domain == old_domain:
        if owner and domain:
            values["website"] = record.website
    elif domain and (owner or old_domain is None) and index.domain_is_free(domain):
        values.update(website=record.website, website_domain=domain)

    changed = {field: value for field, value in values.items() if getattr(row, field) != value}
    for field, value in changed.items():
        setattr(row, field, value)
    if "website_domain" in changed:
        index.move_domain(row, old_domain)
        session.flush()  # frees the old domain before another company is inserted with it
    return bool(changed)


def format_candidate_summary(source: str, result: CandidateResult) -> str:
    rows = [
        ("added", result.added),
        ("updated", result.updated),
        ("unchanged", result.unchanged),
        ("retired", result.retired),
        ("skipped", result.skipped),
        ("repeated", result.repeated),
    ]
    hints = {"skipped": "  (no website)", "repeated": "  (same company listed twice)"}
    lines = [f"{source} candidates"]
    for label, count in rows:
        lines.append(f"  {label:<18} {count:,}{hints.get(label, '') if count else ''}")
    return "\n".join(lines)
