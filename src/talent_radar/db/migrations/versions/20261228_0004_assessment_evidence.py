"""Store the evidence behind each assessment, so scores can be recomputed without the LLM.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-28
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("assessments", sa.Column("evidence", postgresql.JSONB(), nullable=True))
    op.add_column("assessments", sa.Column("decision_reasons", postgresql.JSONB(), nullable=True))


def downgrade() -> None:
    op.drop_column("assessments", "decision_reasons")
    op.drop_column("assessments", "evidence")
