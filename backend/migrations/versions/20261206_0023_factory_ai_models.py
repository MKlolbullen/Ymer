"""Factory projects can pick their AI models: one for planning, one for building.

Revision ID: 0023
Revises: 0022
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0023"
down_revision: str | None = "0022"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # {"plan": "<catalog id>", "build": "<catalog id>"}; a missing role uses the person's
    # own model or the server default, as before.
    op.add_column("factory_projects", sa.Column("ai_models", postgresql.JSONB(), nullable=True))


def downgrade() -> None:
    op.drop_column("factory_projects", "ai_models")
