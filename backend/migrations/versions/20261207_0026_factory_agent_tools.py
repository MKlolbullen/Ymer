"""Factory agent tools: the skills and MCP connectors a factory's builds may use.

Revision ID: 0026
Revises: 0025
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0026"
down_revision: str | None = "0025"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "factory_projects",
        sa.Column("agent_tools", postgresql.JSONB(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("factory_projects", "agent_tools")
