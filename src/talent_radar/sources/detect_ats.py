"""Detect Greenhouse, Lever, or Ashby boards from a careers or board URL.

Looks at the pasted URL first, then at links in the fetched HTML. A pattern match
is confirmed only when the public board API accepts the slug. Workday and other
ATSs are out of scope and reported as unknown.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Any
from urllib.parse import parse_qs, urljoin, urlsplit

from talent_radar.sources.http import HttpClient, HttpError

UNKNOWN_ATS_MESSAGE = "unknown / unsupported ATS"

_GREENHOUSE_HOSTS = {
    "boards.greenhouse.io",
    "job-boards.greenhouse.io",
    "boards-api.greenhouse.io",
}
_LEVER_HOSTS = {"jobs.lever.co", "api.lever.co"}
_ASHBY_HOSTS = {"jobs.ashbyhq.com", "api.ashbyhq.com"}

_URL_IN_TEXT = re.compile(r"https?://[^\s\"'<>]+", re.IGNORECASE)


@dataclass(frozen=True)
class AtsMatch:
    ats_type: str
    ats_slug: str
    name: str
    careers_url: str


@dataclass(frozen=True)
class _Candidate:
    ats_type: str
    ats_slug: str


class _LinkCollector(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.links: list[str] = []
        self.title_parts: list[str] = []
        self._in_title = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "title":
            self._in_title = True
        if tag in {"a", "link", "iframe", "script"}:
            href = dict(attrs).get("href") or dict(attrs).get("src")
            if href:
                self.links.append(href)

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self._in_title = False

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title_parts.append(data)


def detect_ats(url: str, http: HttpClient) -> list[AtsMatch]:
    """Return confirmed ATS matches for `url`, or an empty list if none are found."""
    candidates = candidates_from_url(url)
    page_name: str | None = None

    if not candidates:
        html = _fetch_html(url, http)
        if html is None:
            return []
        page_name = _name_from_html(html)
        candidates = candidates_from_html(html, base_url=url)

    matches: list[AtsMatch] = []
    seen: set[tuple[str, str]] = set()
    for candidate in candidates:
        key = (candidate.ats_type, candidate.ats_slug)
        if key in seen:
            continue
        seen.add(key)
        if not _confirm_board(candidate, http):
            continue
        matches.append(
            AtsMatch(
                ats_type=candidate.ats_type,
                ats_slug=candidate.ats_slug,
                name=_usable_name(page_name) or _name_from_slug(candidate.ats_slug),
                careers_url=url,
            )
        )
    return matches


def candidates_from_url(url: str) -> list[_Candidate]:
    candidate = _candidate_from_url(url)
    return [candidate] if candidate is not None else []


def candidates_from_html(html: str, *, base_url: str) -> list[_Candidate]:
    parser = _LinkCollector()
    parser.feed(html)
    parser.close()

    found: list[_Candidate] = []
    seen: set[tuple[str, str]] = set()
    raw_urls = [*parser.links, *_URL_IN_TEXT.findall(html)]
    for raw in raw_urls:
        absolute = urljoin(base_url, raw)
        candidate = _candidate_from_url(absolute)
        if candidate is None:
            continue
        key = (candidate.ats_type, candidate.ats_slug)
        if key in seen:
            continue
        seen.add(key)
        found.append(candidate)
    return found


def format_yaml_snippets(matches: list[AtsMatch]) -> str:
    blocks = []
    for match in matches:
        blocks.append(
            "\n".join(
                [
                    f"- name: {match.name}",
                    f"  ats_type: {match.ats_type}",
                    f"  ats_slug: {match.ats_slug}",
                    f"  careers_url: {match.careers_url}",
                ]
            )
        )
    return "\n".join(blocks)


def _candidate_from_url(url: str) -> _Candidate | None:
    parts = urlsplit(url)
    host = parts.netloc.lower().removeprefix("www.")
    path = [segment for segment in parts.path.split("/") if segment]
    query = parse_qs(parts.query)

    if host in _GREENHOUSE_HOSTS or host.endswith(".greenhouse.io"):
        slug = _greenhouse_slug(host, path, query)
        return _Candidate("greenhouse", slug) if slug else None
    if host in _LEVER_HOSTS or host.endswith(".lever.co"):
        slug = _lever_slug(host, path)
        return _Candidate("lever", slug) if slug else None
    if host in _ASHBY_HOSTS or host.endswith(".ashbyhq.com"):
        slug = _ashby_slug(host, path)
        return _Candidate("ashby", slug) if slug else None
    return None


def _greenhouse_slug(host: str, path: list[str], query: dict[str, list[str]]) -> str | None:
    if "for" in query and query["for"]:
        return query["for"][0]
    if host == "boards-api.greenhouse.io":
        # /v1/boards/{slug}/jobs
        if len(path) >= 3 and path[0] == "v1" and path[1] == "boards":
            return path[2]
        return None
    if path and path[0] not in {"embed", "v1"}:
        return path[0]
    return None


def _lever_slug(host: str, path: list[str]) -> str | None:
    if host == "api.lever.co":
        # /v0/postings/{slug}
        if len(path) >= 3 and path[0] == "v0" and path[1] == "postings":
            return path[2]
        return None
    return path[0] if path else None


def _ashby_slug(host: str, path: list[str]) -> str | None:
    if host == "api.ashbyhq.com":
        # /posting-api/job-board/{slug}
        if len(path) >= 3 and path[0] == "posting-api" and path[1] == "job-board":
            return path[2]
        return None
    return path[0] if path else None


def _fetch_html(url: str, http: HttpClient) -> str | None:
    try:
        response = http.get(url)
    except HttpError:
        return None
    if response.status_code != 200:
        return None
    return response.text


def _confirm_board(candidate: _Candidate, http: HttpClient) -> bool:
    try:
        if candidate.ats_type == "greenhouse":
            response = http.get(
                f"https://boards-api.greenhouse.io/v1/boards/{candidate.ats_slug}/jobs"
            )
            return response.status_code == 200 and _has_jobs_list(response.json())
        if candidate.ats_type == "lever":
            response = http.get(
                f"https://api.lever.co/v0/postings/{candidate.ats_slug}",
                params={"mode": "json"},
            )
            return response.status_code == 200 and isinstance(response.json(), list)
        if candidate.ats_type == "ashby":
            response = http.get(
                f"https://api.ashbyhq.com/posting-api/job-board/{candidate.ats_slug}"
            )
            return response.status_code == 200 and _has_jobs_list(response.json())
    except (HttpError, ValueError):
        return False
    return False


def _has_jobs_list(payload: Any) -> bool:
    return isinstance(payload, dict) and isinstance(payload.get("jobs"), list)


_GENERIC_PAGE_NAMES = {
    "careers",
    "jobs",
    "job openings",
    "open positions",
    "open roles",
    "join us",
    "work with us",
}


def _name_from_html(html: str) -> str | None:
    parser = _LinkCollector()
    parser.feed(html)
    parser.close()
    title = " ".join(part.strip() for part in parser.title_parts if part.strip())
    if not title:
        return None
    for suffix in (" Careers", " Jobs", " Job Openings", " Open Positions"):
        if title.endswith(suffix):
            title = title[: -len(suffix)].strip()
    return _usable_name(title)


def _usable_name(name: str | None) -> str | None:
    if not name:
        return None
    cleaned = name.strip()
    if cleaned.lower() in _GENERIC_PAGE_NAMES:
        return None
    return cleaned


def _name_from_slug(slug: str) -> str:
    return slug.replace("-", " ").replace("_", " ").strip().title()
