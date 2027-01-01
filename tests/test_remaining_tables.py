"""S1.2: assessments, drafts, applications, runs, labels, llm_calls."""

from datetime import UTC, datetime
from decimal import Decimal

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, inspect, select, text
from sqlalchemy.orm import Session

from talent_radar.db.models import (
    Application,
    Assessment,
    Draft,
    DraftStatus,
    DraftType,
    FitDecision,
    Job,
    JobStatus,
    Label,
    LabelSampledFrom,
    LabelSplit,
    LevelEstimate,
    LlmCall,
    RemoteType,
    Run,
    RunKind,
)

pytestmark = pytest.mark.db

REMAINING_TABLES = {
    "assessments",
    "drafts",
    "applications",
    "runs",
    "labels",
    "llm_calls",
}


def make_job(**overrides: object) -> Job:
    values: dict[str, object] = {
        "company_name": "Acme Labs",
        "source": "greenhouse",
        "source_job_id": "gh-s12",
        "url": "https://boards.greenhouse.io/acmelabs/jobs/12",
        "title": "Backend Engineer",
        "location": "New York, NY",
        "remote_type": RemoteType.HYBRID,
        "description_text": "Build APIs.",
        "dedupe_key": "acme labs|backend engineer|new york, ny",
        "description_hash": "b" * 64,
        "status": JobStatus.NEW,
    }
    values.update(overrides)
    return Job(**values)  # type: ignore[arg-type]


def test_insert_one_row_in_each_remaining_table(db_session: Session) -> None:
    job = make_job()
    db_session.add(job)
    db_session.flush()

    run = Run(
        kind=RunKind.SCORE,
        counts={"scored": 1},
        errors=[],
        total_cost_usd=Decimal("0.012345"),
    )
    db_session.add(run)
    db_session.flush()

    assessment = Assessment(
        job_id=job.id,
        model="test-model",
        prompt_version="assess_v1",
        fit_score=82,
        decision=FitDecision.APPLY,
        matches=[{"requirement": "Python", "fact_ids": ["ct.platform_backend"]}],
        gaps=["No public portfolio link"],
        red_flags=[],
        level_estimate=LevelEstimate.MID,
        reasoning="Strong backend match.",
        tokens_in=1000,
        tokens_out=200,
        cost_usd=Decimal("0.010000"),
    )
    draft = Draft(
        job_id=job.id,
        type=DraftType.RESUME,
        content={"summary": [{"text": "Built APIs.", "source_ids": ["ct.platform_backend"]}]},
        status=DraftStatus.DRAFT,
        overrides={"force": "reason"},
    )
    application = Application(
        job_id=job.id,
        applied_at=datetime(2026, 12, 17, 15, 0, tzinfo=UTC),
        channel="company site",
        contact_name="Recruiter",
        notes="Submitted manually",
    )
    label = Label(
        job_id=job.id,
        my_decision=FitDecision.MAYBE,
        notes="Borderline",
        split=LabelSplit.DEV,
        sampled_from=LabelSampledFrom.SCORED,
    )
    llm_call = LlmCall(
        stage="assess",
        model="test-model",
        prompt_version="assess_v1",
        tokens_in=1000,
        tokens_out=200,
        cached_tokens=50,
        latency_ms=400,
        cost_usd=Decimal("0.010000"),
        success=True,
        job_id=job.id,
        run_id=run.id,
    )
    db_session.add_all([assessment, draft, application, label, llm_call])
    db_session.flush()

    loaded_assessment = db_session.get(Assessment, assessment.id)
    assert loaded_assessment is not None
    assert loaded_assessment.decision == FitDecision.APPLY
    assert loaded_assessment.level_estimate == LevelEstimate.MID
    assert loaded_assessment.matches[0]["fact_ids"] == ["ct.platform_backend"]
    assert loaded_assessment.cost_usd == Decimal("0.010000")

    loaded_draft = db_session.get(Draft, draft.id)
    assert loaded_draft is not None
    assert loaded_draft.type == DraftType.RESUME
    assert loaded_draft.status == DraftStatus.DRAFT
    assert loaded_draft.human_edited is False
    assert loaded_draft.overrides == {"force": "reason"}

    assert db_session.get(Application, application.id) is not None
    assert db_session.get(Run, run.id) is not None

    loaded_label = db_session.get(Label, job.id)
    assert loaded_label is not None
    assert loaded_label.split == LabelSplit.DEV
    assert loaded_label.sampled_from == LabelSampledFrom.SCORED

    loaded_call = db_session.get(LlmCall, llm_call.id)
    assert loaded_call is not None
    assert loaded_call.cached_tokens == 50
    assert loaded_call.run_id == run.id


def test_deleting_job_cascades_and_nulls_llm_call_job_id(db_session: Session) -> None:
    job = make_job(source_job_id="cascade-1")
    db_session.add(job)
    db_session.flush()

    run = Run(kind=RunKind.INGEST)
    db_session.add(run)
    db_session.flush()

    llm_call = LlmCall(
        stage="assess",
        model="m",
        tokens_in=1,
        tokens_out=1,
        latency_ms=10,
        cost_usd=Decimal("0.000001"),
        success=True,
        job_id=job.id,
        run_id=run.id,
    )
    db_session.add_all(
        [
            Assessment(
                job_id=job.id,
                model="m",
                prompt_version="v1",
                fit_score=50,
                decision=FitDecision.SKIP,
                matches=[],
                gaps=[],
                red_flags=[],
                level_estimate=LevelEstimate.JUNIOR,
                reasoning="No.",
                tokens_in=1,
                tokens_out=1,
                cost_usd=Decimal("0.000001"),
            ),
            Draft(job_id=job.id, type=DraftType.OUTREACH, content={"body": "hi"}),
            Application(
                job_id=job.id,
                applied_at=datetime(2026, 12, 1, tzinfo=UTC),
                channel="email",
            ),
            Label(
                job_id=job.id,
                my_decision=FitDecision.SKIP,
                split=LabelSplit.HOLDOUT,
                sampled_from=LabelSampledFrom.FILTERED_OUT,
            ),
            llm_call,
        ]
    )
    db_session.flush()
    call_id = llm_call.id

    db_session.delete(job)
    db_session.flush()
    db_session.expire_all()

    assert db_session.scalar(select(Assessment.id).limit(1)) is None
    assert db_session.scalar(select(Draft.id).limit(1)) is None
    assert db_session.scalar(select(Application.id).limit(1)) is None
    assert db_session.scalar(select(Label.job_id).limit(1)) is None

    surviving = db_session.get(LlmCall, call_id)
    assert surviving is not None
    assert surviving.job_id is None
    assert surviving.run_id == run.id


def test_remaining_tables_migration_roundtrip(alembic_config: Config, db_engine: Engine) -> None:
    """Migration 0003 applies and rolls back cleanly, leaving the DB at head."""

    def table_names() -> set[str]:
        return set(inspect(db_engine).get_table_names())

    assert REMAINING_TABLES.issubset(table_names())

    try:
        command.downgrade(alembic_config, "0002")
        assert REMAINING_TABLES.isdisjoint(table_names())
        assert {"companies", "jobs"}.issubset(table_names())

        command.upgrade(alembic_config, "0003")
        assert REMAINING_TABLES.issubset(table_names())

        with db_engine.connect() as connection:
            jsonb_columns = {
                row[0]
                for row in connection.execute(
                    text(
                        "SELECT table_name || '.' || column_name "
                        "FROM information_schema.columns "
                        "WHERE udt_name = 'jsonb' AND table_schema = 'public'"
                    )
                )
            }
            cascade_fks = {
                row[0]
                for row in connection.execute(
                    text(
                        "SELECT conname FROM pg_constraint "
                        "WHERE contype = 'f' AND confdeltype = 'c' "
                        "AND conname LIKE 'fk_%_job_id_jobs'"
                    )
                )
            }
            set_null_fks = {
                row[0]
                for row in connection.execute(
                    text(
                        "SELECT conname FROM pg_constraint "
                        "WHERE contype = 'f' AND confdeltype = 'n' "
                        "AND conrelid = 'llm_calls'::regclass"
                    )
                )
            }
        assert {
            "assessments.matches",
            "assessments.gaps",
            "assessments.red_flags",
            "drafts.content",
            "drafts.verifier_report",
            "drafts.overrides",
            "runs.counts",
            "runs.errors",
        }.issubset(jsonb_columns)
        assert {
            "fk_assessments_job_id_jobs",
            "fk_drafts_job_id_jobs",
            "fk_applications_job_id_jobs",
            "fk_labels_job_id_jobs",
        }.issubset(cascade_fks)
        assert {
            "fk_llm_calls_job_id_jobs",
            "fk_llm_calls_run_id_runs",
        }.issubset(set_null_fks)
    finally:
        command.upgrade(alembic_config, "head")
