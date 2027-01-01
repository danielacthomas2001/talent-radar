"""S16.1: loading discovery candidates from the YC dump."""

import json
from collections.abc import Callable
from copy import deepcopy
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, func, inspect, select, text
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from talent_radar.cli import app
from talent_radar.config import ConfigError, Settings
from talent_radar.db.models import CandidateStatus, Company, DiscoveryCandidate, Job
from talent_radar.discover.candidates import (
    CandidateRecord,
    CandidateResult,
    load_yc,
    refresh_candidates,
    website_domain,
)

FIXTURE = Path(__file__).parent / "fixtures" / "discovery" / "yc_companies.json"
TODAY = date(2027, 1, 1)

Entries = list[dict[str, Any]]


@pytest.fixture
def entries() -> Entries:
    """The fixture's companies, free to change in a test."""
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


@pytest.fixture
def refresh(db_session: Session, tmp_path: Path) -> Callable[[Entries], CandidateResult]:
    def run(companies: Entries) -> CandidateResult:
        path = tmp_path / "yc.json"
        path.write_text(json.dumps(companies), encoding="utf-8")
        result = refresh_candidates(db_session, "yc", load_yc(path), today=TODAY)
        db_session.expire_all()  # so tests read what was really stored
        return result

    return run


def by_name(session: Session, name: str) -> DiscoveryCandidate:
    return session.scalars(select(DiscoveryCandidate).filter_by(name=name)).one()


def count(session: Session, model: type = DiscoveryCandidate) -> int:
    return session.scalar(select(func.count()).select_from(model)) or 0


# --- Reading the file ---


@pytest.mark.parametrize(
    ("url", "domain"),
    [
        ("https://www.Acme.example/about?x=1", "acme.example"),
        ("acme.example", "acme.example"),
        ("http://acme.example:8080", "acme.example"),
        ("https://app.acme.example", "app.acme.example"),
        ("http://", None),
        ("https://[broken", None),
        ("  ", None),
        (None, None),
    ],
)
def test_website_domain(url: str | None, domain: str | None) -> None:
    assert website_domain(url) == domain


@pytest.mark.parametrize(
    ("content", "message"),
    [
        ("<html>Not found</html>", "can't be read as JSON"),
        ('{"companies": []}', "expected a list"),
        ("[]", "expected a list"),
        ('["Acme"]', "entry 1"),
        ('[{"id": 1, "name": "Acme"}]', r"entry 1 \(Acme\): status"),
        ('[{"id": 1, "name": "Acme", "status": "Active", "team_size": "many"}]', "team_size"),
    ],
)
def test_invalid_files_are_explained(tmp_path: Path, content: str, message: str) -> None:
    path = tmp_path / "yc.json"
    path.write_text(content, encoding="utf-8")
    with pytest.raises(ConfigError, match=message):
        load_yc(path)


@pytest.mark.parametrize(("size", "stored"), [(1, 1), (0, None), (-1, None), (None, None)])
def test_a_team_size_below_one_is_unknown(
    tmp_path: Path, entries: Entries, size: int | None, stored: int | None
) -> None:
    path = tmp_path / "yc.json"
    path.write_text(json.dumps([{**entries[0], "team_size": size}]), encoding="utf-8")
    assert load_yc(path)[0].team_size == stored


# --- Storing candidates ---


@pytest.mark.db
def test_active_companies_are_stored_with_their_facts(
    db_session: Session, entries: Entries, refresh
) -> None:
    assert refresh(entries) == CandidateResult(added=3, skipped=1)

    lanternfish = by_name(db_session, "Lanternfish")
    assert lanternfish.discovered_via == "yc"
    assert lanternfish.status == CandidateStatus.NEW
    assert lanternfish.website_domain == "lanternfish.example"
    assert lanternfish.team_size == 12
    assert lanternfish.locations == ["New York, NY, USA", "Remote"]
    assert lanternfish.is_hiring is True
    assert lanternfish.raw_metadata["yc"]["one_liner"] == "Night shifts for warehouses"
    assert by_name(db_session, "Quillmark").is_hiring is False


@pytest.mark.db
def test_unknown_facts_are_null(db_session: Session, entries: Entries, refresh) -> None:
    refresh(entries)
    nulls = "SELECT name FROM discovery_candidates WHERE {} IS NULL ORDER BY name"
    assert db_session.scalars(text(nulls.format("team_size"))).all() == [
        "Pebble & Rye",  # 0 in the file
        "Quillmark",  # null in the file
    ]
    assert db_session.scalars(text(nulls.format("locations"))).all() == ["Quillmark"]


@pytest.mark.db
def test_reimport_changes_nothing(db_session: Session, entries: Entries, refresh) -> None:
    refresh(entries)
    assert refresh(entries) == CandidateResult(unchanged=3, skipped=1)
    assert count(db_session) == 3


@pytest.mark.db
def test_refresh_updates_facts_and_keeps_my_progress(
    db_session: Session, entries: Entries, refresh
) -> None:
    refresh(entries)
    probed_at = datetime(2026, 12, 20, tzinfo=UTC)
    row = by_name(db_session, "Lanternfish")
    row.status, row.notes, row.last_probed_at = CandidateStatus.PROBED, "Looks good", probed_at
    row.ats_type, row.ats_slug = "ashby", "lanternfish"
    db_session.flush()

    entries[0].update(name="Lanternfish AI", team_size=20, isHiring=False, all_locations="NY, USA")
    assert refresh(entries) == CandidateResult(updated=1, unchanged=2, skipped=1)

    row = by_name(db_session, "Lanternfish AI")
    assert (row.team_size, row.is_hiring, row.locations) == (20, False, ["NY, USA"])
    assert row.raw_metadata["yc"]["team_size"] == 20
    assert (row.status, row.notes, row.last_probed_at) == ("probed", "Looks good", probed_at)
    assert (row.ats_type, row.ats_slug) == ("ashby", "lanternfish")


@pytest.mark.db
def test_a_new_website_keeps_the_same_row(db_session: Session, entries: Entries, refresh) -> None:
    refresh(entries)
    newcomer = {**entries[0], "id": 9100, "name": "Newcomer"}  # takes over the old website
    entries[0]["website"] = "https://lanternfish-ai.example"

    assert refresh([*entries, newcomer]) == CandidateResult(
        added=1, updated=1, unchanged=2, skipped=1
    )
    assert by_name(db_session, "Lanternfish").website_domain == "lanternfish-ai.example"
    assert by_name(db_session, "Newcomer").website_domain == "lanternfish.example"


@pytest.mark.db
def test_the_same_website_twice_is_one_candidate(
    db_session: Session, entries: Entries, refresh
) -> None:
    twin = {**entries[0], "id": 9200, "website": "http://LANTERNFISH.example/home"}
    assert refresh([entries[0], twin]) == CandidateResult(added=1, repeated=1)
    assert refresh([entries[0], twin]) == CandidateResult(unchanged=1, repeated=1)
    assert count(db_session) == 1


# --- Companies another source already added ---


@pytest.mark.db
def test_another_sources_row_only_has_its_gaps_filled(
    db_session: Session, entries: Entries, refresh
) -> None:
    db_session.add(
        DiscoveryCandidate(
            name="Lanternfish Inc",
            website="https://lanternfish.example",
            website_domain="lanternfish.example",
            discovered_via="ats_directory",
            team_size=15,
            raw_metadata={"ats_directory": {"rank": 1}},
        )
    )
    db_session.flush()

    assert refresh(entries[:1]) == CandidateResult(updated=1)
    row = by_name(db_session, "Lanternfish Inc")
    assert (row.discovered_via, row.team_size) == ("ats_directory", 15)
    assert row.locations == ["New York, NY, USA", "Remote"]
    assert row.is_hiring is True
    assert set(row.raw_metadata) == {"ats_directory", "yc"}
    assert refresh(entries[:1]) == CandidateResult(unchanged=1)


@pytest.mark.db
def test_without_a_website_the_job_board_identifies_the_company(db_session: Session) -> None:
    board = CandidateRecord(name="Acme", raw={}, ats_type="lever", ats_slug="acme")
    other = CandidateRecord(name="Acme", raw={}, ats_type="ashby", ats_slug="acme")

    assert refresh_candidates(db_session, "boards", [board, other]) == CandidateResult(added=2)
    assert refresh_candidates(db_session, "boards", [board, other]) == CandidateResult(unchanged=2)


# --- Retiring ---


@pytest.mark.db
@pytest.mark.parametrize("website", ["https://lanternfish.example", None, "https://buyer.example"])
def test_a_closed_company_is_retired(
    db_session: Session, entries: Entries, refresh, website: str | None
) -> None:
    refresh(entries)
    by_name(db_session, "Lanternfish").notes = "Nice team"
    db_session.flush()
    entries[0].update(status="Acquired", website=website)

    assert refresh(entries) == CandidateResult(unchanged=2, retired=1, skipped=1)
    row = by_name(db_session, "Lanternfish")
    assert row.status == CandidateStatus.REJECTED
    assert row.notes == "Nice team\nRetired 2027-01-01: yc lists it as Acquired."
    assert refresh(entries).retired == 0


@pytest.mark.db
def test_a_promoted_company_is_not_retired(db_session: Session, entries: Entries, refresh) -> None:
    refresh(entries)
    by_name(db_session, "Lanternfish").status = CandidateStatus.PROMOTED
    db_session.flush()
    entries[0]["status"] = "Inactive"

    assert refresh(entries).retired == 0
    row = by_name(db_session, "Lanternfish")
    assert (row.status, row.notes) == (CandidateStatus.PROMOTED, None)


@pytest.mark.db
def test_a_company_missing_from_the_file_is_left_alone(
    db_session: Session, entries: Entries, refresh
) -> None:
    refresh(entries)
    assert refresh(entries[1:2]) == CandidateResult(unchanged=1)
    assert by_name(db_session, "Pebble & Rye").status == CandidateStatus.NEW


@pytest.mark.db
def test_an_open_company_survives_a_closed_one_on_its_website(
    db_session: Session, entries: Entries, refresh
) -> None:
    # Lanternfish Labs (closed) has Lanternfish's website, whichever comes first.
    for companies in (entries, list(reversed(deepcopy(entries)))):
        assert refresh(companies).retired == 0
    assert by_name(db_session, "Lanternfish").status == CandidateStatus.NEW


# --- Command ---


@pytest.fixture
def run_cli(db_session: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from contextlib import nullcontext

    settings = Settings(_env_file=None, database_url="postgresql://unused", project_root=tmp_path)
    settings.discovery_sources_dir.mkdir(parents=True)
    monkeypatch.setattr("talent_radar.cli.get_settings", lambda: settings)
    monkeypatch.setattr("talent_radar.cli.session_scope", lambda: nullcontext(db_session))

    def run(content: str | None):
        if content is not None:
            (settings.discovery_sources_dir / "yc.json").write_text(content, encoding="utf-8")
        return CliRunner().invoke(app, ["discover", "candidates", "--source", "yc"])

    return run


@pytest.mark.db
def test_command_prints_counts_and_leaves_the_watchlist_alone(db_session: Session, run_cli) -> None:
    before = count(db_session, Company), count(db_session, Job)
    result = run_cli(FIXTURE.read_text(encoding="utf-8"))

    assert result.exit_code == 0, result.output
    printed = dict(line.split()[:2] for line in result.stdout.splitlines()[1:])
    assert printed == {
        "added": "3",
        "updated": "0",
        "unchanged": "0",
        "retired": "0",
        "skipped": "1",
        "repeated": "0",
    }
    assert (count(db_session, Company), count(db_session, Job)) == before


@pytest.mark.db
@pytest.mark.parametrize(
    ("content", "message"), [(None, "YC file not found"), ("oops", "can't be read as JSON")]
)
def test_command_changes_nothing_without_a_valid_file(
    db_session: Session, run_cli, content: str | None, message: str
) -> None:
    result = run_cli(content)
    assert result.exit_code == 1
    assert message in result.stderr
    assert count(db_session) == 0


# --- Migration ---


@pytest.mark.db
def test_migration_roundtrip(alembic_config: Config, db_engine: Engine) -> None:
    try:
        command.downgrade(alembic_config, "0004")
        assert "discovery_candidates" not in inspect(db_engine).get_table_names()
    finally:
        command.upgrade(alembic_config, "head")
    columns = {column["name"] for column in inspect(db_engine).get_columns("discovery_candidates")}
    assert columns == set(DiscoveryCandidate.__table__.columns.keys())
