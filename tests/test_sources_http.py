"""HttpClient retries, host pacing, and optional disk cache (mocked transport only)."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from talent_radar.sources.http import DEFAULT_USER_AGENT, HttpClient, HttpError


class RecordingClock:
    """Deterministic monotonic clock + sleep recorder for retry / pacing tests."""

    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def test_retries_on_429_then_succeeds() -> None:
    clock = RecordingClock()
    attempts = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        attempts["count"] += 1
        if attempts["count"] < 3:
            return httpx.Response(429, headers={"Retry-After": "2"}, request=request)
        return httpx.Response(200, json={"ok": True}, request=request)

    with HttpClient(
        transport=httpx.MockTransport(handler),
        min_host_delay_seconds=0,
        backoff_seconds=0.5,
        sleep=clock.sleep,
        monotonic=clock.monotonic,
    ) as client:
        response = client.get("https://boards.example.test/jobs")

    assert response.status_code == 200
    assert attempts["count"] == 3
    assert clock.sleeps == [2.0, 2.0]
    assert response.json() == {"ok": True}


def test_retries_on_503_with_exponential_backoff() -> None:
    clock = RecordingClock()
    attempts = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        attempts["count"] += 1
        if attempts["count"] == 1:
            return httpx.Response(503, request=request)
        return httpx.Response(200, text="ok", request=request)

    with HttpClient(
        transport=httpx.MockTransport(handler),
        min_host_delay_seconds=0,
        backoff_seconds=0.5,
        sleep=clock.sleep,
        monotonic=clock.monotonic,
    ) as client:
        response = client.get("https://api.example.test/postings")

    assert response.status_code == 200
    assert attempts["count"] == 2
    assert clock.sleeps == [0.5]


def test_gives_up_after_max_retries_on_5xx() -> None:
    clock = RecordingClock()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, request=request)

    with HttpClient(
        transport=httpx.MockTransport(handler),
        min_host_delay_seconds=0,
        max_retries=2,
        backoff_seconds=0.25,
        sleep=clock.sleep,
        monotonic=clock.monotonic,
    ) as client:
        response = client.get("https://api.example.test/fail")

    assert response.status_code == 500
    assert clock.sleeps == [0.25, 0.5]


def test_retries_transport_error_then_raises() -> None:
    clock = RecordingClock()
    attempts = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        attempts["count"] += 1
        raise httpx.ConnectError("boom", request=request)

    with (
        HttpClient(
            transport=httpx.MockTransport(handler),
            min_host_delay_seconds=0,
            max_retries=1,
            backoff_seconds=0.1,
            sleep=clock.sleep,
            monotonic=clock.monotonic,
        ) as client,
        pytest.raises(HttpError, match="failed after retries"),
    ):
        client.get("https://api.example.test/down")

    assert attempts["count"] == 2
    assert clock.sleeps == [0.1]


def test_sends_polite_user_agent() -> None:
    seen: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["user-agent"] = request.headers["User-Agent"]
        return httpx.Response(200, text="ok", request=request)

    with HttpClient(
        transport=httpx.MockTransport(handler),
        min_host_delay_seconds=0,
    ) as client:
        client.get("https://api.example.test/")

    assert seen["user-agent"] == DEFAULT_USER_AGENT


def test_enforces_minimum_delay_between_same_host_requests() -> None:
    clock = RecordingClock()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="ok", request=request)

    with HttpClient(
        transport=httpx.MockTransport(handler),
        min_host_delay_seconds=1.5,
        sleep=clock.sleep,
        monotonic=clock.monotonic,
    ) as client:
        client.get("https://boards.example.test/a")
        client.get("https://boards.example.test/b")

    assert clock.sleeps == [1.5]


def test_optional_disk_cache_serves_second_get(tmp_path: Path) -> None:
    attempts = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        attempts["count"] += 1
        return httpx.Response(200, json={"n": attempts["count"]}, request=request)

    cache_dir = tmp_path / "http-cache"
    with HttpClient(
        transport=httpx.MockTransport(handler),
        min_host_delay_seconds=0,
        cache_dir=cache_dir,
    ) as client:
        first = client.get("https://boards.example.test/jobs")
        second = client.get("https://boards.example.test/jobs")

    assert first.json() == {"n": 1}
    assert second.json() == {"n": 1}
    assert attempts["count"] == 1
    assert any(cache_dir.iterdir())
