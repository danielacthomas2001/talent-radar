"""S2.7: ATS detection from URLs and sample careers-page HTML."""

from __future__ import annotations

from typing import Any

import httpx
import pytest
from typer.testing import CliRunner

from talent_radar.cli import app
from talent_radar.sources.detect_ats import (
    UNKNOWN_ATS_MESSAGE,
    candidates_from_html,
    candidates_from_url,
    detect_ats,
    format_yaml_snippets,
)
from talent_radar.sources.http import HttpClient, HttpError

runner = CliRunner()


def mock_http(routes: dict[str, Any]) -> HttpClient:
    def handler(request: httpx.Request) -> httpx.Response:
        key = f"{request.url.host}{request.url.path}"
        if key not in routes:
            return httpx.Response(404, text="missing", request=request)
        payload = routes[key]
        if isinstance(payload, int):
            return httpx.Response(payload, text="error", request=request)
        if isinstance(payload, str):
            return httpx.Response(200, text=payload, request=request)
        return httpx.Response(200, json=payload, request=request)

    return HttpClient(
        transport=httpx.MockTransport(handler),
        min_host_delay_seconds=0,
        backoff_seconds=0,
        max_retries=0,
        sleep=lambda _: None,
    )


@pytest.mark.parametrize(
    ("url", "ats_type", "slug"),
    [
        ("https://boards.greenhouse.io/anthropic", "greenhouse", "anthropic"),
        ("https://job-boards.greenhouse.io/anthropic/jobs/1", "greenhouse", "anthropic"),
        ("https://boards-api.greenhouse.io/v1/boards/anthropic/jobs", "greenhouse", "anthropic"),
        (
            "https://boards.greenhouse.io/embed/job_board?for=anthropic",
            "greenhouse",
            "anthropic",
        ),
        ("https://jobs.lever.co/palantir", "lever", "palantir"),
        ("https://api.lever.co/v0/postings/palantir?mode=json", "lever", "palantir"),
        ("https://jobs.ashbyhq.com/ramp", "ashby", "ramp"),
        ("https://api.ashbyhq.com/posting-api/job-board/ramp", "ashby", "ramp"),
    ],
)
def test_candidates_from_board_urls(url: str, ats_type: str, slug: str) -> None:
    matches = candidates_from_url(url)
    assert len(matches) == 1
    assert matches[0].ats_type == ats_type
    assert matches[0].ats_slug == slug


def test_candidates_from_sample_html_links() -> None:
    html = """
    <html><head><title>Acme Careers</title></head>
    <body>
      <a href="https://boards.greenhouse.io/acme">Open roles</a>
      <iframe src="https://jobs.lever.co/other"></iframe>
      <script src="https://jobs.ashbyhq.com/acme-ashby"></script>
      <a href="/about">About</a>
    </body></html>
    """
    matches = candidates_from_html(html, base_url="https://acme.example/careers")
    assert [(m.ats_type, m.ats_slug) for m in matches] == [
        ("greenhouse", "acme"),
        ("lever", "other"),
        ("ashby", "acme-ashby"),
    ]


def test_detect_confirms_board_and_uses_page_title() -> None:
    html = """
    <html><head><title>Acme Careers</title></head>
    <body><a href="https://boards.greenhouse.io/acme">Jobs</a></body></html>
    """
    http = mock_http(
        {
            "acme.example/careers": html,
            "boards-api.greenhouse.io/v1/boards/acme/jobs": {"jobs": [], "meta": {"total": 0}},
        }
    )
    matches = detect_ats("https://acme.example/careers", http)

    assert len(matches) == 1
    assert matches[0].ats_type == "greenhouse"
    assert matches[0].ats_slug == "acme"
    assert matches[0].name == "Acme"
    assert matches[0].careers_url == "https://acme.example/careers"


def test_generic_page_title_falls_back_to_slug() -> None:
    html = """
    <html><head><title>Careers</title></head>
    <body><a href="https://jobs.lever.co/palantir">Jobs</a></body></html>
    """
    http = mock_http(
        {
            "www.palantir.com/careers/": html,
            "api.lever.co/v0/postings/palantir": [{"id": "1"}],
        }
    )
    matches = detect_ats("https://www.palantir.com/careers/", http)

    assert len(matches) == 1
    assert matches[0].ats_slug == "palantir"
    assert matches[0].name == "Palantir"


def test_unconfirmed_slug_is_rejected() -> None:
    http = mock_http(
        {
            "boards-api.greenhouse.io/v1/boards/not-a-real-board/jobs": 404,
        }
    )
    matches = detect_ats("https://boards.greenhouse.io/not-a-real-board", http)
    assert matches == []


def test_unknown_when_html_has_no_supported_ats() -> None:
    http = mock_http(
        {
            "acme.example/careers": "<html><body><a href='https://acme.example/jobs'>Jobs</a></body></html>",
        }
    )
    assert detect_ats("https://acme.example/careers", http) == []


@pytest.mark.parametrize("answer", [403, 500])
def test_an_unreadable_page_is_not_reported_as_unknown(answer: int) -> None:
    with pytest.raises(HttpError, match=str(answer)):
        detect_ats("https://acme.example/careers", mock_http({"acme.example/careers": answer}))


def test_an_unreachable_board_is_not_reported_as_unknown() -> None:
    http = mock_http({"api.lever.co/v0/postings/acme": 503})
    with pytest.raises(HttpError, match="503"):
        detect_ats("https://jobs.lever.co/acme", http)


def test_cli_says_when_the_site_cannot_be_reached(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(url: str, http: HttpClient) -> None:
        raise HttpError("site is down")

    monkeypatch.setattr("talent_radar.sources.detect_ats.detect_ats", fail)
    result = runner.invoke(app, ["detect-ats", "https://example.com/careers"])
    assert result.exit_code == 1
    assert "site is down" in result.stderr


def test_format_yaml_snippet() -> None:
    from talent_radar.sources.detect_ats import AtsMatch

    text = format_yaml_snippets(
        [
            AtsMatch(
                ats_type="lever",
                ats_slug="palantir",
                name="Palantir",
                careers_url="https://www.palantir.com/careers/",
            )
        ]
    )
    assert "ats_type: lever" in text
    assert "ats_slug: palantir" in text
    assert "careers_url: https://www.palantir.com/careers/" in text


def test_cli_prints_unknown_cleanly(monkeypatch: pytest.MonkeyPatch) -> None:
    import talent_radar.sources.detect_ats as detect_mod

    monkeypatch.setattr(detect_mod, "detect_ats", lambda url, http: [])
    result = runner.invoke(app, ["detect-ats", "https://example.com/careers"])
    assert result.exit_code == 0
    assert UNKNOWN_ATS_MESSAGE in result.output
