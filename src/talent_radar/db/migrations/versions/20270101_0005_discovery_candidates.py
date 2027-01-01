"""Discovery candidates: companies that could join the watchlist.

Revision ID: 0005
Revises: 0004
Create Date: 2027-01-01
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "discovery_candidates",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("website", sa.Text(), nullable=True),
        sa.Column("website_domain", sa.Text(), nullable=True),
        sa.Column("careers_url", sa.Text(), nullable=True),
        sa.Column("ats_type", sa.String(32), nullable=True),
        sa.Column("ats_slug", sa.Text(), nullable=True),
        sa.Column("discovered_via", sa.Text(), nullable=False),
        sa.Column("team_size", sa.Integer(), nullable=True),
        sa.Column("locations", postgresql.JSONB(), nullable=True),
        sa.Column("is_hiring", sa.Boolean(), nullable=True),
        sa.Column("raw_metadata", postgresql.JSONB(), nullable=False),
        sa.Column("status", sa.String(32), server_default="new", nullable=False),
        sa.Column("last_probed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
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
        sa.PrimaryKeyConstraint("id", name=op.f("pk_discovery_candidates")),
        sa.UniqueConstraint("website_domain", name=op.f("uq_discovery_candidates_website_domain")),
        sa.CheckConstraint(
            "ats_type IN ('greenhouse', 'lever', 'ashby')",
            name=op.f("ck_discovery_candidates_ats_type"),
        ),
        sa.CheckConstraint(
            "status IN ('new', 'probed', 'promoted', 'rejected', 'unsupported_ats')",
            name=op.f("ck_discovery_candidates_status"),
        ),
    )
    op.create_index(op.f("ix_discovery_candidates_status"), "discovery_candidates", ["status"])


def downgrade() -> None:
    op.drop_index(op.f("ix_discovery_candidates_status"), table_name="discovery_candidates")
    op.drop_table("discovery_candidates")
