"""Check candidates' job boards for roles that match my title and location rules.

Writes only to `discovery_candidates` and `runs`. Nothing joins the watchlist here, no jobs are
stored and no LLM is called.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urldefrag, urljoin, urlsplit

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from talent_radar.db.models import CandidateStatus, Company, DiscoveryCandidate, Run, RunKind
from talent_radar.discover.candidates import website_domain
from talent_radar.pipeline.filters import BOARD_RULES, apply_rules
from talent_radar.pipeline.ingest import default_adapter_factory
from talent_radar.profile import ExperienceBank
from talent_radar.sources.base import JobPosting, SourceAdapter
from talent_radar.sources.detect_ats import (
    BoardRef,
    candidates_from_html,
    candidates_from_url,
    fetch_page,
    links_from_html,
)
from talent_radar.sources.greenhouse import GreenhouseAdapter
from talent_radar.sources.http import HttpClient, HttpError

logger = logging.getLogger(__name__)

DEFAULT_LIMIT = 200
DEFAULT_RECHECK_DAYS = 30
MAX_SAVED_ROLES = 5
MAX_CAREERS_PAGES = 2

_CLOSED_STATUSES = (CandidateStatus.PROMOTED, CandidateStatus.REJECTED)
_GUESS_ORDER = ("ashby", "greenhouse", "lever")
_MAX_ERROR_LENGTH = 300

_CAREERS_LINK = re.compile(
    r"\b(careers?|jobs?|join-?us|join-our-team|hiring|open-(roles|positions)|work-(with|for|at))\b",
    re.IGNORECASE,
)
_ASSET = re.compile(r"\.(js|css|png|jpe?g|svg|webp|ico|woff2?|pdf|xml|json)$", re.IGNORECASE)
# Endings such as .co.uk and .com.br, where the company's name is one label further left.
_SECOND_LEVEL = {"ac", "co", "com", "net", "org"}
# Sites that host other companies' pages, so their own name says nothing about the candidate.
_SHARED_HOSTS = {"apple", "github", "google", "notion", "ycombinator"}


@dataclass(frozen=True)
class ProbeFilters:
    """Which candidates to check. None or False means don't filter on it."""

    source: str | None = None
    max_team_size: int | None = None
    location: str | None = None
    hiring_only: bool = False


@dataclass
class ProbeResult:
    chosen: int = 0
    checked: int = 0
    with_matches: int = 0
    no_matches: int = 0
    unsupported: int = 0
    failed: int = 0
    guessed: int = 0  # of those checked, how many boards were found by name only
    unknown_team_size: int = 0  # left out because the value isn't known
    unknown_location: int = 0
    unknown_hiring: int = 0
    waiting: int = 0  # due and wanted, but over the limit
    interrupted: bool = False
    errors: list[dict[str, Any]] = field(default_factory=list)
    run_id: int | None = None

    def counts(self) -> dict[str, Any]:
        skip = {"errors", "run_id"}
        return {name: value for name, value in vars(self).items() if name not in skip}


@dataclass(frozen=True)
class Board:
    """A job board that answered, with the postings that pass the title and location rules."""

    ref: BoardRef
    matches: list[JobPosting]
    size: int
    guessed: bool = False


# --- Choosing candidates ---


def choose_candidates(
    session: Session,
    filters: ProbeFilters,
    result: ProbeResult,
    *,
    limit: int,
    recheck_days: int,
    now: datetime,
) -> list[int]:
    """IDs to check: never checked first, then failed checks, then the longest unchecked."""
    query = select(DiscoveryCandidate).where(
        DiscoveryCandidate.status.not_in(_CLOSED_STATUSES),
        or_(
            DiscoveryCandidate.last_probed_at.is_(None),
            DiscoveryCandidate.last_probed_at <= now - timedelta(days=recheck_days),
            DiscoveryCandidate.probe_error.is_not(None),
        ),
    )
    if filters.source is not None:
        query = query.where(DiscoveryCandidate.raw_metadata.has_key(str(filters.source)))
    wanted = [row for row in session.scalars(query) if _is_wanted(row, filters, result)]

    def turn(row: DiscoveryCandidate) -> tuple[int, float, int]:
        group = 0 if row.last_probed_at is None else 2
        if row.probe_error is not None:
            group = 1
        checked = row.last_probed_at.timestamp() if row.last_probed_at else 0.0
        return group, checked, row.id

    wanted.sort(key=turn)
    result.waiting = max(0, len(wanted) - limit)
    return [row.id for row in wanted[:limit]]


def _is_wanted(row: DiscoveryCandidate, filters: ProbeFilters, result: ProbeResult) -> bool:
    """Apply the filters. Counts a candidate as unknown only if nothing known rules it out."""
    unknown = None
    if filters.hiring_only:
        if row.is_hiring is None:
            unknown = "unknown_hiring"
        elif not row.is_hiring:
            return False
    if filters.location is not None:
        if not row.locations:
            unknown = "unknown_location"
        elif not any(filters.location.lower() in place.lower() for place in row.locations):
            return False
    if filters.max_team_size is not None:
        if row.team_size is None:
            unknown = "unknown_team_size"
        elif row.team_size > filters.max_team_size:
            return False
    if unknown:
        setattr(result, unknown, getattr(result, unknown) + 1)
        return False
    return True


# --- Finding a board ---


def find_board(row: DiscoveryCandidate, http: HttpClient, bank: ExperienceBank) -> Board | None:
    """The candidate's job board, or None if it has no supported one.

    Tries the known board, links on the website, links on the careers page, then the company's
    name. Raises `HttpError` if a site or board can't be reached, since the answer is then unknown.
    """
    # A guessed board isn't treated as known, so a real link found later replaces a wrong guess.
    if row.ats_type and row.ats_slug and not row.board_guessed:
        board = _best_board([BoardRef(row.ats_type, row.ats_slug)], row.name, http, bank)
        if board:
            return board

    if row.website:
        board = _board_from_website(row.website, row.name, http, bank)
        if board:
            return board

    guesses = [BoardRef(ats, slug) for slug in _name_slugs(row) for ats in _GUESS_ORDER]
    return _best_board(guesses, row.name, http, bank, guessed=True)


def _board_from_website(
    website: str, name: str, http: HttpClient, bank: ExperienceBank
) -> Board | None:
    url = website if "://" in website else f"https://{website}"
    page = fetch_page(url, http)
    home = str(page.url)
    refs = [*candidates_from_url(url), *candidates_from_url(home)]
    if page.status_code == 200:
        refs += candidates_from_html(page.text, base_url=home)
    board = _best_board(refs, name, http, bank)
    if board or page.status_code != 200:
        return board

    for link in careers_links(page.text, home):
        careers = fetch_page(link, http)
        final = str(careers.url)
        refs = candidates_from_url(final)
        if careers.status_code == 200:
            refs += candidates_from_html(careers.text, base_url=final)
        board = _best_board(refs, name, http, bank)
        if board:
            return board
    return None


def careers_links(html: str, home: str) -> list[str]:
    """Up to two careers pages on the company's own site, or the usual addresses if none."""
    domain = website_domain(home)
    if domain is None:
        return []
    found = {}
    for raw in links_from_html(html, base_url=home):
        link = urldefrag(raw).url
        parts = urlsplit(link)
        host = website_domain(link) or ""
        own = host == domain or host.endswith(f".{domain}")
        # Only the part after the company's own name counts, or jobs.example would always match.
        place = f"{host.removesuffix(domain)}{parts.path}"
        if (
            parts.scheme in ("http", "https")
            and own
            and link.rstrip("/") != urldefrag(home).url.rstrip("/")
            and _CAREERS_LINK.search(place)
            and not _ASSET.search(parts.path)
        ):
            found.setdefault(link.rstrip("/"), link)
    # The shortest address is the careers page itself, not a single role or a blog post.
    links = sorted(found.values(), key=len)[:MAX_CAREERS_PAGES]
    return links or [urljoin(home, "/careers"), urljoin(home, "/jobs")]


def _name_slugs(row: DiscoveryCandidate) -> list[str]:
    """Names the board might have: YC's own short name, then the one in the website address."""
    slugs = [row.raw_metadata.get("yc", {}).get("slug")]
    labels = (row.website_domain or "").split(".")
    if len(labels) > 2 and labels[-2] in _SECOND_LEVEL:
        labels.pop()
    if len(labels) >= 2 and labels[-2] not in _SHARED_HOSTS:
        slugs.append(labels[-2])
    return list(
        dict.fromkeys(s for s in slugs if isinstance(s, str) and re.fullmatch(r"[\w-]+", s))
    )


def _best_board(
    refs: list[BoardRef],
    name: str,
    http: HttpClient,
    bank: ExperienceBank,
    *,
    guessed: bool = False,
) -> Board | None:
    """Read each board and keep the one with the most matches, then the most postings.

    One that can't be reached only matters if no other answers.
    """
    boards = []
    unreachable: HttpError | None = None
    for ref in dict.fromkeys(refs):
        try:
            board = _read_board(ref, name, http, bank, guessed=guessed)
        except HttpError as error:
            unreachable = error
            continue
        if board:
            boards.append(board)
    if unreachable and not boards:
        raise unreachable
    return max(boards, key=lambda board: (len(board.matches), board.size), default=None)


def _read_board(
    ref: BoardRef, name: str, http: HttpClient, bank: ExperienceBank, *, guessed: bool
) -> Board | None:
    """Fetch a board and apply the title and location rules. None if the board doesn't exist."""
    adapter = _adapter(ref, name, http)
    try:
        raws = adapter.fetch()
    except HttpError as error:
        if error.status_code == 404:
            return None
        raise
    matches = []
    for raw in raws:
        try:
            posting = adapter.normalize(raw)
        except ValueError as error:
            logger.warning("Skipping a malformed job on %s: %s", ref, error)
            continue
        if apply_rules(posting, bank, BOARD_RULES).passed:
            matches.append(posting)
    return Board(ref=ref, matches=matches, size=len(raws), guessed=guessed)


def _adapter(ref: BoardRef, name: str, http: HttpClient) -> SourceAdapter:
    if ref.ats_type == "greenhouse":  # the only one that can leave descriptions out
        return GreenhouseAdapter(ref.ats_slug, name, http, with_content=False)
    company = Company(name=name, ats_type=ref.ats_type, ats_slug=ref.ats_slug)
    return default_adapter_factory(company, http)


# --- Running ---


def run_probe(
    session: Session,
    http: HttpClient,
    bank: ExperienceBank,
    filters: ProbeFilters,
    *,
    limit: int = DEFAULT_LIMIT,
    recheck_days: int = DEFAULT_RECHECK_DAYS,
    now: datetime | None = None,
    on_progress: Callable[[int, int, str], None] | None = None,
) -> ProbeResult:
    """Check candidates one at a time, committing after each. Ctrl+C keeps what is done."""
    result = ProbeResult()
    run = Run(kind=RunKind.DISCOVER, counts={}, errors=[])
    session.add(run)
    ids = choose_candidates(
        session,
        filters,
        result,
        limit=limit,
        recheck_days=recheck_days,
        now=now or datetime.now(UTC),
    )
    result.chosen = len(ids)
    session.commit()
    result.run_id = run.id

    try:
        for done, candidate_id in enumerate(ids, start=1):
            outcome = _probe_one(session, http, bank, candidate_id, result, now)
            run.counts, run.errors = result.counts(), list(result.errors)
            session.commit()
            if on_progress:
                on_progress(done, len(ids), outcome)
    except KeyboardInterrupt:
        session.rollback()
        result.interrupted = True
    run.finished_at = datetime.now(UTC)
    run.counts, run.errors = result.counts(), list(result.errors)
    session.commit()
    return result


def _probe_one(
    session: Session,
    http: HttpClient,
    bank: ExperienceBank,
    candidate_id: int,
    result: ProbeResult,
    now: datetime | None,
) -> str:
    row = session.get_one(DiscoveryCandidate, candidate_id)
    session.commit()  # don't hold a transaction open during the requests

    board, problem = None, None
    try:
        board = find_board(row, http, bank)
    except Exception as error:  # one broken site must not stop the batch
        problem = f"{type(error).__name__}: {error}"[:_MAX_ERROR_LENGTH].replace("\x00", "")
        logger.warning("Probe failed for %s: %s", row.name, problem)

    # A batch takes a while, and I may have added or dismissed the company in the meantime.
    session.refresh(row, with_for_update=True)
    if row.status in _CLOSED_STATUSES:
        return f"{row.name}: skipped, already {row.status}"

    if problem is not None:
        row.probe_error = problem
        result.failed += 1
        result.errors.append({"company": row.name, "website": row.website, "error": problem})
        return f"{row.name}: failed, {problem}"

    row.probe_error = None
    row.last_probed_at = now or datetime.now(UTC)
    result.checked += 1
    if board is None:
        row.status = CandidateStatus.UNSUPPORTED_ATS
        row.match_count, row.matching_roles = 0, []
        if row.board_guessed:
            row.ats_type = row.ats_slug = None
            row.board_guessed = False
        result.unsupported += 1
        return f"{row.name}: no supported board"

    row.status = CandidateStatus.PROBED
    row.ats_type, row.ats_slug = board.ref.ats_type, board.ref.ats_slug
    row.board_guessed = board.guessed
    row.match_count = len(board.matches)
    row.matching_roles = [
        {"title": job.title, "location": job.location, "url": job.url}
        for job in board.matches[:MAX_SAVED_ROLES]
    ]
    result.guessed += board.guessed
    if board.matches:
        result.with_matches += 1
    else:
        result.no_matches += 1
    guess = ", guessed" if board.guessed else ""
    return f"{row.name}: {row.match_count} matching ({row.ats_type}/{row.ats_slug}{guess})"


def format_probe_summary(result: ProbeResult) -> str:
    rows = [
        ("checked", result.checked),
        ("with matches", result.with_matches),
        ("no matches", result.no_matches),
        ("no supported board", result.unsupported),
        ("failed", result.failed),
        ("board guessed", result.guessed),
    ]
    extras = [
        ("unknown team size", result.unknown_team_size),
        ("unknown location", result.unknown_location),
        ("unknown if hiring", result.unknown_hiring),
        ("over the limit", result.waiting),
    ]
    lines = ["probe summary", *(f"  {label:<18} {count:,}" for label, count in rows)]
    if any(count for _, count in extras):
        lines.append("left out")
        lines += [f"  {label:<18} {count:,}" for label, count in extras if count]
    if result.interrupted:
        lines.append("Stopped early. Run it again to continue.")
    return "\n".join(lines)
