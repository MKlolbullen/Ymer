"""Portability (roadmap YM-05): release artifacts in object storage, upgrade records on
pushes, and repository imports.

Revision ID: 0033
Revises: 0032
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0033"
down_revision = "0032"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("factory_releases", sa.Column("artifact_key", sa.String(500)))
    op.add_column("factory_releases", sa.Column("artifact_digest", sa.String(80)))
    op.add_column("factory_releases", sa.Column("artifact_size", sa.Integer()))
    op.add_column("factory_releases", sa.Column("file_manifest", postgresql.JSONB()))
    op.add_column("factory_pushes", sa.Column("upgrade", postgresql.JSONB()))
    op.create_table(
        "factory_imports",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column(
            "factory_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("factory_projects.page_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("remote", sa.String(500), nullable=False),
        sa.Column("ref", sa.String(200), nullable=False),
        sa.Column("commit_sha", sa.String(64)),
        sa.Column("tree_digest", sa.String(80)),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("base_release", sa.Integer()),
        sa.Column("details", postgresql.JSONB(), nullable=False, server_default="{}"),
        sa.Column("error", sa.Text()),
        sa.Column(
            "imported_by_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )
    op.create_index("ix_factory_imports_factory_id", "factory_imports", ["factory_id"])


def downgrade() -> None:
    op.drop_index("ix_factory_imports_factory_id", table_name="factory_imports")
    op.drop_table("factory_imports")
    op.drop_column("factory_pushes", "upgrade")
    for column in ("file_manifest", "artifact_size", "artifact_digest", "artifact_key"):
        op.drop_column("factory_releases", column)
