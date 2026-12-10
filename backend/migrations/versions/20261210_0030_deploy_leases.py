"""Renewable deployment leases and verified remote generation identity.

Revision ID: 0030
Revises: 0029
"""

import sqlalchemy as sa
from alembic import op

revision = "0030"
down_revision = "0029"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("factory_deployments", sa.Column("lease_owner", sa.String(120)))
    op.add_column(
        "factory_deployments", sa.Column("lease_expires_at", sa.DateTime(timezone=True))
    )
    op.add_column(
        "factory_deployments",
        sa.Column("lease_token", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column("factory_deployments", sa.Column("heartbeat_at", sa.DateTime(timezone=True)))
    op.add_column("factory_deployments", sa.Column("remote_generation", sa.String(36)))


def downgrade() -> None:
    for name in (
        "remote_generation",
        "heartbeat_at",
        "lease_token",
        "lease_expires_at",
        "lease_owner",
    ):
        op.drop_column("factory_deployments", name)
