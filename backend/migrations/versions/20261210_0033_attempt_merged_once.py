"""A task is merged at most once per build (YM-07-06); review tokens on checks (YM-07-05).

Revision ID: 0033
Revises: 0032
"""

import sqlalchemy as sa
from alembic import op

revision = "0033"
down_revision = "0032"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Two workers that both believed they held a build (a lost lease, a duplicate
    # dispatch) cannot both merge the same task: the second merge fails to commit.
    op.create_index(
        "uq_factory_task_attempts_merged",
        "factory_task_attempts",
        ["run_id", "task_key"],
        unique=True,
        postgresql_where=sa.text("status = 'merged'"),
    )


    # Tokens the review roles used on a check run (counted in the monthly budget).
    op.add_column(
        "factory_ci_runs",
        sa.Column("tokens", sa.Integer(), nullable=False, server_default="0"),
    )


def downgrade() -> None:
    op.drop_column("factory_ci_runs", "tokens")
    op.drop_index("uq_factory_task_attempts_merged", table_name="factory_task_attempts")
