"""Leases on Factory build and check runs, so a crashed worker cannot block a project.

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

TABLES = ("factory_runs", "factory_ci_runs")


def upgrade() -> None:
    for table in TABLES:
        op.add_column(table, sa.Column("lease_owner", sa.String(120), nullable=True))
        op.add_column(table, sa.Column("lease_expires_at", sa.DateTime(timezone=True)))
        op.add_column(
            table,
            sa.Column("lease_token", sa.Integer(), nullable=False, server_default="0"),
        )
        op.add_column(table, sa.Column("heartbeat_at", sa.DateTime(timezone=True)))
        op.add_column(table, sa.Column("attempt", sa.Integer(), nullable=False, server_default="1"))
        op.add_column(table, sa.Column("retry_of_id", postgresql.UUID(as_uuid=True), nullable=True))
        op.create_foreign_key(
            f"fk_{table}_retry_of_id_{table}",
            table,
            table,
            ["retry_of_id"],
            ["id"],
            ondelete="SET NULL",
        )
    # Runs left running by workers from before this change get a short grace period
    # instead of a lease, then recovery treats them like any other expired lease.
    for table in TABLES:
        op.execute(
            f"UPDATE {table} SET lease_expires_at = now() + interval '5 minutes' "
            "WHERE status IN ('running', 'stopping')"
        )


def downgrade() -> None:
    for table in TABLES:
        op.drop_constraint(f"fk_{table}_retry_of_id_{table}", table, type_="foreignkey")
        for column in (
            "retry_of_id",
            "attempt",
            "heartbeat_at",
            "lease_token",
            "lease_expires_at",
            "lease_owner",
        ):
            op.drop_column(table, column)
