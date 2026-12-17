"""Companies and jobs tables.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-17
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ATS_TYPES = ("greenhouse", "lever", "ashby")
POLL_TIERS = ("hot", "cold")
REMOTE_TYPES = ("remote", "hybrid", "onsite", "unknown")
JOB_STATUSES = (
    "new",
    "filtered_out",
    "duplicate",
    "scored",
    "errored",
    "shortlisted",
    "draft_ready",
    "approved",
    "applied",
    "replied",
    "follow_up_due",
    "closed",
)


def in_list(column: str, values: Sequence[str]) -> str:
    return "{} IN ({})".format(column, ", ".join(f"'{value}'" for value in values))


def upgrade() -> None:
    op.create_table(
        "companies",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("ats_type", sa.String(32), nullable=False),
        sa.Column("ats_slug", sa.Text(), nullable=False),
        sa.Column("careers_url", sa.Text(), nullable=False),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("pinned", sa.Boolean(), server_default="true", nullable=False),
        sa.Column("discovered_via", sa.Text(), server_default="seed", nullable=False),
        sa.Column("priority", sa.Integer(), server_default="100", nullable=False),
        sa.Column("last_matched_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_polled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("poll_tier", sa.String(32), server_default="hot", nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_companies")),
        sa.UniqueConstraint("ats_type", "ats_slug", name=op.f("uq_companies_ats_type_ats_slug")),
        sa.CheckConstraint(in_list("ats_type", ATS_TYPES), name=op.f("ck_companies_ats_type")),
        sa.CheckConstraint(in_list("poll_tier", POLL_TIERS), name=op.f("ck_companies_poll_tier")),
    )
    op.create_index(op.f("ix_companies_poll_tier"), "companies", ["poll_tier"])
    op.create_index(op.f("ix_companies_priority"), "companies", ["priority"])

    op.create_table(
        "jobs",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("company_id", sa.Integer(), nullable=True),
        sa.Column("company_name", sa.Text(), nullable=False),
        sa.Column("source", sa.String(64), nullable=False),
        sa.Column("source_job_id", sa.Text(), nullable=False),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("location", sa.Text(), nullable=True),
        sa.Column("remote_type", sa.String(32), server_default="unknown", nullable=False),
        sa.Column("salary_min", sa.Integer(), nullable=True),
        sa.Column("salary_max", sa.Integer(), nullable=True),
        sa.Column("description_text", sa.Text(), nullable=False),
        sa.Column("posted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "first_seen_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "last_seen_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("is_active", sa.Boolean(), server_default="true", nullable=False),
        sa.Column("dedupe_key", sa.Text(), nullable=False),
        sa.Column("description_hash", sa.String(64), nullable=False),
        sa.Column("canonical_job_id", sa.Integer(), nullable=True),
        sa.Column("status", sa.String(32), server_default="new", nullable=False),
        sa.Column("status_reason", sa.Text(), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_jobs")),
        sa.UniqueConstraint("source", "source_job_id", name=op.f("uq_jobs_source_source_job_id")),
        sa.ForeignKeyConstraint(
            ["company_id"],
            ["companies.id"],
            name=op.f("fk_jobs_company_id_companies"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["canonical_job_id"],
            ["jobs.id"],
            name=op.f("fk_jobs_canonical_job_id_jobs"),
            ondelete="SET NULL",
        ),
        sa.CheckConstraint(in_list("remote_type", REMOTE_TYPES), name=op.f("ck_jobs_remote_type")),
        sa.CheckConstraint(in_list("status", JOB_STATUSES), name=op.f("ck_jobs_status")),
    )
    op.create_index(op.f("ix_jobs_dedupe_key"), "jobs", ["dedupe_key"])
    op.create_index(op.f("ix_jobs_status"), "jobs", ["status"])
    op.create_index(op.f("ix_jobs_first_seen_at"), "jobs", ["first_seen_at"])


def downgrade() -> None:
    op.drop_table("jobs")
    op.drop_table("companies")
