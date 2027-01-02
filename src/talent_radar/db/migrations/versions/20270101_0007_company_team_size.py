"""Team size on watchlist companies.

Revision ID: 0007
Revises: 0006
Create Date: 2027-01-01
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("companies", sa.Column("team_size", sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column("companies", "team_size")
