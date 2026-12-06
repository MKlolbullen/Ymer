"""Customer portal: an intake form per workspace, customer projects and their events.

Revision ID: 0020
Revises: 0019
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0020"
down_revision: str | None = "0019"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UUID = postgresql.UUID(as_uuid=True)
NOW = sa.text("now()")
NEW_ID = sa.text("gen_random_uuid()")


def upgrade() -> None:
    op.create_table(
        "intake_portals",
        sa.Column("id", UUID, server_default=NEW_ID, nullable=False),
        sa.Column("workspace_id", UUID, nullable=False),
        sa.Column("enabled", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("token", sa.String(length=64), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("intro", sa.Text(), server_default="", nullable=False),
        sa.Column("folder_page_id", UUID, nullable=True),
        sa.Column("created_by_id", UUID, nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=NOW, nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=NOW, nullable=False),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name=op.f("fk_intake_portals_workspace_id_workspaces"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["folder_page_id"],
            ["pages.id"],
            name=op.f("fk_intake_portals_folder_page_id_pages"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["created_by_id"],
            ["users.id"],
            name=op.f("fk_intake_portals_created_by_id_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_intake_portals")),
        sa.UniqueConstraint("workspace_id", name=op.f("uq_intake_portals_workspace_id")),
        sa.UniqueConstraint("token", name=op.f("uq_intake_portals_token")),
    )
    op.create_table(
        "customer_projects",
        sa.Column("id", UUID, server_default=NEW_ID, nullable=False),
        sa.Column("workspace_id", UUID, nullable=False),
        sa.Column("factory_id", UUID, nullable=False),
        sa.Column("spec_page_id", UUID, nullable=True),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("email", sa.String(length=320), nullable=False),
        sa.Column("company", sa.String(length=200), nullable=True),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("decline_reason", sa.Text(), nullable=True),
        sa.Column("access_hash", sa.String(length=64), nullable=True),
        sa.Column("access_issued_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("require_signoff", sa.Boolean(), server_default="true", nullable=False),
        sa.Column("signed_brief_page_id", UUID, nullable=True),
        sa.Column("signed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=NOW, nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=NOW, nullable=False),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name=op.f("fk_customer_projects_workspace_id_workspaces"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["factory_id"],
            ["factory_projects.page_id"],
            name=op.f("fk_customer_projects_factory_id_factory_projects"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["spec_page_id"],
            ["pages.id"],
            name=op.f("fk_customer_projects_spec_page_id_pages"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["signed_brief_page_id"],
            ["pages.id"],
            name=op.f("fk_customer_projects_signed_brief_page_id_pages"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_customer_projects")),
        sa.UniqueConstraint("factory_id", name=op.f("uq_customer_projects_factory_id")),
        sa.UniqueConstraint("access_hash", name=op.f("uq_customer_projects_access_hash")),
    )
    op.create_index("ix_customer_projects_workspace_id", "customer_projects", ["workspace_id"])
    op.create_table(
        "customer_events",
        sa.Column("id", UUID, server_default=NEW_ID, nullable=False),
        sa.Column("project_id", UUID, nullable=False),
        sa.Column("kind", sa.String(length=30), nullable=False),
        sa.Column("author", sa.String(length=10), nullable=False),
        sa.Column("user_id", UUID, nullable=True),
        sa.Column("body", sa.Text(), server_default="", nullable=False),
        sa.Column("release_number", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=NOW, nullable=False),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["customer_projects.id"],
            name=op.f("fk_customer_events_project_id_customer_projects"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_customer_events_user_id_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_customer_events")),
    )
    op.create_index(
        "ix_customer_events_project_id", "customer_events", ["project_id", "created_at"]
    )


def downgrade() -> None:
    op.drop_table("customer_events")
    op.drop_table("customer_projects")
    op.drop_table("intake_portals")
