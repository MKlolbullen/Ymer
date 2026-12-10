"""Factory task plans as frozen DAG snapshots, and per-task build attempts.

A build runs a numbered, read-only snapshot of the factory's tasks and their
dependencies (``factory_plans`` with its tasks and edges); a trigger refuses any change to
a snapshot once written. Each try at a task is a ``factory_task_attempts`` row, so
independent tasks can be built side by side in their own copies of the files.

Revision ID: 0031
Revises: 0030
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0031"
down_revision: str | None = "0030"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

FROZEN = ("factory_plans", "factory_plan_tasks", "factory_plan_edges")


def upgrade() -> None:
    op.create_table(
        "factory_plans",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "factory_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("factory_projects.page_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("digest", sa.String(64), nullable=False),
        # No foreign key: a frozen row is never updated, not even to clear a deleted user.
        sa.Column("created_by_id", postgresql.UUID(as_uuid=True)),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint("factory_id", "version", name="uq_factory_plans_factory_version"),
    )
    op.create_table(
        "factory_plan_tasks",
        sa.Column(
            "plan_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("factory_plans.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("key", sa.Integer(), nullable=False),
        sa.Column("row_id", postgresql.UUID(as_uuid=True)),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("component", sa.Text(), nullable=False, server_default=""),
        sa.Column("priority", sa.String(20), nullable=False, server_default=""),
        sa.Column("size", sa.String(10), nullable=False, server_default=""),
        sa.Column("detail", sa.Text(), nullable=False, server_default=""),
        sa.PrimaryKeyConstraint("plan_id", "key"),
    )
    op.create_table(
        "factory_plan_edges",
        sa.Column("plan_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("task_key", sa.Integer(), nullable=False),
        sa.Column("needs_key", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("plan_id", "task_key", "needs_key"),
        sa.ForeignKeyConstraint(
            ["plan_id", "task_key"],
            ["factory_plan_tasks.plan_id", "factory_plan_tasks.key"],
            ondelete="CASCADE",
            name="fk_factory_plan_edges_task",
        ),
        sa.ForeignKeyConstraint(
            ["plan_id", "needs_key"],
            ["factory_plan_tasks.plan_id", "factory_plan_tasks.key"],
            ondelete="CASCADE",
            name="fk_factory_plan_edges_needs",
        ),
        sa.CheckConstraint("task_key <> needs_key", name="not_self"),
    )
    # A frozen plan is read-only: rows can be added (while it is written) and removed
    # (with its factory), never changed.
    op.execute(
        """
        CREATE FUNCTION ymer_factory_plan_frozen() RETURNS trigger AS $$
        BEGIN
            RAISE EXCEPTION 'factory plans are frozen: % cannot be changed', TG_TABLE_NAME;
        END;
        $$ LANGUAGE plpgsql
        """
    )
    for table in FROZEN:
        op.execute(
            f"CREATE TRIGGER {table}_frozen BEFORE UPDATE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION ymer_factory_plan_frozen()"
        )

    op.add_column(
        "factory_runs",
        sa.Column(
            "plan_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("factory_plans.id", ondelete="SET NULL"),
        ),
    )
    op.create_table(
        "factory_task_attempts",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "run_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("factory_runs.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "workspace_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("plan_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("task_key", sa.Integer(), nullable=False),
        sa.Column("number", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("base_digest", sa.String(64), nullable=False),
        sa.Column("result_digest", sa.String(64)),
        sa.Column("patch", postgresql.JSONB()),
        sa.Column("before", postgresql.JSONB()),
        sa.Column("conflicts", postgresql.JSONB()),
        sa.Column("summary", sa.Text()),
        sa.Column("steps", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "started_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("run_id", "task_key", "number", name="uq_factory_task_attempts"),
        sa.ForeignKeyConstraint(
            ["plan_id", "task_key"],
            ["factory_plan_tasks.plan_id", "factory_plan_tasks.key"],
            ondelete="CASCADE",
            name="fk_factory_task_attempts_plan_task",
        ),
    )
    op.create_index("ix_factory_task_attempts_status", "factory_task_attempts", ["status"])


def downgrade() -> None:
    op.drop_index("ix_factory_task_attempts_status", table_name="factory_task_attempts")
    op.drop_table("factory_task_attempts")
    op.drop_column("factory_runs", "plan_id")
    for table in FROZEN:
        op.execute(f"DROP TRIGGER IF EXISTS {table}_frozen ON {table}")
    op.execute("DROP FUNCTION IF EXISTS ymer_factory_plan_frozen()")
    op.drop_table("factory_plan_edges")
    op.drop_table("factory_plan_tasks")
    op.drop_table("factory_plans")
