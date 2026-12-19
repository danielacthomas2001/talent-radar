"""Job source adapters and shared HTTP / text helpers."""

from talent_radar.sources.base import JobPosting, RawJob, SourceAdapter
from talent_radar.sources.http import HttpClient, HttpError
from talent_radar.sources.text import NormalizedLocation, html_to_text, normalize_location

__all__ = [
    "HttpClient",
    "HttpError",
    "JobPosting",
    "NormalizedLocation",
    "RawJob",
    "SourceAdapter",
    "html_to_text",
    "normalize_location",
]
