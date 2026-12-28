"""HTML cleaning and location normalization helpers for source adapters."""

from __future__ import annotations

import re
from dataclasses import dataclass
from html.parser import HTMLParser

from talent_radar.db.models import RemoteType

_WHITESPACE = re.compile(r"\s+")
_REMOTE_HINT = re.compile(
    r"\b(remote|work[\s-]?from[\s-]?home|wfh|distributed|anywhere)\b",
    re.IGNORECASE,
)
_HYBRID_HINT = re.compile(r"\bhybrid\b", re.IGNORECASE)
_ONSITE_HINT = re.compile(
    r"\b(on[\s-]?site|in[\s-]?office|office[\s-]?based)\b",
    re.IGNORECASE,
)
# Common city / metro spellings we want to keep consistent in location strings.
_LOCATION_ALIASES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bnew\s*york(?:\s*city)?\b|\bnyc\b", re.IGNORECASE), "New York"),
    (re.compile(r"\bsan\s*francisco\b|\bsf\b", re.IGNORECASE), "San Francisco"),
    # Only capital "LA", and not "New Orleans, LA" (Louisiana) or "LA JOLLA".
    (
        re.compile(r"(?i:\blos\s*angeles\b)|(?<!,)(?<!, )\bLA\b(?! [A-Z]{2})"),
        "Los Angeles",
    ),
    (re.compile(r"\bremote\b", re.IGNORECASE), "Remote"),
)


class _HTMLTextExtractor(HTMLParser):
    """Collect visible text from HTML, dropping script/style content."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._chunks: list[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"script", "style", "noscript"}:
            self._skip_depth += 1
            return
        if tag in {"br", "p", "div", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6"}:
            self._chunks.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style", "noscript"} and self._skip_depth:
            self._skip_depth -= 1
            return
        if tag in {"p", "div", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6"}:
            self._chunks.append("\n")

    def handle_data(self, data: str) -> None:
        if self._skip_depth:
            return
        self._chunks.append(data)

    def text(self) -> str:
        return "".join(self._chunks)


def html_to_text(html: str) -> str:
    """Strip tags from HTML and collapse whitespace into readable plain text."""
    if not html:
        return ""
    parser = _HTMLTextExtractor()
    parser.feed(html)
    parser.close()
    lines = [_WHITESPACE.sub(" ", line).strip() for line in parser.text().splitlines()]
    return "\n".join(line for line in lines if line)


@dataclass(frozen=True)
class NormalizedLocation:
    """Cleaned location label plus a best-effort remote/hybrid/onsite guess."""

    location: str | None
    remote_type: RemoteType


def normalize_location(raw: str | None) -> NormalizedLocation:
    """Detect remote/hybrid hints and normalize common city names (e.g. NYC → New York)."""
    if raw is None:
        return NormalizedLocation(location=None, remote_type=RemoteType.UNKNOWN)

    cleaned = _WHITESPACE.sub(" ", raw).strip(" ,;")
    if not cleaned:
        return NormalizedLocation(location=None, remote_type=RemoteType.UNKNOWN)

    remote_type = _infer_remote_type(cleaned)
    display = cleaned
    for pattern, replacement in _LOCATION_ALIASES:
        display = pattern.sub(replacement, display)
    display = _WHITESPACE.sub(" ", display).strip(" ,;")
    return NormalizedLocation(location=display or None, remote_type=remote_type)


def _infer_remote_type(text: str) -> RemoteType:
    has_remote = bool(_REMOTE_HINT.search(text))
    has_hybrid = bool(_HYBRID_HINT.search(text))
    has_onsite = bool(_ONSITE_HINT.search(text))

    if has_hybrid or (has_remote and has_onsite):
        return RemoteType.HYBRID
    if has_remote:
        return RemoteType.REMOTE
    if has_onsite:
        return RemoteType.ONSITE
    # Bare city / office string with no remote wording → treat as onsite.
    if any(pattern.search(text) for pattern, _ in _LOCATION_ALIASES[:3]):
        return RemoteType.ONSITE
    return RemoteType.UNKNOWN
