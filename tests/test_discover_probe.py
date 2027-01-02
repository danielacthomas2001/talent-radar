"""S16.2: checking candidates' job boards against mocked sites and boards."""

from collections.abc import Callable
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from talent_radar.cli import app
from talent_radar.db.models import (
    CandidateStatus,
    Company,
    DiscoveryCandidate,
    Job,
    LlmCall,
    Run,
    RunKind,
)
from talent_radar.discover.candidates import website_domain
from talent_radar.discover.probe import ProbeFilters, ProbeResult, careers_links, run_probe
from talent_radar.profile import ExperienceBank, load_profile
from talent_radar.sources.http import HttpClient

NOW = datetime(2027, 1, 1, 12, tzinfo=UTC)
EXAMPLE_PROFILE = Path(__file__).parents[1] / "profile" / "experience_bank.example.yaml"

GREENHOUSE = "boards-api.greenhouse.io/v1/boards/{}/jobs"
LEVER = "api.lever.co/v0/postings/{}"
ASHBY = "api.ashbyhq.com/posting-api/job-board/{}"


class FakeWeb:
    """Serves `routes` (host + path -> body, status or exception) and records each request."""

    def __init__(self) -> None:
        self.routes: dict[str, Any] = {}
        self.requests: list[str] = []
        self.http = HttpClient(
            transport=httpx.MockTransport(self._answer),
            min_host_delay_seconds=0,
            max_retries=0,
            sleep=lambda _: None,
        )

    def _answer(self, request: httpx.Request) -> httpx.Response:
        key = f"{request.url.host}{request.url.path}".rstrip("/")
        self.requests.append(key)
        body = self.routes.get(key, 404)
        if isinstance(body, BaseException):
            raise body
        if isinstance(body, int):
            return httpx.Response(body, text="error")
        if isinstance(body, str):
            return httpx.Response(200, text=body)
        return httpx.Response(200, json=body)


def greenhouse(*jobs: tuple[str, str]) -> dict[str, Any]:
    return {
        "jobs": [
            {
                "id": number,
                "title": title,
                "absolute_url": f"https://job-boards.greenhouse.io/x/jobs/{number}",
                "location": {"name": location},
            }
            for number, (title, location) in enumerate(jobs, start=1)
        ]
    }


def ashby(*jobs: tuple[str, str]) -> dict[str, Any]:
    return {
        "jobs": [
            {
                "id": f"a{number}",
                "title": title,
                "jobUrl": f"https://jobs.ashbyhq.com/x/a{number}",
                "location": location,
            }
            for number, (title, location) in enumerate(jobs, start=1)
        ]
    }


ENGINEER = ("Software Engineer", "New York, NY")
SALES = ("Account Executive", "New York, NY")


@pytest.fixture
def web() -> FakeWeb:
    return FakeWeb()


@pytest.fixture(scope="module")
def bank() -> ExperienceBank:
    return load_profile(EXAMPLE_PROFILE)


@pytest.fixture
def add(db_session: Session) -> Callable[..., DiscoveryCandidate]:
    def add(name: str = "Acme", **overrides: Any) -> DiscoveryCandidate:
        website = overrides.pop("website", f"https://{name.lower()}.example")
        values: dict[str, Any] = {
            "name": name,
            "website": website,
            "website_domain": website_domain(website),
            "discovered_via": "yc",
            "team_size": 12,
            "locations": ["New York, NY, USA"],
            "is_hiring": True,
            "raw_metadata": {"yc": {"id": 1, "slug": name.lower()}},
        }
        row = DiscoveryCandidate(**{**values, **overrides})
        db_session.add(row)
        db_session.flush()
        return row

    return add


@pytest.fixture
def probe(db_session: Session, web: FakeWeb, bank: ExperienceBank) -> Callable[..., ProbeResult]:
    def probe(filters: ProbeFilters | None = None, **options: Any) -> ProbeResult:
        options.setdefault("now", NOW)
        result = run_probe(db_session, web.http, bank, filters or ProbeFilters(), **options)
        db_session.expire_all()  # so tests read what was really stored
        return result

    return probe


# --- Results ---


@pytest.mark.db
def test_a_matching_role_is_recorded(db_session: Session, web: FakeWeb, add, probe) -> None:
    row = add()
    web.routes["acme.example"] = '<a href="https://boards.greenhouse.io/acme">Jobs</a>'
    web.routes[GREENHOUSE.format("acme")] = greenhouse(
        ENGINEER, SALES, ("Software Engineer", "London, UK")
    )
    before = [count(db_session, model) for model in (Company, Job, LlmCall)]
    result = probe()

    assert (row.status, row.match_count, row.board_guessed) == (CandidateStatus.PROBED, 1, False)
    assert (row.ats_type, row.ats_slug) == ("greenhouse", "acme")
    assert row.matching_roles == [
        {
            "title": "Software Engineer",
            "location": "New York, NY",
            "url": "https://job-boards.greenhouse.io/x/jobs/1",
        }
    ]
    assert row.last_probed_at == NOW
    assert (result.checked, result.with_matches, result.guessed) == (1, 1, 0)
    assert [count(db_session, model) for model in (Company, Job, LlmCall)] == before

    run = db_session.get_one(Run, result.run_id)
    assert (run.kind, run.counts["with_matches"], run.errors) == (RunKind.DISCOVER, 1, [])
    assert run.finished_at is not None


@pytest.mark.db
def test_a_sales_only_board_has_no_matches(web: FakeWeb, add, probe) -> None:
    row = add()
    web.routes["acme.example"] = '<a href="https://boards.greenhouse.io/acme">Jobs</a>'
    web.routes[GREENHOUSE.format("acme")] = greenhouse(SALES)

    assert probe().no_matches == 1
    assert (row.status, row.match_count, row.matching_roles) == (CandidateStatus.PROBED, 0, [])


@pytest.mark.db
def test_at_most_five_roles_are_saved(web: FakeWeb, add, probe) -> None:
    row = add(ats_type="greenhouse", ats_slug="acme")
    web.routes[GREENHOUSE.format("acme")] = greenhouse(*[ENGINEER] * 7)
    probe()
    assert (row.match_count, len(row.matching_roles)) == (7, 5)


@pytest.mark.db
def test_greenhouse_boards_are_read_without_descriptions(
    db_session: Session, bank: ExperienceBank, add
) -> None:
    add(ats_type="greenhouse", ats_slug="acme")
    queries = []

    def answer(request: httpx.Request) -> httpx.Response:
        queries.append(request.url.query)
        return httpx.Response(200, json=greenhouse(ENGINEER))

    http = HttpClient(transport=httpx.MockTransport(answer))
    run_probe(db_session, http, bank, ProbeFilters(), now=NOW)
    assert queries == [b""]


# --- Finding the board ---


@pytest.mark.db
def test_board_found_on_the_careers_page(web: FakeWeb, add, probe) -> None:
    row = add()
    web.routes["acme.example"] = '<a href="/about">About</a> <a href="/company/careers">Join</a>'
    web.routes["acme.example/company/careers"] = (
        '<iframe src="https://jobs.ashbyhq.com/acme-inc"></iframe>'
    )
    web.routes[ASHBY.format("acme-inc")] = ashby(ENGINEER)
    web.routes[ASHBY.format("acme")] = ashby(ENGINEER)  # someone else's board
    probe()

    assert (row.ats_slug, row.match_count, row.board_guessed) == ("acme-inc", 1, False)
    assert ASHBY.format("acme") not in web.requests


@pytest.mark.db
def test_board_found_by_name_is_marked_guessed(web: FakeWeb, add, probe) -> None:
    row = add(website="https://acme-labs.example")
    web.routes["acme-labs.example"] = "<p>Welcome</p>"
    web.routes[ASHBY.format("acme-labs")] = ashby(ENGINEER)
    web.routes[GREENHOUSE.format("acme")] = greenhouse(SALES)
    result = probe()

    assert web.requests[1:3] == ["acme-labs.example/careers", "acme-labs.example/jobs"]
    assert (row.ats_type, row.ats_slug, row.board_guessed) == ("ashby", "acme-labs", True)
    assert result.guessed == 1


@pytest.mark.db
def test_a_link_found_later_replaces_a_guess(web: FakeWeb, add, probe) -> None:
    row = add(ats_type="ashby", ats_slug="acme", board_guessed=True)
    web.routes[ASHBY.format("acme")] = ashby(ENGINEER)
    web.routes["acme.example"] = '<a href="https://jobs.lever.co/acme-real">Jobs</a>'
    web.routes[LEVER.format("acme-real")] = []
    probe()
    assert (row.ats_type, row.ats_slug, row.board_guessed) == ("lever", "acme-real", False)
    assert row.match_count == 0


@pytest.mark.db
def test_the_board_with_most_matches_is_kept(web: FakeWeb, add, probe) -> None:
    row = add()
    web.routes["acme.example"] = """
        <a href="https://jobs.lever.co/down">A</a> <a href="https://boards.greenhouse.io/old">B</a>
        <a href="https://jobs.ashbyhq.com/new">C</a> <a href="http://[broken">D</a>"""
    web.routes[LEVER.format("down")] = 500
    web.routes[GREENHOUSE.format("old")] = greenhouse(SALES, SALES, SALES)
    web.routes[ASHBY.format("new")] = ashby(ENGINEER)
    probe()
    assert (row.ats_type, row.match_count) == ("ashby", 1)


@pytest.mark.db
def test_a_known_board_is_used_without_visiting_the_website(web: FakeWeb, add, probe) -> None:
    add(ats_type="ashby", ats_slug="acme")
    web.routes[ASHBY.format("acme")] = ashby(ENGINEER)
    probe()
    assert web.requests == [ASHBY.format("acme")]


@pytest.mark.db
def test_a_company_that_moved_boards_is_found_again(web: FakeWeb, add, probe) -> None:
    row = add(ats_type="lever", ats_slug="acme")  # now 404
    web.routes["acme.example"] = '<a href="https://jobs.ashbyhq.com/acme">Jobs</a>'
    web.routes[ASHBY.format("acme")] = ashby(ENGINEER)
    probe()
    assert (row.ats_type, row.board_guessed) == ("ashby", False)


@pytest.mark.db
def test_shared_hosts_are_not_guessed(web: FakeWeb, add, probe) -> None:
    add(website="https://acme.notion.site", raw_metadata={"yc": {"id": 1}})
    web.routes["acme.notion.site"] = "<p>Hi</p>"
    assert probe().unsupported == 1
    assert not [url for url in web.requests if "notion" in url and "acme" not in url]


@pytest.mark.parametrize(
    ("html", "links"),
    [
        (
            '<a href="/careers/engineer-1">1</a><a href="/careers#open">2</a>'
            '<a href="https://jobs.acme.example/">3</a>',
            ["https://jobs.acme.example/", "https://acme.example/careers"],
        ),
        (
            '<a href="https://other.example/careers">1</a><link href="/jobs.css"><a href="#jobs">',
            ["https://acme.example/careers", "https://acme.example/jobs"],
        ),
    ],
)
def test_careers_links(html: str, links: list[str]) -> None:
    assert sorted(careers_links(html, "https://acme.example/")) == sorted(links)


# --- Failures ---


@pytest.mark.db
def test_a_reachable_site_with_no_board_is_unsupported(web: FakeWeb, add, probe) -> None:
    row = add(ats_type="ashby", ats_slug="acme", board_guessed=True, match_count=2)
    web.routes["acme.example"] = '<a href="https://acme.workable.com">Jobs</a>'
    result = probe()
    assert (row.status, row.match_count, row.ats_type) == (
        CandidateStatus.UNSUPPORTED_ATS,
        0,
        None,
    )
    assert (result.unsupported, row.last_probed_at) == (1, NOW)


@pytest.mark.db
@pytest.mark.parametrize("broken", [503, httpx.ConnectError("no such host")])
def test_an_unreachable_site_keeps_the_earlier_result(
    db_session: Session, web: FakeWeb, add, probe, broken: Any
) -> None:
    earlier = NOW - timedelta(days=40)
    row = add(
        ats_type="ashby",
        ats_slug="acme",
        board_guessed=True,
        match_count=2,
        status=CandidateStatus.PROBED,
        last_probed_at=earlier,
    )
    other = add("Zeta")
    web.routes["acme.example"] = broken
    web.routes[ASHBY.format("acme")] = ashby(ENGINEER)
    web.routes["zeta.example"] = '<a href="https://jobs.ashbyhq.com/zeta">Jobs</a>'
    web.routes[ASHBY.format("zeta")] = ashby(ENGINEER)
    result = probe()

    assert (result.failed, result.with_matches) == (1, 1)  # the batch went on
    assert other.status == CandidateStatus.PROBED
    assert (row.status, row.match_count, row.last_probed_at) == ("probed", 2, earlier)
    assert row.probe_error
    assert db_session.get_one(Run, result.run_id).errors[0]["company"] == "Acme"

    web.routes["acme.example"] = "<p>Back</p>"
    assert probe().checked == 1  # only the failed one, although it was just tried
    assert (row.probe_error, row.match_count, row.last_probed_at) == (None, 1, NOW)


@pytest.mark.db
def test_ctrl_c_keeps_finished_companies(db_session: Session, web: FakeWeb, add, probe) -> None:
    first, second = add("Acme"), add("Zeta")
    web.routes["acme.example"] = "<p>Hi</p>"
    web.routes["zeta.example"] = KeyboardInterrupt()
    result = probe()

    assert (result.interrupted, result.checked) == (True, 1)
    assert (first.last_probed_at, second.last_probed_at) == (NOW, None)
    assert db_session.get_one(Run, result.run_id).finished_at is not None


@pytest.mark.db
def test_a_company_dismissed_during_the_run_stays_dismissed(
    db_session: Session, web: FakeWeb, add, bank: ExperienceBank
) -> None:
    row = add(ats_type="ashby", ats_slug="acme")

    def answer(request: httpx.Request) -> httpx.Response:
        row.status = CandidateStatus.REJECTED
        db_session.commit()
        return httpx.Response(200, json=ashby(ENGINEER))

    http = HttpClient(transport=httpx.MockTransport(answer))
    result = run_probe(db_session, http, bank, ProbeFilters(), now=NOW)
    assert (row.status, row.match_count, result.checked) == (CandidateStatus.REJECTED, None, 0)


# --- Choosing candidates ---


@pytest.mark.db
@pytest.mark.parametrize(
    ("facts", "unknown"),
    [
        ({"team_size": 51}, None),
        ({"locations": ["Austin, TX, USA"]}, None),
        ({"is_hiring": False}, None),
        ({"team_size": None}, "unknown_team_size"),
        ({"locations": None}, "unknown_location"),
        ({"is_hiring": None}, "unknown_hiring"),
        ({"team_size": None, "is_hiring": False}, None),
        ({"raw_metadata": {"ats_directory": {}}}, None),
    ],
)
def test_filtered_out_candidates_are_never_requested(
    web: FakeWeb, add, probe, facts: dict[str, Any], unknown: str | None
) -> None:
    add(**facts)
    result = probe(ProbeFilters("yc", 50, "new york", hiring_only=True))

    assert web.requests == []
    assert result.chosen == 0
    counts = result.counts()
    assert [name for name in counts if name.startswith("unknown") and counts[name]] == (
        [unknown] if unknown else []
    )


@pytest.mark.db
def test_a_candidate_meeting_every_filter_is_checked(web: FakeWeb, add, probe) -> None:
    add(team_size=50)
    web.routes["acme.example"] = "<p>Hi</p>"
    assert probe(ProbeFilters("yc", 50, "new york", hiring_only=True)).checked == 1


@pytest.mark.db
@pytest.mark.parametrize(
    ("days_ago", "status", "chosen"),
    [
        (7, CandidateStatus.PROBED, 0),
        (31, CandidateStatus.PROBED, 1),
        (31, CandidateStatus.UNSUPPORTED_ATS, 1),
        (31, CandidateStatus.PROMOTED, 0),
        (31, CandidateStatus.REJECTED, 0),
        (None, CandidateStatus.REJECTED, 0),
    ],
)
def test_rechecks(
    web: FakeWeb, add, probe, days_ago: int | None, status: CandidateStatus, chosen: int
) -> None:
    add(status=status, last_probed_at=NOW - timedelta(days=days_ago) if days_ago else None)
    assert probe().chosen == chosen
    assert bool(web.requests) == bool(chosen)


@pytest.mark.db
def test_a_recheck_replaces_the_earlier_result(web: FakeWeb, add, probe) -> None:
    row = add(ats_type="ashby", ats_slug="acme")
    web.routes[ASHBY.format("acme")] = ashby(ENGINEER)
    probe(now=NOW - timedelta(days=31))
    assert row.match_count == 1

    web.routes[ASHBY.format("acme")] = ashby(SALES)
    probe()
    assert (row.match_count, row.matching_roles) == (0, [])


@pytest.mark.db
def test_order_and_limit(add, probe) -> None:
    add("Stale", last_probed_at=NOW - timedelta(days=40))
    add("Oldest", last_probed_at=NOW - timedelta(days=90))
    add("Failed", probe_error="down")
    add("Fresh")
    seen: list[str] = []
    result = probe(limit=3, on_progress=lambda done, total, line: seen.append(line.split(":")[0]))

    assert seen == ["Fresh", "Failed", "Oldest"]
    assert result.waiting == 1


# --- Command ---


@pytest.mark.db
def test_command(
    db_session: Session,
    web: FakeWeb,
    bank: ExperienceBank,
    add,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    add()
    add("Mystery", team_size=None)
    web.routes["acme.example"] = '<a href="https://jobs.ashbyhq.com/acme">Jobs</a>'
    web.routes[ASHBY.format("acme")] = ashby(ENGINEER)
    monkeypatch.setattr("talent_radar.cli.HttpClient", lambda **_: web.http)
    monkeypatch.setattr("talent_radar.cli.session_scope", lambda: nullcontext(db_session))
    monkeypatch.setattr("talent_radar.profile.load_profile", lambda: bank)

    args = ["discover", "probe", "--source", "yc", "--max-team-size", "50"]
    result = CliRunner().invoke(app, [*args, "--location", "New York", "--hiring-only"])
    assert result.exit_code == 0, result.output
    assert "1/1  Acme: 1 matching (ashby/acme)" in result.stdout
    assert "unknown team size  1" in result.stdout


def count(session: Session, model: type) -> int:
    return session.scalar(select(func.count()).select_from(model)) or 0
