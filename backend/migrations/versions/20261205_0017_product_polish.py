"""Published snapshots and workspace presence.

Revision ID: 0017
Revises: 0016
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0017"
down_revision: str | None = "0016"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("pages", sa.Column("public_token", sa.String(64), nullable=True))
    op.add_column("pages", sa.Column("public_title", sa.String(500), nullable=True))
    op.add_column("pages", sa.Column("public_content", sa.Text(), nullable=True))
    op.create_unique_constraint("uq_pages_public_token", "pages", ["public_token"])
    op.add_column(
        "workspace_members", sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("workspace_members", "last_seen_at")
    op.drop_constraint("uq_pages_public_token", "pages", type_="unique")
    op.drop_column("pages", "public_content")
    op.drop_column("pages", "public_title")
    op.drop_column("pages", "public_token")
