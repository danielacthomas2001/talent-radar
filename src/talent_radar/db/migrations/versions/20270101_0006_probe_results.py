"""Probe results on discovery candidates.

Revision ID: 0006
Revises: 0005
Create Date: 2027-01-01
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "discovery_candidates",
        sa.Column("board_guessed", sa.Boolean(), server_default="false", nullable=False),
    )
    op.add_column("discovery_candidates", sa.Column("match_count", sa.Integer(), nullable=True))
    op.add_column(
        "discovery_candidates", sa.Column("matching_roles", postgresql.JSONB(), nullable=True)
    )
    op.add_column("discovery_candidates", sa.Column("probe_error", sa.Text(), nullable=True))


def downgrade() -> None:
    for column in ("probe_error", "matching_roles", "match_count", "board_guessed"):
        op.drop_column("discovery_candidates", column)
