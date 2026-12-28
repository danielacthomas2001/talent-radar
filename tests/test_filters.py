"""S5.3: hard filters, dry-run counts, and location grouping."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import pytest
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from talent_radar.cli import app
from talent_radar.config import get_settings
from talent_radar.db.models import Job, JobStatus, RemoteType, Run
from talent_radar.pipeline.filters import apply_rules, run_filters
from talent_radar.profile import ExperienceBank, load_profile

REPO_ROOT = Path(__file__).resolve().parents[1]
EXAMPLE_PATH = REPO_ROOT / "profile" / "experience_bank.example.yaml"
runner = CliRunner()


@dataclass
class SampleJob:
    title: str
    location: str | None = "New York, NY"
    remote_type: RemoteType = RemoteType.ONSITE
    description_text: str = "Build APIs."
    salary_max: int | None = None


@pytest.fixture
def bank() -> ExperienceBank:
    return load_profile(EXAMPLE_PATH)


def make_job(**overrides: object) -> Job:
    values: dict[str, object] = {
        "company_name": "Acme Labs",
        "source": "greenhouse",
        "source_job_id": "gh-1",
        "url": "https://boards.greenhouse.io/acmelabs/jobs/1",
        "title": "Backend Engineer",
        "location": "New York, NY",
        "remote_type": RemoteType.HYBRID,
        "description_text": "Build APIs.",
        "dedupe_key": "acme labs|backend engineer|new york, ny",
        "description_hash": "a" * 64,
        "status": JobStatus.NEW,
        "is_active": True,
    }
    values.update(overrides)
    return Job(**values)  # type: ignore[arg-type]


def test_title_account_executive_fails(bank: ExperienceBank) -> None:
    result = apply_rules(SampleJob(title="Senior Account Executive"), bank)
    assert result.passed is False
    assert result.rule == "title"


def test_title_software_engineer_passes(bank: ExperienceBank) -> None:
    result = apply_rules(SampleJob(title="Software Engineer, AI Platform"), bank)
    assert result.passed is True


def test_title_staff_engineer_fails(bank: ExperienceBank) -> None:
    result = apply_rules(SampleJob(title="Staff Engineer"), bank)
    assert result.passed is False
    assert result.rule == "title"


def test_title_intern_is_whole_word(bank: ExperienceBank) -> None:
    result = apply_rules(SampleJob(title="Software Engineer, Internal Tools"), bank)
    assert result.passed is True


def test_location_remote_us_and_nyc_or_remote_pass(bank: ExperienceBank) -> None:
    remote = apply_rules(
        SampleJob(title="Backend Engineer", location="Remote (US)", remote_type=RemoteType.REMOTE),
        bank,
    )
    mixed = apply_rules(
        SampleJob(
            title="Backend Engineer", location="NYC or Remote", remote_type=RemoteType.REMOTE
        ),
        bank,
    )
    bare = apply_rules(
        SampleJob(title="Backend Engineer", location="Remote", remote_type=RemoteType.REMOTE),
        bank,
    )
    assert remote.passed and mixed.passed and bare.passed


def _with_locations(bank: ExperienceBank, locations: list[str]) -> ExperienceBank:
    return bank.model_copy(
        update={"preferences": bank.preferences.model_copy(update={"locations": locations})}
    )


def test_named_place_outside_preferences_fails(bank: ExperienceBank) -> None:
    prefs = _with_locations(
        bank, ["New York", "Remote-US", "Miami", "South Florida", "Chicago", "California"]
    )
    for location in ("Stockholm HQ", "Singapore", "US-WA-Bellevue", "Buffalo, NY"):
        result = apply_rules(
            SampleJob(title="Backend Engineer", location=location, remote_type=RemoteType.ONSITE),
            prefs,
        )
        assert result.passed is False, location
        assert result.rule == "location"


def test_vague_and_us_locations_pass(bank: ExperienceBank) -> None:
    for location in ("United States", "N/A", "Remote, USA", "United States (Remote)"):
        result = apply_rules(
            SampleJob(title="Backend Engineer", location=location, remote_type=RemoteType.REMOTE),
            bank,
        )
        assert result.passed is True, location


def test_california_code_is_not_canada(bank: ExperienceBank) -> None:
    prefs = _with_locations(bank, ["California"])
    menlo = apply_rules(
        SampleJob(title="Backend Engineer", location="US-CA-Menlo Park"),
        prefs,
    )
    toronto = apply_rules(
        SampleJob(title="Backend Engineer", location="Toronto, CA"),
        prefs,
    )
    ontario = apply_rules(
        SampleJob(title="Backend Engineer", location="CA-Ontario-Toronto"),
        prefs,
    )
    assert menlo.passed is True
    assert toronto.passed is False
    assert ontario.passed is False


def test_member_of_technical_staff_is_not_dropped_as_staff(bank: ExperienceBank) -> None:
    prefs = bank.preferences.model_copy(
        update={
            "title_include": [*bank.preferences.title_include, "member of technical staff"],
            "title_exclude": [*bank.preferences.title_exclude, "staff"],
        }
    )
    staff_bank = bank.model_copy(update={"preferences": prefs})
    kept = apply_rules(SampleJob(title="Member of Technical Staff, Systems"), staff_bank)
    dropped = apply_rules(SampleJob(title="Staff Software Engineer"), staff_bank)
    assert kept.passed is True
    assert dropped.passed is False
    assert dropped.rule == "title"


def test_soft_five_years_passes_and_firm_five_fails(bank: ExperienceBank) -> None:
    soft = apply_rules(
        SampleJob(
            title="Backend Engineer",
            description_text="You might thrive in this role if you have 5+ years of experience.",
        ),
        bank,
    )
    firm = apply_rules(
        SampleJob(
            title="Backend Engineer",
            description_text="Requirements\n5+ years of experience as a software engineer.",
        ),
        bank,
    )
    assert soft.passed is True
    assert firm.passed is False
    assert firm.rule == "seniority"


def test_location_princeton_fails_for_nyc_only(bank: ExperienceBank) -> None:
    nyc_only = bank.model_copy(
        update={"preferences": bank.preferences.model_copy(update={"locations": ["New York"]})}
    )
    result = apply_rules(
        SampleJob(
            title="Backend Engineer",
            location="on-site Princeton",
            remote_type=RemoteType.ONSITE,
        ),
        nyc_only,
    )
    assert result.passed is False
    assert result.rule == "location"


def test_exclude_phrase_fails(bank: ExperienceBank) -> None:
    result = apply_rules(
        SampleJob(
            title="Backend Engineer",
            description_text="Active clearance required for this role.",
        ),
        bank,
    )
    assert result.passed is False
    assert result.rule == "exclude_phrases"


def test_sponsorship_refusal_passes_for_citizen(bank: ExperienceBank) -> None:
    result = apply_rules(
        SampleJob(
            title="Backend Engineer",
            description_text="We will not sponsor visas.",
        ),
        bank,
    )
    assert result.passed is True


def test_years_rules(bank: ExperienceBank) -> None:
    too_many = apply_rules(
        SampleJob(title="Backend Engineer", description_text="Requires 8+ years of experience."),
        bank,
    )
    ranged = apply_rules(
        SampleJob(
            title="Backend Engineer", description_text="Looking for 3–5 years of experience."
        ),
        bank,
    )
    preferred = apply_rules(
        SampleJob(
            title="Backend Engineer",
            description_text="5+ years preferred, or equivalent experience.",
        ),
        bank,
    )
    assert too_many.passed is False
    assert too_many.rule == "seniority"
    assert ranged.passed is True
    assert preferred.passed is True


def test_preferred_on_the_line_above_does_not_soften_years(bank: ExperienceBank) -> None:
    result = apply_rules(
        SampleJob(
            title="Backend Engineer",
            description_text=(
                "Requirements\nBachelor's degree. Master's preferred but not a requirement.\n"
                "8+ years of experience shipping software."
            ),
        ),
        bank,
    )
    assert result.rule == "seniority"
    assert not result.passed


def test_years_ago_is_not_a_requirement(bank: ExperienceBank) -> None:
    history = apply_rules(
        SampleJob(title="Backend Engineer", description_text="Our team was formed 15+ years ago."),
        bank,
    )
    both = apply_rules(
        SampleJob(
            title="Backend Engineer",
            description_text="Founded 15+ years ago.\nRequirements\n8+ years of experience.",
        ),
        bank,
    )
    assert history.passed is True
    assert both.rule == "seniority"
    assert both.passed is False


@pytest.mark.parametrize(
    "text",
    [
        "Must have:\nAn active secret clearance and the willingness to up level to TS/SCI.",
        "You have:\nActive TS/SCI clearance or equivalent",
        "What We Require\nActive DoD Secret or Top Secret clearance and willingness to upgrade.",
    ],
)
def test_clearance_already_held_fails(bank: ExperienceBank, text: str) -> None:
    result = apply_rules(SampleJob(title="Backend Engineer", description_text=text), bank)
    assert result.passed is False
    assert result.rule == "clearance"


@pytest.mark.parametrize(
    "text",
    [
        "What We Require\nEligibility and willingness to obtain a US Security clearance.",
        "What We Require\nActive US Security clearance or eligibility to obtain one.",
        "Active US Security clearance, or willingness to obtain one, is beneficial.",
        "What We Value\nActive US Security Clearance at or above the Top Secret level",
        "Strong candidates may have:\nAn active secret clearance",
    ],
)
def test_clearance_that_can_be_obtained_passes(bank: ExperienceBank, text: str) -> None:
    assert apply_rules(SampleJob(title="Backend Engineer", description_text=text), bank).passed


def test_specific_sales_phrase_keeps_other_sales_titles(bank: ExperienceBank) -> None:
    for title in ("Forward Deployed Engineer (Post-Sales)", "Software Engineer, Sales Platform"):
        assert apply_rules(SampleJob(title=title), bank).passed, title
    for title in ("Enterprise Sales Engineer", "Account Engineer", "Software Engineer, Internship"):
        assert apply_rules(SampleJob(title=title), bank).rule == "title", title


def test_salary_below_floor_fails(bank: ExperienceBank) -> None:
    prefs = bank.preferences.model_copy(update={"min_base_salary": 100_000})
    paid = bank.model_copy(update={"preferences": prefs})
    result = apply_rules(SampleJob(title="Backend Engineer", salary_max=90_000), paid)
    hourly = apply_rules(SampleJob(title="Backend Engineer", salary_max=80), paid)
    unknown = apply_rules(SampleJob(title="Backend Engineer", salary_max=None), paid)
    assert result.passed is False
    assert result.rule == "salary"
    assert hourly.passed is True
    assert unknown.passed is True


@pytest.mark.db
def test_three_locations_leave_one_canonical(db_session: Session, bank: ExperienceBank) -> None:
    jobs = [
        make_job(source_job_id="ny", location="New York, NY", dedupe_key="acme|eng|ny"),
        make_job(source_job_id="remote", location="Remote (US)", dedupe_key="acme|eng|remote"),
        make_job(source_job_id="sf", location="Remote", dedupe_key="acme|eng|sf"),
    ]
    db_session.add_all(jobs)
    db_session.flush()

    result = run_filters(db_session, bank)

    statuses = {job.source_job_id: job.status for job in jobs}
    assert result.passed == 1
    assert result.duplicate == 2
    assert list(statuses.values()).count(JobStatus.NEW) == 1
    assert list(statuses.values()).count(JobStatus.DUPLICATE) == 2
    canonical = next(job for job in jobs if job.status == JobStatus.NEW)
    for job in jobs:
        if job is canonical:
            continue
        assert job.canonical_job_id == canonical.id


@pytest.mark.db
def test_same_title_with_a_different_description_is_not_grouped(
    db_session: Session, bank: ExperienceBank
) -> None:
    payments = make_job(source_job_id="a", description_text="Build payment ledgers in Python.")
    search = make_job(source_job_id="b", description_text="Tune ranking models for our search.")
    db_session.add_all([payments, search])
    db_session.flush()

    result = run_filters(db_session, bank)

    assert result.duplicate == 0
    assert payments.status == search.status == JobStatus.NEW


@pytest.mark.db
def test_city_posted_after_scoring_joins_the_scored_job(
    db_session: Session, bank: ExperienceBank
) -> None:
    scored = make_job(source_job_id="sf", status=JobStatus.SCORED)
    gone = make_job(
        source_job_id="gone", title="Data Engineer", status=JobStatus.SCORED, is_active=False
    )
    later = make_job(source_job_id="ny")
    reposted = make_job(source_job_id="data-ny", title="Data Engineer")
    db_session.add_all([scored, gone, later, reposted])
    db_session.flush()

    result = run_filters(db_session, bank)

    assert result.duplicate == 1
    assert later.status == JobStatus.DUPLICATE
    assert later.canonical_job_id == scored.id
    assert scored.status == JobStatus.SCORED
    assert reposted.status == JobStatus.NEW


@pytest.mark.db
def test_filter_run_is_marked_finished(db_session: Session, bank: ExperienceBank) -> None:
    result = run_filters(db_session, bank)
    run = db_session.get(Run, result.run_id)
    assert run is not None
    assert run.finished_at is not None


@pytest.mark.db
def test_filtered_jobs_store_rule_reason(db_session: Session, bank: ExperienceBank) -> None:
    job = make_job(title="Senior Account Executive", source_job_id="sales")
    db_session.add(job)
    db_session.flush()

    run_filters(db_session, bank)

    assert job.status == JobStatus.FILTERED_OUT
    assert job.status_reason is not None
    assert job.status_reason.startswith("title:")


@pytest.mark.db
def test_refilter_returns_jobs_to_new(db_session: Session, bank: ExperienceBank) -> None:
    job = make_job(title="Backend Engineer", source_job_id="keep")
    db_session.add(job)
    db_session.flush()
    job.status = JobStatus.FILTERED_OUT
    job.status_reason = "title: old"
    db_session.flush()

    result = run_filters(db_session, bank, refilter=True)

    assert result.refiltered == 1
    assert job.status == JobStatus.NEW


@pytest.mark.db
def test_dry_run_cli_prints_rule_counts(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    job = make_job(title="Senior Account Executive", source_job_id="cli-sales")
    db_session.add(job)
    db_session.flush()

    @contextmanager
    def fake_scope():
        yield db_session

    get_settings.cache_clear()
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@localhost:5432/db")
    monkeypatch.setenv("PROFILE_PATH", str(EXAMPLE_PATH))
    monkeypatch.setattr("talent_radar.cli.session_scope", fake_scope)

    result = runner.invoke(app, ["score", "--dry-run"])
    get_settings.cache_clear()

    assert result.exit_code == 0
    assert "score dry-run" in result.output
    assert "title" in result.output
    assert job.status == JobStatus.NEW
