"""HTML cleaning and location normalization helpers."""

import pytest

from talent_radar.db.models import RemoteType
from talent_radar.sources.base import JobPosting, RawJob, SourceAdapter
from talent_radar.sources.text import html_to_text, normalize_location


def test_html_to_text_on_messy_sample() -> None:
    html = """
    <html><head><style>.x { color: red }</style>
    <script>alert('x')</script></head>
    <body>
      <h1>Backend&nbsp;Engineer</h1>
      <p>We build <b>APIs</b> in Python.</p>
      <div>
        <ul>
          <li>Ship features</li>
          <li>Own on-call</li>
        </ul>
      </div>
      <p>Salary: $150k&ndash;$180k</p>
    </body></html>
    """

    text = html_to_text(html)

    assert "alert(" not in text
    assert "color: red" not in text
    assert "Backend Engineer" in text
    assert "We build APIs in Python." in text
    assert "Ship features" in text
    assert "Own on-call" in text
    assert "Salary: $150k–$180k" in text or "Salary: $150k-$180k" in text


def test_html_to_text_empty() -> None:
    assert html_to_text("") == ""


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Remote", "Remote"),
        ("remote - US", "Remote - US"),
        ("Remote US", "Remote US"),
        ("Remote-US", "Remote-US"),
        ("Remote (US)", "Remote (US)"),
    ],
)
def test_normalize_location_remote_keeps_the_country(raw: str, expected: str) -> None:
    result = normalize_location(raw)
    assert result.remote_type == RemoteType.REMOTE
    assert result.location == expected


def test_normalize_location_new_york() -> None:
    result = normalize_location("  NYC, NY  ")
    assert result.remote_type == RemoteType.ONSITE
    assert result.location == "New York, NY"


def test_normalize_location_hybrid() -> None:
    result = normalize_location("New York (Hybrid)")
    assert result.remote_type == RemoteType.HYBRID
    assert result.location == "New York (Hybrid)"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("LA", "Los Angeles"),
        ("LA, CA", "Los Angeles, CA"),
        ("NYC | LA", "New York | Los Angeles"),
        ("NYC or LA", "New York or Los Angeles"),
        ("los angeles, CA", "Los Angeles, CA"),
    ],
)
def test_normalize_location_los_angeles(raw: str, expected: str) -> None:
    result = normalize_location(raw)
    assert result.location == expected
    assert result.remote_type == RemoteType.ONSITE


@pytest.mark.parametrize("raw", ["La Jolla, CA", "LA JOLLA, CA", "New Orleans, LA", "La Paz"])
def test_normalize_location_other_uses_of_la_are_kept(raw: str) -> None:
    result = normalize_location(raw)
    assert result.location == raw
    assert result.remote_type == RemoteType.UNKNOWN


def test_normalize_location_blank() -> None:
    assert normalize_location(None).location is None
    assert normalize_location("   ").remote_type == RemoteType.UNKNOWN


def test_source_adapter_protocol_is_runtime_checkable() -> None:
    class StubAdapter:
        name = "stub"

        def fetch(self) -> list[RawJob]:
            return [RawJob(source="stub", source_job_id="1", payload={"title": "Eng"})]

        def normalize(self, raw: RawJob) -> JobPosting:
            return JobPosting(
                source=raw.source,
                source_job_id=raw.source_job_id,
                company_name="Acme",
                title=raw.payload["title"],
                url="https://example.test/jobs/1",
                description_text="Build things",
            )

    adapter = StubAdapter()
    assert isinstance(adapter, SourceAdapter)
    posting = adapter.normalize(adapter.fetch()[0])
    assert posting.title == "Eng"
    assert posting.company_name == "Acme"
