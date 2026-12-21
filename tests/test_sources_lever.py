"""Lever adapter against trimmed real postings responses (tests/fixtures/lever)."""

from __future__ import annotations

import copy
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

from talent_radar.db.models import RemoteType
from talent_radar.sources.base import RawJob, SourceAdapter
from talent_radar.sources.http import HttpClient, HttpError
from talent_radar.sources.lever import LeverAdapter

FIXTURES = Path(__file__).parent / "fixtures" / "lever"


def load_fixture(name: str) -> list[dict[str, Any]]:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


@pytest.fixture
def palantir() -> list[dict[str, Any]]:
    return load_fixture("palantir_postings.json")


@pytest.fixture
def matchgroup() -> list[dict[str, Any]]:
    return load_fixture("matchgroup_postings.json")


@pytest.fixture
def wealthfront_remote() -> list[dict[str, Any]]:
    return load_fixture("wealthfront_remote.json")


def make_adapter(
    handler: Any, *, site: str = "palantir", company_name: str = "Palantir"
) -> LeverAdapter:
    http = HttpClient(
        transport=httpx.MockTransport(handler),
        min_host_delay_seconds=0,
        backoff_seconds=0,
        sleep=lambda _: None,
    )
    return LeverAdapter(site=site, company_name=company_name, http=http)


def serve(body: list[dict[str, Any]], seen: list[httpx.Request] | None = None) -> Any:
    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        return httpx.Response(200, json=body, request=request)

    return handler


def test_satisfies_source_adapter_protocol(palantir: list[dict[str, Any]]) -> None:
    assert isinstance(make_adapter(serve(palantir)), SourceAdapter)


def test_fetch_requests_site_with_json_mode(palantir: list[dict[str, Any]]) -> None:
    seen: list[httpx.Request] = []
    raws = make_adapter(serve(palantir, seen)).fetch()

    assert len(raws) == len(palantir)
    assert {raw.source for raw in raws} == {"lever"}
    assert [raw.source_job_id for raw in raws] == [job["id"] for job in palantir]
    url = seen[0].url
    assert url.host == "api.lever.co"
    assert url.path == "/v0/postings/palantir"
    assert url.params["mode"] == "json"


def test_palantir_fixture_normalizes_every_job(palantir: list[dict[str, Any]]) -> None:
    adapter = make_adapter(serve(palantir))
    postings = [adapter.normalize(raw) for raw in adapter.fetch()]

    assert len(postings) == len(palantir)
    for posting in postings:
        assert posting.company_name == "Palantir"
        assert posting.title
        assert posting.url.startswith("https://jobs.lever.co/palantir/")
        assert posting.description_text
        assert "<div>" not in posting.description_text
        assert posting.posted_at is not None
        assert posting.posted_at.tzinfo is not None
        assert posting.salary_min is None
        assert posting.salary_max is None


def test_maps_fields_of_a_new_york_hybrid_job(palantir: list[dict[str, Any]]) -> None:
    adapter = make_adapter(serve(palantir))
    raw = next(
        r for r in adapter.fetch() if r.source_job_id == "ab7e3425-81d5-4705-a7b5-cd60c8a45cdb"
    )
    posting = adapter.normalize(raw)

    assert posting.title == "Backend Software Engineer - Application Development"
    assert posting.url == ("https://jobs.lever.co/palantir/ab7e3425-81d5-4705-a7b5-cd60c8a45cdb")
    assert posting.location == "New York, NY"
    assert posting.remote_type == RemoteType.HYBRID
    assert posting.posted_at == datetime.fromtimestamp(raw.payload["createdAt"] / 1000, tz=UTC)
    # List sections are not inside `description`; they must still land in the cleaned text.
    first_list = raw.payload["lists"][0]["text"]
    assert first_list in posting.description_text


def test_onsite_workplace_type_is_preserved(palantir: list[dict[str, Any]]) -> None:
    adapter = make_adapter(serve(palantir))
    raw = next(
        r for r in adapter.fetch() if r.source_job_id == "d33e0c31-ac7e-4f57-ba74-36f2df6ae2f5"
    )
    posting = adapter.normalize(raw)

    assert posting.remote_type == RemoteType.ONSITE
    assert posting.location == "New York, NY"


def test_remote_workplace_type_from_real_posting(
    wealthfront_remote: list[dict[str, Any]],
) -> None:
    adapter = make_adapter(
        serve(wealthfront_remote), site="wealthfront", company_name="Wealthfront"
    )
    posting = adapter.normalize(adapter.fetch()[0])

    assert posting.remote_type == RemoteType.REMOTE
    assert posting.location is not None
    assert "Remote" in posting.location


def test_usd_annual_salary_is_mapped(matchgroup: list[dict[str, Any]]) -> None:
    adapter = make_adapter(serve(matchgroup), site="matchgroup", company_name="Match Group")
    raw = next(
        r for r in adapter.fetch() if r.source_job_id == "cb977666-1e41-4098-ad9c-6ab387e56a7a"
    )
    posting = adapter.normalize(raw)

    assert posting.salary_min == 150_000
    assert posting.salary_max == 180_000


def test_non_usd_salary_is_not_stored_as_dollars(matchgroup: list[dict[str, Any]]) -> None:
    adapter = make_adapter(serve(matchgroup), site="matchgroup", company_name="Match Group")
    raw = next(
        r for r in adapter.fetch() if r.source_job_id == "a086e742-7817-4abf-a22f-d00d10567bc6"
    )
    assert raw.payload["salaryRange"]["currency"] == "CAD"

    posting = adapter.normalize(raw)
    assert posting.salary_min is None
    assert posting.salary_max is None


def test_hourly_wage_is_not_stored_as_annual_salary(matchgroup: list[dict[str, Any]]) -> None:
    adapter = make_adapter(serve(matchgroup), site="matchgroup", company_name="Match Group")
    raw = next(
        r for r in adapter.fetch() if r.source_job_id == "f0e29495-4dd2-4bc5-9ceb-31d36f0b5a9d"
    )
    assert raw.payload["salaryRange"]["interval"] == "per-hour-wage"

    posting = adapter.normalize(raw)
    assert posting.salary_min is None
    assert posting.salary_max is None


def test_job_without_salary_range_has_no_salary(matchgroup: list[dict[str, Any]]) -> None:
    adapter = make_adapter(serve(matchgroup), site="matchgroup", company_name="Match Group")
    raw = next(
        r for r in adapter.fetch() if r.source_job_id == "4f3e70ea-d843-4666-844a-c0ba07f2033f"
    )
    assert "salaryRange" not in raw.payload or raw.payload.get("salaryRange") is None

    posting = adapter.normalize(raw)
    assert posting.salary_min is None
    assert posting.salary_max is None


def test_missing_optional_fields_do_not_crash(palantir: list[dict[str, Any]]) -> None:
    job = copy.deepcopy(palantir[0])
    for key in (
        "categories",
        "description",
        "lists",
        "additional",
        "createdAt",
        "workplaceType",
        "salaryRange",
    ):
        job.pop(key, None)

    adapter = make_adapter(serve(palantir))
    posting = adapter.normalize(RawJob(source="lever", source_job_id=job["id"], payload=job))

    assert posting.salary_min is None
    assert posting.location is None
    assert posting.remote_type == RemoteType.UNKNOWN
    assert posting.description_text == ""
    assert posting.posted_at is None


def test_malformed_job_raises_value_error(palantir: list[dict[str, Any]]) -> None:
    job = copy.deepcopy(palantir[0])
    job.pop("text")

    adapter = make_adapter(serve(palantir))
    with pytest.raises(ValueError, match="malformed"):
        adapter.normalize(RawJob(source="lever", source_job_id=job["id"], payload=job))


def test_unknown_site_raises_http_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            404, json={"ok": False, "error": "Document not found"}, request=request
        )

    with pytest.raises(HttpError) as excinfo:
        make_adapter(handler).fetch()
    assert excinfo.value.status_code == 404


def test_persistent_server_error_raises_http_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="<html>down</html>", request=request)

    with pytest.raises(HttpError) as excinfo:
        make_adapter(handler).fetch()
    assert excinfo.value.status_code == 503


@pytest.mark.live
def test_live_board_normalizes() -> None:
    with HttpClient() as http:
        adapter = LeverAdapter(site="palantir", company_name="Palantir", http=http)
        raws = adapter.fetch()
        postings = [adapter.normalize(raw) for raw in raws]

    assert postings
    assert all(p.url.startswith("https://") for p in postings)
