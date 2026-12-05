"""Private navigation preferences and recent page history.

Revision ID: 0019
Revises: 0018
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0019"
down_revision: str | None = "0018"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "personal_pages",
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("page_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("workspace_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("favourite_position", sa.Integer(), nullable=True),
        sa.Column("opened_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("user_id", "page_id", name="pk_personal_pages"),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name="fk_personal_pages_user_id_users", ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["page_id", "workspace_id"],
            ["pages.id", "pages.workspace_id"],
            name="fk_personal_pages_page_same_workspace",
            ondelete="CASCADE",
        ),
    )
    op.create_index(
        "ix_personal_pages_user_workspace", "personal_pages", ["user_id", "workspace_id"]
    )


def downgrade() -> None:
    op.drop_table("personal_pages")
