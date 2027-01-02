"""ORM models. Columns follow PROJECT_PLAN.md §6.

Enum-like columns are `VARCHAR` with a `CHECK` constraint (no native Postgres enums), so
adding a value only needs a migration that replaces the constraint.
"""

from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any, get_args

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    Integer,
    MetaData,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from talent_radar.config import ATSType

NAMING_CONVENTION = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


class JobStatus(StrEnum):
    """Every status in the PROJECT_PLAN.md §4 transition table, and nothing else."""

    NEW = "new"
    FILTERED_OUT = "filtered_out"
    DUPLICATE = "duplicate"
    SCORED = "scored"
    ERRORED = "errored"
    SHORTLISTED = "shortlisted"
    DRAFT_READY = "draft_ready"
    APPROVED = "approved"
    APPLIED = "applied"
    REPLIED = "replied"
    FOLLOW_UP_DUE = "follow_up_due"
    CLOSED = "closed"


class RemoteType(StrEnum):
    REMOTE = "remote"
    HYBRID = "hybrid"
    ONSITE = "onsite"
    UNKNOWN = "unknown"


class PollTier(StrEnum):
    HOT = "hot"
    COLD = "cold"


class CandidateStatus(StrEnum):
    NEW = "new"
    PROBED = "probed"
    PROMOTED = "promoted"
    REJECTED = "rejected"
    UNSUPPORTED_ATS = "unsupported_ats"


class FitDecision(StrEnum):
    APPLY = "apply"
    MAYBE = "maybe"
    SKIP = "skip"


class LevelEstimate(StrEnum):
    INTERN = "intern"
    NEW_GRAD = "new_grad"
    JUNIOR = "junior"
    MID = "mid"
    SENIOR_PLUS = "senior+"


class DraftType(StrEnum):
    RESUME = "resume"
    OUTREACH = "outreach"


class DraftStatus(StrEnum):
    DRAFT = "draft"
    APPROVED = "approved"
    REJECTED = "rejected"


class RunKind(StrEnum):
    INGEST = "ingest"
    SCORE = "score"
    DIGEST = "digest"
    RUN = "run"
    DISCOVER = "discover"


class LabelSplit(StrEnum):
    DEV = "dev"
    HOLDOUT = "holdout"


class LabelSampledFrom(StrEnum):
    SCORED = "scored"
    FILTERED_OUT = "filtered_out"


def str_enum(enum_class: type[StrEnum], name: str) -> Enum:
    """A `VARCHAR(32)` column type storing the enum's values, guarded by a `CHECK` constraint."""
    return Enum(
        enum_class,
        name=name,
        native_enum=False,
        create_constraint=True,
        length=32,
        validate_strings=True,
        values_callable=lambda members: [member.value for member in members],
    )


class Company(Base):
    """A company on the runtime watchlist (DB is source of truth after seed import).

    `config/companies.yaml` is only the seed / pinned list; import (S2.5) upserts into this
    table. Companies mentioned only in Hacker News or alert emails get no row here — those
    jobs leave `jobs.company_id` null and carry the name in `jobs.company_name`.
    """

    __tablename__ = "companies"
    __table_args__ = (
        UniqueConstraint("ats_type", "ats_slug"),
        CheckConstraint(
            "ats_type IN ({})".format(", ".join(f"'{value}'" for value in get_args(ATSType))),
            name="ats_type",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(Text)
    ats_type: Mapped[str] = mapped_column(String(32))
    ats_slug: Mapped[str] = mapped_column(Text)
    careers_url: Mapped[str] = mapped_column(Text)
    notes: Mapped[str | None] = mapped_column(Text)
    pinned: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    discovered_via: Mapped[str] = mapped_column(Text, default="seed", server_default="seed")
    priority: Mapped[int] = mapped_column(Integer, default=100, server_default="100", index=True)
    team_size: Mapped[int | None] = mapped_column(Integer)  # from discovery; null if unknown
    last_matched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_polled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    poll_tier: Mapped[PollTier] = mapped_column(
        str_enum(PollTier, "poll_tier"),
        default=PollTier.HOT,
        server_default="hot",
        index=True,
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class DiscoveryCandidate(Base):
    """A company that could join the watchlist. Never polled or scored (S16.1).

    `website_domain` is the host of `website` in lower case without `www.`, and identifies the
    company. `raw_metadata` holds each source's own entry under that source's name, e.g. `yc`.
    """

    __tablename__ = "discovery_candidates"
    __table_args__ = (
        UniqueConstraint("website_domain"),
        CheckConstraint(
            "ats_type IN ({})".format(", ".join(f"'{value}'" for value in get_args(ATSType))),
            name="ats_type",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(Text)
    website: Mapped[str | None] = mapped_column(Text)
    website_domain: Mapped[str | None] = mapped_column(Text)
    careers_url: Mapped[str | None] = mapped_column(Text)
    ats_type: Mapped[str | None] = mapped_column(String(32))
    ats_slug: Mapped[str | None] = mapped_column(Text)
    discovered_via: Mapped[str] = mapped_column(Text)
    team_size: Mapped[int | None] = mapped_column(Integer)
    locations: Mapped[list[str] | None] = mapped_column(JSONB(none_as_null=True))
    is_hiring: Mapped[bool | None] = mapped_column(Boolean)
    raw_metadata: Mapped[dict[str, Any]] = mapped_column(JSONB)
    status: Mapped[CandidateStatus] = mapped_column(
        str_enum(CandidateStatus, "status"),
        default=CandidateStatus.NEW,
        server_default="new",
        index=True,
    )
    # The latest successful probe (S16.2). `probe_error` is set if a later attempt failed.
    last_probed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    board_guessed: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    match_count: Mapped[int | None] = mapped_column(Integer)
    matching_roles: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONB(none_as_null=True))
    probe_error: Mapped[str | None] = mapped_column(Text)
    notes: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class Job(Base):
    """One posting from one source.

    `company_id` is set only for watchlist companies (null for Hacker News and email jobs) and
    is set to null if the company row is deleted. `canonical_job_id` points a `duplicate` job
    at the job it duplicates, and is set to null if that job is deleted.
    """

    __tablename__ = "jobs"
    __table_args__ = (UniqueConstraint("source", "source_job_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    company_id: Mapped[int | None] = mapped_column(ForeignKey("companies.id", ondelete="SET NULL"))
    company_name: Mapped[str] = mapped_column(Text)
    source: Mapped[str] = mapped_column(String(64))
    source_job_id: Mapped[str] = mapped_column(Text)
    url: Mapped[str] = mapped_column(Text)
    title: Mapped[str] = mapped_column(Text)
    location: Mapped[str | None] = mapped_column(Text)
    remote_type: Mapped[RemoteType] = mapped_column(
        str_enum(RemoteType, "remote_type"), default=RemoteType.UNKNOWN, server_default="unknown"
    )
    salary_min: Mapped[int | None] = mapped_column(Integer)
    salary_max: Mapped[int | None] = mapped_column(Integer)
    description_text: Mapped[str] = mapped_column(Text)
    posted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    first_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), index=True
    )
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    dedupe_key: Mapped[str] = mapped_column(Text, index=True)
    description_hash: Mapped[str] = mapped_column(String(64))
    canonical_job_id: Mapped[int | None] = mapped_column(ForeignKey("jobs.id", ondelete="SET NULL"))
    status: Mapped[JobStatus] = mapped_column(
        str_enum(JobStatus, "status"), default=JobStatus.NEW, server_default="new", index=True
    )
    status_reason: Mapped[str | None] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class Assessment(Base):
    """LLM fit assessment for a job. Multiple rows per job are allowed (`--rescore`).

    Cascade: deleting the job deletes its assessments.
    """

    __tablename__ = "assessments"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"))
    model: Mapped[str] = mapped_column(Text)
    prompt_version: Mapped[str] = mapped_column(String(64))
    fit_score: Mapped[int] = mapped_column(Integer)
    decision: Mapped[FitDecision] = mapped_column(str_enum(FitDecision, "decision"))
    # What the model reported, after checks. Score and decision can be recomputed from it.
    evidence: Mapped[Any | None] = mapped_column(JSONB)
    decision_reasons: Mapped[Any | None] = mapped_column(JSONB)
    matches: Mapped[Any] = mapped_column(JSONB)
    gaps: Mapped[Any] = mapped_column(JSONB)
    red_flags: Mapped[Any] = mapped_column(JSONB)
    level_estimate: Mapped[LevelEstimate] = mapped_column(str_enum(LevelEstimate, "level_estimate"))
    reasoning: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    tokens_in: Mapped[int] = mapped_column(Integer)
    tokens_out: Mapped[int] = mapped_column(Integer)
    cost_usd: Mapped[Decimal] = mapped_column(Numeric(12, 6))


class Draft(Base):
    """Tailored resume or outreach draft for a job, with verifier report and overrides.

    Cascade: deleting the job deletes its drafts.
    """

    __tablename__ = "drafts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"))
    type: Mapped[DraftType] = mapped_column(str_enum(DraftType, "type"))
    content: Mapped[Any] = mapped_column(JSONB)
    rendered_path: Mapped[str | None] = mapped_column(Text)
    verifier_report: Mapped[Any | None] = mapped_column(JSONB)
    status: Mapped[DraftStatus] = mapped_column(
        str_enum(DraftStatus, "status"), default=DraftStatus.DRAFT, server_default="draft"
    )
    rejection_reason: Mapped[str | None] = mapped_column(Text)
    human_edited: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    overrides: Mapped[Any | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class Application(Base):
    """Record that I applied to a job myself (the system never submits).

    Cascade: deleting the job deletes its application rows.
    """

    __tablename__ = "applications"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"))
    applied_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    channel: Mapped[str] = mapped_column(Text)
    contact_name: Mapped[str | None] = mapped_column(Text)
    last_contact_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    next_follow_up_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    notes: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class Run(Base):
    """One pipeline run (ingest, score, digest, full `run`, or discover)."""

    __tablename__ = "runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    kind: Mapped[RunKind] = mapped_column(str_enum(RunKind, "kind"))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    counts: Mapped[Any | None] = mapped_column(JSONB)
    errors: Mapped[Any | None] = mapped_column(JSONB)
    total_cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(12, 6))


class Label(Base):
    """My apply/maybe/skip label for a job (one per job; used by fit evals).

    Cascade: deleting the job deletes its label.
    """

    __tablename__ = "labels"

    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"), primary_key=True)
    my_decision: Mapped[FitDecision] = mapped_column(str_enum(FitDecision, "my_decision"))
    notes: Mapped[str | None] = mapped_column(Text)
    split: Mapped[LabelSplit] = mapped_column(str_enum(LabelSplit, "split"))
    sampled_from: Mapped[LabelSampledFrom] = mapped_column(
        str_enum(LabelSampledFrom, "sampled_from")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class LlmCall(Base):
    """One LLM (or embeddings) attempt, for cost tracking and observability.

    Cascade: deleting the job or run sets `job_id` / `run_id` to null so cost history survives.
    """

    __tablename__ = "llm_calls"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    stage: Mapped[str] = mapped_column(String(64))
    model: Mapped[str] = mapped_column(Text)
    prompt_version: Mapped[str | None] = mapped_column(String(64))
    tokens_in: Mapped[int] = mapped_column(Integer)
    tokens_out: Mapped[int] = mapped_column(Integer)
    cached_tokens: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    latency_ms: Mapped[int] = mapped_column(Integer)
    cost_usd: Mapped[Decimal] = mapped_column(Numeric(12, 6))
    success: Mapped[bool] = mapped_column(Boolean)
    error: Mapped[str | None] = mapped_column(Text)
    job_id: Mapped[int | None] = mapped_column(ForeignKey("jobs.id", ondelete="SET NULL"))
    run_id: Mapped[int | None] = mapped_column(ForeignKey("runs.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
