"""Factory stack packs: pin the exact pack a factory was planned with, and the pack
each release and check run used.

Revision ID: 0021
Revises: 0020
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0021"
down_revision: str | None = "0020"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


TABLES = ("factory_projects", "factory_releases", "factory_ci_runs")


def upgrade() -> None:
    for table in TABLES:
        op.add_column(
            table,
            sa.Column("stack_pack", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        )


def downgrade() -> None:
    for table in reversed(TABLES):
        op.drop_column(table, "stack_pack")
