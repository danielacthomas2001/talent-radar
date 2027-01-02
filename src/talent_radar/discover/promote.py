"""Put a discovery candidate on the watchlist, or turn it down.

The Companies page (S16.7) calls these. No network or LLM calls, and the caller commits.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from talent_radar.db.models import CandidateStatus, Company, DiscoveryCandidate, PollTier
from talent_radar.pipeline.filters import location_mentions
from talent_radar.sources.detect_ats import board_url

SMALL_TEAM_MAX = 50
FOCUS_LOCATION = "New York"
SMALL_LOCAL_PRIORITY = 150  # between ordinary seed companies (100) and my favorites (200)
OTHER_PRIORITY = 50


class PromotionError(Exception):
    """The candidate can't be added or turned down. The message is written for me to read."""


@dataclass(frozen=True)
class Promotion:
    company: Company
    added: bool  # False if the company was already on the watchlist


def promote_candidate(
    session: Session, candidate_id: int, *, board_confirmed: bool = False
) -> Promotion:
    """Add a candidate to the watchlist. Doing it again changes nothing.

    `board_confirmed` means I checked that a guessed board belongs to this company.
    """
    row = _lock_candidate(session, candidate_id)
    company = _company_with_board(session, row)
    if row.status == CandidateStatus.PROMOTED:
        if company is None:
            raise PromotionError(f"{row.name} was added before but is no longer on the watchlist")
        return Promotion(company, added=False)

    _check_can_promote(row, board_confirmed=board_confirmed)
    added = company is None
    if company is None:
        company = Company(
            name=row.name,
            ats_type=row.ats_type,
            ats_slug=row.ats_slug,
            careers_url=row.careers_url or board_url(row.ats_type, row.ats_slug),
            pinned=False,
            discovered_via=row.discovered_via,
            team_size=row.team_size,
            priority=promotion_priority(row),
            poll_tier=PollTier.HOT,
        )
        session.add(company)
    elif company.team_size is None:
        company.team_size = row.team_size
    row.status = CandidateStatus.PROMOTED
    session.flush()
    return Promotion(company, added=added)


def reject_candidate(session: Session, candidate_id: int) -> DiscoveryCandidate:
    """Turn a candidate down for good. Doing it again changes nothing."""
    row = _lock_candidate(session, candidate_id)
    if row.status == CandidateStatus.PROMOTED:
        raise PromotionError(f"{row.name} is already on the watchlist, so it can't be turned down")
    row.status = CandidateStatus.REJECTED
    session.flush()
    return row


def promotion_priority(row: DiscoveryCandidate) -> int:
    """Small companies in New York, or with a saved matching role there, come first."""
    if row.team_size is None or row.team_size > SMALL_TEAM_MAX:
        return OTHER_PRIORITY
    places = [*(row.locations or []), *(role.get("location") for role in row.matching_roles or [])]
    if any(place and location_mentions(place, FOCUS_LOCATION) for place in places):
        return SMALL_LOCAL_PRIORITY
    return OTHER_PRIORITY


def _lock_candidate(session: Session, candidate_id: int) -> DiscoveryCandidate:
    """Read the stored row and lock it, since a probe may be running at the same time."""
    row = session.get(
        DiscoveryCandidate, candidate_id, with_for_update=True, populate_existing=True
    )
    if row is None:
        raise PromotionError(f"There is no candidate #{candidate_id}")
    return row


def _company_with_board(session: Session, row: DiscoveryCandidate) -> Company | None:
    """The watchlist company with this board. Ignores case: a guess is `valon`, the seed `Valon`."""
    if not row.ats_type or not row.ats_slug:
        return None
    return session.scalars(
        select(Company)
        .where(
            Company.ats_type == row.ats_type,
            func.lower(Company.ats_slug) == row.ats_slug.lower(),
        )
        .order_by((Company.ats_slug == row.ats_slug).desc(), Company.id)
    ).first()


def _check_can_promote(row: DiscoveryCandidate, *, board_confirmed: bool) -> None:
    if row.status == CandidateStatus.REJECTED:
        raise PromotionError(f"{row.name} was turned down, so it can't be added")
    if row.status == CandidateStatus.NEW:
        raise PromotionError(f"{row.name}'s job board hasn't been checked yet")
    if row.status == CandidateStatus.UNSUPPORTED_ATS or not row.ats_type or not row.ats_slug:
        raise PromotionError(f"{row.name} has no job board I can read")
    if not row.match_count:
        raise PromotionError(f"{row.name} has no matching roles")
    if row.board_guessed and not board_confirmed:
        raise PromotionError(
            f"{row.name}'s job board was guessed from its name. Confirm it's the right company: "
            f"{board_url(row.ats_type, row.ats_slug)}"
        )
