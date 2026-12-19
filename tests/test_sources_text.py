"""HTML cleaning and location normalization helpers."""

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


def test_normalize_location_remote() -> None:
    result = normalize_location("Remote - US")
    assert result.remote_type == RemoteType.REMOTE
    assert result.location == "Remote"


def test_normalize_location_new_york() -> None:
    result = normalize_location("  NYC, NY  ")
    assert result.remote_type == RemoteType.ONSITE
    assert result.location == "New York, NY"


def test_normalize_location_hybrid() -> None:
    result = normalize_location("New York (Hybrid)")
    assert result.remote_type == RemoteType.HYBRID
    assert result.location == "New York (Hybrid)"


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
