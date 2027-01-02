"""S16.3: putting candidates on the watchlist, or turning them down."""

from collections.abc import Callable
from typing import Any

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from talent_radar.db.models import CandidateStatus, Company, DiscoveryCandidate, PollTier
from talent_radar.discover.promote import (
    PromotionError,
    promote_candidate,
    promotion_priority,
    reject_candidate,
)
from talent_radar.sources.detect_ats import BoardRef, board_url, candidates_from_url

NY = ["New York City, NY, USA"]
SF = ["San Francisco, CA, USA"]


def role(location: str | None) -> dict[str, Any]:
    return {"title": "Software Engineer", "location": location, "url": "https://jobs.example/1"}


def candidate(**overrides: Any) -> DiscoveryCandidate:
    values: dict[str, Any] = {
        "name": "Acme",
        "ats_type": "ashby",
        "ats_slug": "acme",
        "discovered_via": "yc",
        "team_size": 12,
        "locations": NY,
        "raw_metadata": {},
        "status": CandidateStatus.PROBED,
        "board_guessed": False,
        "match_count": 1,
        "matching_roles": [role("New York, NY")],
    }
    return DiscoveryCandidate(**{**values, **overrides})


@pytest.fixture
def add(db_session: Session) -> Callable[..., DiscoveryCandidate]:
    def add(**overrides: Any) -> DiscoveryCandidate:
        row = candidate(**overrides)
        db_session.add(row)
        db_session.flush()
        return row

    return add


@pytest.fixture
def add_company(db_session: Session) -> Callable[..., Company]:
    def add_company(**overrides: Any) -> Company:
        values: dict[str, Any] = {
            "name": "Acme Seed",
            "ats_type": "ashby",
            "ats_slug": "acme",
            "careers_url": "https://acme.example/careers",
            "notes": "a favorite",
            "priority": 200,
        }
        company = Company(**{**values, **overrides})
        db_session.add(company)
        db_session.flush()
        return company

    return add_company


def company_count(session: Session) -> int:
    return session.scalar(select(func.count()).select_from(Company)) or 0


# --- Promoting ---


@pytest.mark.db
def test_promoting_adds_one_company(db_session: Session, add: Callable[..., Any]) -> None:
    row = add()
    before = company_count(db_session)

    promotion = promote_candidate(db_session, row.id)
    db_session.expire_all()  # so the test reads what was really stored

    company = promotion.company
    assert promotion.added
    assert company_count(db_session) == before + 1
    assert (company.name, company.ats_type, company.ats_slug) == ("Acme", "ashby", "acme")
    assert company.careers_url == "https://jobs.ashbyhq.com/acme"
    assert company.pinned is False
    assert company.discovered_via == "yc"
    assert company.team_size == 12
    assert company.priority == 150
    assert company.poll_tier == PollTier.HOT
    assert company.last_polled_at is None  # so its open roles are all scored on the first poll
    assert row.status == CandidateStatus.PROMOTED


@pytest.mark.db
def test_promoting_again_changes_nothing(db_session: Session, add: Callable[..., Any]) -> None:
    row = add(board_guessed=True)
    first = promote_candidate(db_session, row.id, board_confirmed=True)
    first.company.priority = 75
    first.company.team_size = None
    db_session.flush()
    before = company_count(db_session)

    again = promote_candidate(db_session, row.id)

    assert not again.added
    assert again.company is first.company
    assert (again.company.priority, again.company.team_size) == (75, None)
    assert company_count(db_session) == before


@pytest.mark.db
@pytest.mark.parametrize("seed_slug", ["acme", "Acme"])
@pytest.mark.parametrize(("known_size", "expected_size"), [(None, 12), (40, 40)])
def test_a_pinned_company_is_kept(
    db_session: Session,
    add: Callable[..., Any],
    add_company: Callable[..., Company],
    seed_slug: str,
    known_size: int | None,
    expected_size: int,
) -> None:
    seed = add_company(ats_slug=seed_slug, team_size=known_size)
    row = add()
    before = company_count(db_session)

    promotion = promote_candidate(db_session, row.id)
    db_session.expire_all()

    assert not promotion.added
    assert promotion.company is seed
    assert company_count(db_session) == before
    assert seed.pinned is True
    assert (seed.name, seed.ats_slug, seed.notes) == ("Acme Seed", seed_slug, "a favorite")
    assert (seed.priority, seed.discovered_via) == (200, "seed")
    assert seed.careers_url == "https://acme.example/careers"
    assert seed.team_size == expected_size
    assert row.status == CandidateStatus.PROMOTED


@pytest.mark.db
def test_an_unpinned_company_keeps_its_priority(
    db_session: Session, add: Callable[..., Any], add_company: Callable[..., Company]
) -> None:
    company = add_company(pinned=False, priority=50, discovered_via="manual")

    promote_candidate(db_session, add().id)

    assert (company.pinned, company.priority, company.discovered_via) == (False, 50, "manual")


@pytest.mark.db
def test_the_same_slug_on_another_ats_is_another_company(
    db_session: Session, add: Callable[..., Any], add_company: Callable[..., Company]
) -> None:
    seed = add_company(ats_type="lever")

    promotion = promote_candidate(db_session, add().id)

    assert promotion.added
    assert promotion.company is not seed


@pytest.mark.db
@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"match_count": 0, "matching_roles": []}, "no matching roles"),
        (
            {"status": CandidateStatus.UNSUPPORTED_ATS, "ats_type": None, "ats_slug": None},
            "no job board",
        ),
        ({"ats_slug": None}, "no job board"),
        ({"status": CandidateStatus.REJECTED}, "turned down"),
        ({"status": CandidateStatus.NEW, "match_count": None}, "hasn't been checked"),
    ],
)
def test_promoting_is_refused(
    db_session: Session, add: Callable[..., Any], overrides: dict[str, Any], message: str
) -> None:
    row = add(**overrides)
    status, before = row.status, company_count(db_session)

    with pytest.raises(PromotionError, match=message) as error:
        promote_candidate(db_session, row.id, board_confirmed=True)

    assert "Acme" in str(error.value)
    assert row.status == status
    assert company_count(db_session) == before


@pytest.mark.db
def test_a_guessed_board_needs_confirming(db_session: Session, add: Callable[..., Any]) -> None:
    row = add(board_guessed=True)
    before = company_count(db_session)

    with pytest.raises(PromotionError, match="https://jobs.ashbyhq.com/acme"):
        promote_candidate(db_session, row.id)
    assert row.status == CandidateStatus.PROBED
    assert company_count(db_session) == before

    assert promote_candidate(db_session, row.id, board_confirmed=True).added


@pytest.mark.db
def test_a_guess_needs_confirming_even_if_the_board_is_on_the_watchlist(
    db_session: Session, add: Callable[..., Any], add_company: Callable[..., Company]
) -> None:
    seed = add_company()
    row = add(board_guessed=True)

    with pytest.raises(PromotionError, match="guessed"):
        promote_candidate(db_session, row.id)

    assert seed.team_size is None


@pytest.mark.db
def test_a_promoted_company_removed_from_the_watchlist_is_explained(
    db_session: Session, add: Callable[..., Any]
) -> None:
    row = add(status=CandidateStatus.PROMOTED)

    with pytest.raises(PromotionError, match="no longer on the watchlist"):
        promote_candidate(db_session, row.id)


# --- Rejecting ---


@pytest.mark.db
def test_rejecting(db_session: Session, add: Callable[..., Any]) -> None:
    row = add()

    reject_candidate(db_session, row.id)
    reject_candidate(db_session, row.id)
    db_session.expire_all()

    assert row.status == CandidateStatus.REJECTED


@pytest.mark.db
def test_rejecting_a_promoted_candidate_is_refused(
    db_session: Session, add: Callable[..., Any]
) -> None:
    row = add()
    promote_candidate(db_session, row.id)
    before = company_count(db_session)

    with pytest.raises(PromotionError, match="already on the watchlist"):
        reject_candidate(db_session, row.id)

    assert row.status == CandidateStatus.PROMOTED
    assert company_count(db_session) == before


@pytest.mark.db
@pytest.mark.parametrize("action", [promote_candidate, reject_candidate])
def test_an_unknown_candidate(db_session: Session, action: Callable[..., Any]) -> None:
    with pytest.raises(PromotionError, match="no candidate #0"):
        action(db_session, 0)


# --- Priority and links ---


@pytest.mark.parametrize(
    ("team_size", "locations", "role_location", "expected"),
    [
        (12, NY, "Remote", 150),
        (50, NY, None, 150),
        (12, SF, "Brooklyn, NY", 150),
        (12, None, "San Francisco | New York", 150),
        (12, SF, "San Francisco", 50),
        (12, None, None, 50),
        (51, NY, "New York, NY", 50),
        (None, NY, "New York, NY", 50),
    ],
)
def test_priority(
    team_size: int | None, locations: list[str] | None, role_location: str | None, expected: int
) -> None:
    row = candidate(team_size=team_size, locations=locations, matching_roles=[role(role_location)])

    assert promotion_priority(row) == expected


@pytest.mark.parametrize("ats_type", ["ashby", "greenhouse", "lever"])
@pytest.mark.parametrize("slug", ["acme-co", "Acme%20Co"])
def test_board_url_leads_back_to_the_board(ats_type: str, slug: str) -> None:
    assert candidates_from_url(board_url(ats_type, slug)) == [BoardRef(ats_type, slug)]
