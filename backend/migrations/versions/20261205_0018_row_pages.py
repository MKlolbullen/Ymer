"""Optional collaborative document bodies for database rows.

Revision ID: 0018
Revises: 0017
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0018"
down_revision: str | None = "0017"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "database_rows",
        sa.Column("body_page_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.create_foreign_key(
        "fk_database_rows_body_page_id_pages",
        "database_rows",
        "pages",
        ["body_page_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_unique_constraint("uq_database_rows_body_page_id", "database_rows", ["body_page_id"])


def downgrade() -> None:
    op.drop_constraint("uq_database_rows_body_page_id", "database_rows", type_="unique")
    op.drop_constraint("fk_database_rows_body_page_id_pages", "database_rows", type_="foreignkey")
    op.drop_column("database_rows", "body_page_id")
