"""Greenhouse adapter against a trimmed real board response (tests/fixtures/greenhouse)."""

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
from talent_radar.sources.greenhouse import GreenhouseAdapter
from talent_radar.sources.http import HttpClient, HttpError

FIXTURE = Path(__file__).parent / "fixtures" / "greenhouse" / "anthropic_jobs.json"


@pytest.fixture
def board() -> dict[str, Any]:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def make_adapter(handler: Any) -> GreenhouseAdapter:
    http = HttpClient(
        transport=httpx.MockTransport(handler),
        min_host_delay_seconds=0,
        backoff_seconds=0,
        sleep=lambda _: None,
    )
    return GreenhouseAdapter(board_token="anthropic", company_name="Anthropic", http=http)


def serve(body: dict[str, Any], seen: list[httpx.Request] | None = None) -> Any:
    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        return httpx.Response(200, json=body, request=request)

    return handler


def test_satisfies_source_adapter_protocol(board: dict[str, Any]) -> None:
    assert isinstance(make_adapter(serve(board)), SourceAdapter)


def test_fetch_requests_board_with_content_and_pay(board: dict[str, Any]) -> None:
    seen: list[httpx.Request] = []
    raws = make_adapter(serve(board, seen)).fetch()

    assert len(raws) == len(board["jobs"])
    assert {raw.source for raw in raws} == {"greenhouse"}
    assert [raw.source_job_id for raw in raws] == [str(job["id"]) for job in board["jobs"]]
    url = seen[0].url
    assert url.host == "boards-api.greenhouse.io"
    assert url.path == "/v1/boards/anthropic/jobs"
    assert url.params["content"] == "true"
    assert url.params["pay_transparency"] == "true"


def test_fixture_normalizes_every_job(board: dict[str, Any]) -> None:
    adapter = make_adapter(serve(board))
    postings = [adapter.normalize(raw) for raw in adapter.fetch()]

    assert len(postings) == len(board["jobs"])
    for posting in postings:
        assert posting.company_name == "Anthropic"
        assert posting.title
        assert posting.url.startswith("https://job-boards.greenhouse.io/anthropic/jobs/")
        assert posting.description_text
        assert "&lt;" not in posting.description_text
        assert "<p>" not in posting.description_text
        assert posting.posted_at is not None
        assert posting.posted_at.tzinfo is not None


def test_maps_fields_of_a_usd_priced_job(board: dict[str, Any]) -> None:
    adapter = make_adapter(serve(board))
    raw = next(r for r in adapter.fetch() if r.source_job_id == "5483945008")
    posting = adapter.normalize(raw)

    assert posting.title == "Applied AI Engineer, Commercial"
    assert posting.url == "https://job-boards.greenhouse.io/anthropic/jobs/5483945008"
    assert posting.location == "San Francisco, CA"
    assert posting.remote_type == RemoteType.ONSITE
    assert posting.salary_min == 280_000
    assert posting.salary_max == 320_000
    expected = datetime.fromisoformat(raw.payload["first_published"])
    assert posting.posted_at == expected
    assert posting.posted_at.astimezone(UTC) == expected.astimezone(UTC)


def test_multi_location_uses_normalized_names(board: dict[str, Any]) -> None:
    adapter = make_adapter(serve(board))
    raw = next(r for r in adapter.fetch() if r.source_job_id == "5437172008")
    posting = adapter.normalize(raw)

    assert posting.location == "San Francisco, CA | New York, NY"


def test_non_usd_pay_is_not_stored_as_dollars(board: dict[str, Any]) -> None:
    adapter = make_adapter(serve(board))
    raw = next(r for r in adapter.fetch() if r.source_job_id == "5390754008")
    assert raw.payload["pay_input_ranges"][0]["currency_type"] == "EUR"

    posting = adapter.normalize(raw)
    assert posting.salary_min is None
    assert posting.salary_max is None


def test_job_without_pay_ranges_has_no_salary(board: dict[str, Any]) -> None:
    adapter = make_adapter(serve(board))
    raw = next(r for r in adapter.fetch() if r.source_job_id == "5505190008")
    assert raw.payload["pay_input_ranges"] == []

    posting = adapter.normalize(raw)
    assert posting.salary_min is None
    assert posting.salary_max is None


def test_missing_optional_fields_do_not_crash(board: dict[str, Any]) -> None:
    job = copy.deepcopy(board["jobs"][0])
    for key in ("pay_input_ranges", "location", "content", "first_published", "updated_at"):
        job.pop(key)

    adapter = make_adapter(serve(board))
    posting = adapter.normalize(
        RawJob(source="greenhouse", source_job_id=str(job["id"]), payload=job)
    )

    assert posting.salary_min is None
    assert posting.location is None
    assert posting.remote_type == RemoteType.UNKNOWN
    assert posting.description_text == ""
    assert posting.posted_at is None


def test_posted_at_falls_back_to_updated_at(board: dict[str, Any]) -> None:
    job = copy.deepcopy(board["jobs"][0])
    job.pop("first_published")

    adapter = make_adapter(serve(board))
    posting = adapter.normalize(
        RawJob(source="greenhouse", source_job_id=str(job["id"]), payload=job)
    )

    assert posting.posted_at == datetime.fromisoformat(job["updated_at"])


def test_malformed_job_raises_value_error(board: dict[str, Any]) -> None:
    job = copy.deepcopy(board["jobs"][0])
    job.pop("title")

    adapter = make_adapter(serve(board))
    with pytest.raises(ValueError, match="malformed"):
        adapter.normalize(RawJob(source="greenhouse", source_job_id=str(job["id"]), payload=job))


def test_unknown_board_raises_http_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"status": 404, "error": "Job not found"}, request=request)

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
        adapter = GreenhouseAdapter(board_token="anthropic", company_name="Anthropic", http=http)
        raws = adapter.fetch()
        postings = [adapter.normalize(raw) for raw in raws]

    assert postings
    assert all(p.url.startswith("https://") for p in postings)
