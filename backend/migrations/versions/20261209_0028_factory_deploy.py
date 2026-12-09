"""Factory deploys: where a factory's app is deployed to, and each deploy of a release.

Revision ID: 0028
Revises: 0027
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0028"
down_revision: str | None = "0027"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "factory_deploy_targets",
        sa.Column("factory_id", sa.UUID(), nullable=False),
        sa.Column("kind", sa.String(length=20), nullable=False),
        sa.Column("name", sa.String(length=63), nullable=True),
        sa.Column("ssh_host", sa.String(length=255), nullable=True),
        sa.Column("ssh_port", sa.Integer(), server_default="22", nullable=False),
        sa.Column("ssh_user", sa.String(length=64), nullable=True),
        sa.Column("ssh_host_key", sa.Text(), nullable=True),
        sa.Column("ssh_key_encrypted", sa.LargeBinary(), nullable=True),
        sa.Column("public_port", sa.Integer(), server_default="8080", nullable=False),
        sa.Column("public_url", sa.String(length=500), nullable=True),
        sa.Column("auto_on_accept", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("updated_by_id", sa.UUID(), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["factory_id"],
            ["factory_projects.page_id"],
            name=op.f("fk_factory_deploy_targets_factory_id_factory_projects"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["updated_by_id"],
            ["users.id"],
            name=op.f("fk_factory_deploy_targets_updated_by_id_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("factory_id", name=op.f("pk_factory_deploy_targets")),
        sa.UniqueConstraint("name", name="uq_factory_deploy_targets_name"),
    )
    op.create_table(
        "factory_deployments",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("factory_id", sa.UUID(), nullable=False),
        sa.Column("release_id", sa.UUID(), nullable=False),
        sa.Column("kind", sa.String(length=20), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("url", sa.String(length=500), nullable=True),
        sa.Column("name", sa.String(length=63), nullable=True),
        sa.Column("host", sa.String(length=20), nullable=True),
        sa.Column("image", sa.String(length=200), nullable=True),
        sa.Column("handle", sa.String(length=200), nullable=True),
        sa.Column("upstream", sa.String(length=500), nullable=True),
        sa.Column("app_port", sa.Integer(), nullable=True),
        sa.Column("static", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("simulated", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("log", sa.Text(), nullable=True),
        sa.Column("started_by_id", sa.UUID(), nullable=True),
        sa.Column("customer_id", sa.UUID(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("claimed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("live_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("stopped_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("stop_reason", sa.String(length=40), nullable=True),
        sa.ForeignKeyConstraint(
            ["customer_id"],
            ["customer_projects.id"],
            name=op.f("fk_factory_deployments_customer_id_customer_projects"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["factory_id"],
            ["factory_projects.page_id"],
            name=op.f("fk_factory_deployments_factory_id_factory_projects"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["release_id"],
            ["factory_releases.id"],
            name=op.f("fk_factory_deployments_release_id_factory_releases"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["started_by_id"],
            ["users.id"],
            name=op.f("fk_factory_deployments_started_by_id_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_factory_deployments")),
    )
    op.create_index(
        "ix_factory_deployments_factory_id", "factory_deployments", ["factory_id"], unique=False
    )
    op.create_index(
        "ix_factory_deployments_status", "factory_deployments", ["status"], unique=False
    )


def downgrade() -> None:
    op.drop_index("ix_factory_deployments_status", table_name="factory_deployments")
    op.drop_index("ix_factory_deployments_factory_id", table_name="factory_deployments")
    op.drop_table("factory_deployments")
    op.drop_table("factory_deploy_targets")
