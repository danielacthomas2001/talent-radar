"""Ashby adapter against a trimmed real board response (tests/fixtures/ashby)."""

from __future__ import annotations

import copy
import json
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

from talent_radar.db.models import RemoteType
from talent_radar.sources.ashby import AshbyAdapter
from talent_radar.sources.base import RawJob, SourceAdapter
from talent_radar.sources.http import HttpClient, HttpError

FIXTURE = Path(__file__).parent / "fixtures" / "ashby" / "ramp_jobs.json"


@pytest.fixture
def board() -> dict[str, Any]:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def make_adapter(handler: Any) -> AshbyAdapter:
    http = HttpClient(
        transport=httpx.MockTransport(handler),
        min_host_delay_seconds=0,
        backoff_seconds=0,
        sleep=lambda _: None,
    )
    return AshbyAdapter(board="ramp", company_name="Ramp", http=http)


def serve(body: dict[str, Any], seen: list[httpx.Request] | None = None) -> Any:
    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        return httpx.Response(200, json=body, request=request)

    return handler


def test_satisfies_source_adapter_protocol(board: dict[str, Any]) -> None:
    assert isinstance(make_adapter(serve(board)), SourceAdapter)


def test_fetch_requests_board_with_compensation(board: dict[str, Any]) -> None:
    seen: list[httpx.Request] = []
    raws = make_adapter(serve(board, seen)).fetch()

    assert len(raws) == len(board["jobs"])
    assert {raw.source for raw in raws} == {"ashby"}
    assert [raw.source_job_id for raw in raws] == [job["id"] for job in board["jobs"]]
    url = seen[0].url
    assert url.host == "api.ashbyhq.com"
    assert url.path == "/posting-api/job-board/ramp"
    assert url.params["includeCompensation"] == "true"


def test_fixture_normalizes_every_job(board: dict[str, Any]) -> None:
    adapter = make_adapter(serve(board))
    postings = [adapter.normalize(raw) for raw in adapter.fetch()]

    assert len(postings) == len(board["jobs"])
    for posting in postings:
        assert posting.company_name == "Ramp"
        assert posting.title
        assert posting.url.startswith("https://jobs.ashbyhq.com/ramp/")
        assert posting.description_text
        assert "<p>" not in posting.description_text
        assert posting.posted_at is not None
        assert posting.posted_at.tzinfo is not None


def test_maps_fields_of_a_usd_priced_job(board: dict[str, Any]) -> None:
    adapter = make_adapter(serve(board))
    raw = next(
        r for r in adapter.fetch() if r.source_job_id == "34413f8d-26bf-4bbc-8ade-eb309a0e2245"
    )
    posting = adapter.normalize(raw)

    assert posting.title == "Software Engineer, Security, Cloud"
    assert posting.url == "https://jobs.ashbyhq.com/ramp/34413f8d-26bf-4bbc-8ade-eb309a0e2245"
    assert posting.location is not None
    assert posting.location.startswith("New York, NY (HQ)")
    assert "Remote (US)" in posting.location
    assert posting.remote_type == RemoteType.HYBRID
    assert posting.salary_min == 211_400
    assert posting.salary_max == 290_600
    assert posting.posted_at == datetime.fromisoformat(raw.payload["publishedAt"])


def test_remote_workplace_type_is_preserved(board: dict[str, Any]) -> None:
    adapter = make_adapter(serve(board))
    raw = next(
        r for r in adapter.fetch() if r.source_job_id == "3ff6def4-63a5-4b36-b762-6e13c6f7f0c7"
    )
    posting = adapter.normalize(raw)

    assert posting.remote_type == RemoteType.REMOTE
    assert posting.location is not None
    assert "Remote" in posting.location


def test_onsite_workplace_type_is_preserved(board: dict[str, Any]) -> None:
    adapter = make_adapter(serve(board))
    raw = next(
        r for r in adapter.fetch() if r.source_job_id == "a6f959cb-1076-40d5-bfd1-7293cc77826b"
    )
    posting = adapter.normalize(raw)

    assert posting.remote_type == RemoteType.ONSITE


def test_non_usd_salary_is_not_stored_as_dollars(board: dict[str, Any]) -> None:
    adapter = make_adapter(serve(board))
    raw = next(
        r for r in adapter.fetch() if r.source_job_id == "a6f959cb-1076-40d5-bfd1-7293cc77826b"
    )
    posting = adapter.normalize(raw)

    assert posting.salary_min is None
    assert posting.salary_max is None


def test_monthly_salary_is_not_stored_as_annual(board: dict[str, Any]) -> None:
    adapter = make_adapter(serve(board))
    raw = next(
        r for r in adapter.fetch() if r.source_job_id == "b39ceb08-a0a7-4f8b-a760-2fb88e209956"
    )
    posting = adapter.normalize(raw)

    assert posting.salary_min is None
    assert posting.salary_max is None


def _with_components(board: dict[str, Any], components: list[dict[str, Any]]) -> RawJob:
    job = copy.deepcopy(board["jobs"][0])
    job["compensation"] = {"compensationTiers": [{"components": components}]}
    return RawJob(source="ashby", source_job_id=job["id"], payload=job)


def test_fractional_equity_does_not_reject_the_job(board: dict[str, Any]) -> None:
    raw = _with_components(
        board,
        [
            {
                "compensationType": "Salary",
                "interval": "1 YEAR",
                "currencyCode": "USD",
                "minValue": 150000,
                "maxValue": 240000.5,
            },
            {
                "compensationType": "EquityPercentage",
                "interval": "NONE",
                "currencyCode": None,
                "minValue": 0.1,
                "maxValue": 0.25,
            },
        ],
    )
    posting = make_adapter(serve(board)).normalize(raw)

    assert posting.salary_min == 150_000
    assert posting.salary_max == 240_000


def test_fractional_hourly_pay_is_not_stored_as_annual(board: dict[str, Any]) -> None:
    raw = _with_components(
        board,
        [
            {
                "compensationType": "Salary",
                "interval": "1 HOUR",
                "currencyCode": "USD",
                "minValue": 62.98,
                "maxValue": 110.58,
            }
        ],
    )
    posting = make_adapter(serve(board)).normalize(raw)

    assert posting.salary_min is None
    assert posting.salary_max is None


def test_job_without_compensation_has_no_salary(board: dict[str, Any]) -> None:
    adapter = make_adapter(serve(board))
    raw = next(
        r for r in adapter.fetch() if r.source_job_id == "50770187-f226-468a-823e-fe193287c59f"
    )
    posting = adapter.normalize(raw)

    assert posting.salary_min is None
    assert posting.salary_max is None


def test_unlisted_jobs_are_skipped(board: dict[str, Any]) -> None:
    hidden = copy.deepcopy(board)
    hidden["jobs"][0]["isListed"] = False

    raws = make_adapter(serve(hidden)).fetch()
    assert hidden["jobs"][0]["id"] not in {raw.source_job_id for raw in raws}
    assert len(raws) == len(board["jobs"]) - 1


def test_missing_optional_fields_do_not_crash(board: dict[str, Any]) -> None:
    job = copy.deepcopy(board["jobs"][0])
    for key in (
        "location",
        "secondaryLocations",
        "descriptionHtml",
        "publishedAt",
        "workplaceType",
        "compensation",
        "isListed",
    ):
        job.pop(key, None)

    adapter = make_adapter(serve(board))
    posting = adapter.normalize(RawJob(source="ashby", source_job_id=job["id"], payload=job))

    assert posting.salary_min is None
    assert posting.location is None
    assert posting.remote_type == RemoteType.UNKNOWN
    assert posting.description_text == ""
    assert posting.posted_at is None


def test_malformed_job_raises_value_error(board: dict[str, Any]) -> None:
    job = copy.deepcopy(board["jobs"][0])
    job.pop("title")

    adapter = make_adapter(serve(board))
    with pytest.raises(ValueError, match="malformed"):
        adapter.normalize(RawJob(source="ashby", source_job_id=job["id"], payload=job))


def test_unknown_board_raises_http_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, text="Not Found", request=request)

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
        adapter = AshbyAdapter(board="ramp", company_name="Ramp", http=http)
        raws = adapter.fetch()
        postings = [adapter.normalize(raw) for raw in raws]

    assert postings
    assert all(p.url.startswith("https://") for p in postings)
