"""Exact-duplicate keys and description hashes for ingest."""

from __future__ import annotations

import hashlib
import re

_NON_WORD = re.compile(r"[^\w\s]", re.UNICODE)
_WHITESPACE = re.compile(r"\s+")


def normalize_dedupe_part(value: str | None) -> str:
    """Lowercase, strip punctuation, and collapse whitespace."""
    if not value:
        return ""
    cleaned = _NON_WORD.sub(" ", value.lower())
    return _WHITESPACE.sub(" ", cleaned).strip()


def make_dedupe_key(company_name: str, title: str, location: str | None) -> str:
    """Stable key: normalized company + title + location, joined by `|`."""
    return "|".join(
        (
            normalize_dedupe_part(company_name),
            normalize_dedupe_part(title),
            normalize_dedupe_part(location),
        )
    )


def hash_description(description_text: str) -> str:
    """SHA-256 hex digest of the cleaned description."""
    return hashlib.sha256(description_text.encode("utf-8")).hexdigest()
