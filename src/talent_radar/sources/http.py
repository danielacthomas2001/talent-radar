"""Shared HTTP client for job sources: retries, host pacing, optional disk cache."""

from __future__ import annotations

import hashlib
import json
import logging
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

logger = logging.getLogger(__name__)

DEFAULT_USER_AGENT = (
    "talent-radar/0.1 (+https://github.com/local/talent-radar; personal job search)"
)
DEFAULT_TIMEOUT_SECONDS = 30.0
DEFAULT_MAX_RETRIES = 3
DEFAULT_BACKOFF_SECONDS = 0.5
DEFAULT_MIN_HOST_DELAY_SECONDS = 1.0

_RETRY_STATUS_CODES = frozenset({429, 500, 502, 503, 504})


class HttpError(Exception):
    """Raised when a request fails after retries or returns a non-success status."""

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class HttpClient:
    """httpx wrapper with polite defaults for polling public ATS boards.

    - Timeout on every request
    - Retry with exponential backoff on 429 / 5xx (and transport errors)
    - Minimum delay between requests to the same host
    - Optional on-disk GET cache for local development (disabled unless `cache_dir` is set)
    """

    def __init__(
        self,
        *,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        max_retries: int = DEFAULT_MAX_RETRIES,
        backoff_seconds: float = DEFAULT_BACKOFF_SECONDS,
        min_host_delay_seconds: float = DEFAULT_MIN_HOST_DELAY_SECONDS,
        user_agent: str = DEFAULT_USER_AGENT,
        cache_dir: Path | None = None,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        if max_retries < 0:
            raise ValueError("max_retries must be >= 0")
        self._timeout = timeout
        self._max_retries = max_retries
        self._backoff_seconds = backoff_seconds
        self._min_host_delay_seconds = min_host_delay_seconds
        self._cache_dir = cache_dir
        self._sleep = sleep
        self._monotonic = monotonic
        self._last_host_request: dict[str, float] = {}
        self._client = httpx.Client(
            timeout=timeout,
            headers={
                "User-Agent": user_agent,
                "Accept": "application/json, text/html;q=0.9,*/*;q=0.8",
            },
            transport=transport,
            follow_redirects=True,
        )
        if cache_dir is not None:
            cache_dir.mkdir(parents=True, exist_ok=True)

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> HttpClient:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def get(self, url: str, *, params: dict[str, Any] | None = None) -> httpx.Response:
        return self.request("GET", url, params=params)

    def request(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        content: bytes | None = None,
    ) -> httpx.Response:
        method_upper = method.upper()
        if method_upper == "GET" and self._cache_dir is not None:
            cached = self._read_cache(method_upper, url, params)
            if cached is not None:
                return cached

        self._pace_host(url)
        response = self._send_with_retries(
            method_upper, url, params=params, headers=headers, content=content
        )
        self._last_host_request[urlsplit(url).netloc.lower()] = self._monotonic()

        if (
            method_upper == "GET"
            and self._cache_dir is not None
            and 200 <= response.status_code < 300
        ):
            self._write_cache(method_upper, url, params, response)

        return response

    def _pace_host(self, url: str) -> None:
        if self._min_host_delay_seconds <= 0:
            return
        host = urlsplit(url).netloc.lower()
        last = self._last_host_request.get(host)
        if last is None:
            return
        wait = self._min_host_delay_seconds - (self._monotonic() - last)
        if wait > 0:
            self._sleep(wait)

    def _send_with_retries(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, Any] | None,
        headers: dict[str, str] | None,
        content: bytes | None,
    ) -> httpx.Response:
        attempt = 0
        while True:
            try:
                response = self._client.request(
                    method,
                    url,
                    params=params,
                    headers=headers,
                    content=content,
                )
            except httpx.TransportError as error:
                if attempt >= self._max_retries:
                    raise HttpError(f"{method} {url} failed after retries: {error}") from error
                delay = self._backoff_delay(attempt)
                logger.warning(
                    "HTTP transport error on %s %s (attempt %s/%s): %s; retrying in %.2fs",
                    method,
                    url,
                    attempt + 1,
                    self._max_retries + 1,
                    error,
                    delay,
                )
                self._sleep(delay)
                attempt += 1
                continue

            if response.status_code in _RETRY_STATUS_CODES and attempt < self._max_retries:
                delay = self._retry_after_delay(response, attempt)
                logger.warning(
                    "HTTP %s on %s %s (attempt %s/%s); retrying in %.2fs",
                    response.status_code,
                    method,
                    url,
                    attempt + 1,
                    self._max_retries + 1,
                    delay,
                )
                self._sleep(delay)
                attempt += 1
                continue

            return response

    def _backoff_delay(self, attempt: int) -> float:
        return self._backoff_seconds * (2**attempt)

    def _retry_after_delay(self, response: httpx.Response, attempt: int) -> float:
        header = response.headers.get("Retry-After")
        if header is not None:
            try:
                return max(0.0, float(header))
            except ValueError:
                pass
        return self._backoff_delay(attempt)

    def _cache_path(self, method: str, url: str, params: dict[str, Any] | None) -> Path:
        assert self._cache_dir is not None
        key_material = json.dumps(
            {"method": method, "url": url, "params": params or {}},
            sort_keys=True,
            separators=(",", ":"),
        )
        digest = hashlib.sha256(key_material.encode("utf-8")).hexdigest()
        return self._cache_dir / f"{digest}.json"

    def _read_cache(
        self, method: str, url: str, params: dict[str, Any] | None
    ) -> httpx.Response | None:
        path = self._cache_path(method, url, params)
        if not path.is_file():
            return None
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            return httpx.Response(
                status_code=int(payload["status_code"]),
                headers=payload.get("headers") or {},
                content=payload["body"].encode("utf-8"),
                request=httpx.Request(method, url),
            )
        except (OSError, KeyError, TypeError, ValueError, json.JSONDecodeError) as error:
            logger.warning("Ignoring corrupt HTTP cache entry %s: %s", path, error)
            return None

    def _write_cache(
        self,
        method: str,
        url: str,
        params: dict[str, Any] | None,
        response: httpx.Response,
    ) -> None:
        path = self._cache_path(method, url, params)
        payload = {
            "status_code": response.status_code,
            "headers": {"content-type": response.headers.get("content-type", "")},
            "body": response.text,
        }
        try:
            path.write_text(json.dumps(payload), encoding="utf-8")
        except OSError as error:
            logger.warning("Could not write HTTP cache entry %s: %s", path, error)
