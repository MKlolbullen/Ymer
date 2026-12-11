"""Durable build runs (roadmap YM-02-01, 03, 04, 06): the run state contract, retries
with backoff, checkpoints, the side-effect ledger and normalized, append-only events.

Revision ID: 0036
Revises: 0035
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0036"
down_revision = "0035"
branch_labels = None
depends_on = None

# Kept here, not imported, so the migration means the same thing forever.
TRANSITION_SQL = """
CREATE OR REPLACE FUNCTION ymer_factory_run_transition() RETURNS trigger AS $$
DECLARE
    allowed text[];
BEGIN
    IF OLD.status IN ('passed', 'failed', 'stopped') THEN
        IF NEW.status IS DISTINCT FROM OLD.status
           OR NEW.summary IS DISTINCT FROM OLD.summary
           OR NEW.error IS DISTINCT FROM OLD.error
           OR NEW.end_reason IS DISTINCT FROM OLD.end_reason
           OR NEW.finished_at IS DISTINCT FROM OLD.finished_at
           OR NEW.steps IS DISTINCT FROM OLD.steps
           OR NEW.tokens IS DISTINCT FROM OLD.tokens
           OR NEW.tasks_done IS DISTINCT FROM OLD.tasks_done THEN
            RAISE EXCEPTION 'factory run % is % and cannot change', OLD.id, OLD.status
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END IF;
    IF NEW.status = OLD.status THEN
        RETURN NEW;
    END IF;
    allowed := CASE OLD.status
        WHEN 'queued' THEN ARRAY['running', 'stopped']
        WHEN 'retry_wait' THEN ARRAY['queued', 'stopped']
        WHEN 'running' THEN ARRAY['stopping', 'passed', 'failed', 'stopped']
        WHEN 'stopping' THEN ARRAY['stopped', 'passed', 'failed']
        ELSE ARRAY[]::text[]
    END;
    IF NOT (NEW.status = ANY(allowed)) THEN
        RAISE EXCEPTION 'factory run % cannot go from % to %', OLD.id, OLD.status, NEW.status
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
"""

APPEND_ONLY_SQL = """
CREATE OR REPLACE FUNCTION ymer_factory_events_append_only() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'factory run events are append-only' USING ERRCODE = 'check_violation';
END;
$$ LANGUAGE plpgsql;
"""


def upgrade() -> None:
    for column in (
        sa.Column("end_reason", sa.String(20)),
        sa.Column("retry_class", sa.String(20)),
        sa.Column("retry_at", sa.DateTime(timezone=True)),
        sa.Column("input_digest", sa.String(64)),
        sa.Column("checkpoint", postgresql.JSONB()),
        sa.Column("event_seq", sa.Integer(), nullable=False, server_default="0"),
    ):
        op.add_column("factory_runs", column)
    op.create_index(
        "ix_factory_runs_retry_at",
        "factory_runs",
        ["retry_at"],
        postgresql_where=sa.text("status = 'retry_wait'"),
    )
    # Log lines so far: the counter starts after the last one.
    op.execute(
        "UPDATE factory_runs r SET event_seq = e.seq FROM "
        "(SELECT run_id, max(seq) AS seq FROM factory_run_events GROUP BY run_id) e "
        "WHERE e.run_id = r.id"
    )
    # What runs that already ended ended with.
    op.execute(
        "UPDATE factory_runs SET end_reason = CASE status "
        "WHEN 'passed' THEN 'passed' WHEN 'stopped' THEN 'stopped' ELSE 'error' END "
        "WHERE status IN ('passed', 'failed', 'stopped')"
    )

    op.add_column("factory_run_events", sa.Column("task_key", sa.Integer()))
    op.add_column(
        "factory_run_events",
        sa.Column(
            "attempt_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("factory_task_attempts.id", ondelete="CASCADE"),
        ),
    )
    op.create_index("ix_factory_run_events_created_at", "factory_run_events", ["created_at"])

    op.create_table(
        "factory_side_effects",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "factory_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("factory_projects.page_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "root_run_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("factory_runs.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "run_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("factory_runs.id", ondelete="SET NULL"),
        ),
        sa.Column("key", sa.String(64), nullable=False),
        sa.Column("task_key", sa.Integer()),
        sa.Column("connector", sa.String(40), nullable=False),
        sa.Column("tool", sa.String(200), nullable=False),
        sa.Column("input_digest", sa.String(64), nullable=False),
        sa.Column("status", sa.String(12), nullable=False),
        sa.Column("result", sa.Text()),
        sa.Column(
            "resolved_by_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("root_run_id", "key", name="uq_factory_side_effects_root_key"),
        sa.CheckConstraint(
            "status IN ('pending', 'done', 'failed', 'confirmed', 'not_done')",
            name="ck_factory_side_effects_status",
        ),
    )
    op.create_index("ix_factory_side_effects_factory_id", "factory_side_effects", ["factory_id"])

    op.execute(TRANSITION_SQL)
    op.execute(
        "CREATE TRIGGER factory_runs_transition BEFORE UPDATE ON factory_runs "
        "FOR EACH ROW EXECUTE FUNCTION ymer_factory_run_transition()"
    )
    op.execute(APPEND_ONLY_SQL)
    op.execute(
        "CREATE TRIGGER factory_run_events_append_only BEFORE UPDATE ON factory_run_events "
        "FOR EACH ROW EXECUTE FUNCTION ymer_factory_events_append_only()"
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS factory_run_events_append_only ON factory_run_events")
    op.execute("DROP FUNCTION IF EXISTS ymer_factory_events_append_only()")
    op.execute("DROP TRIGGER IF EXISTS factory_runs_transition ON factory_runs")
    op.execute("DROP FUNCTION IF EXISTS ymer_factory_run_transition()")
    # Retries still waiting go back to the old states' world: queued.
    op.execute("UPDATE factory_runs SET status = 'queued' WHERE status = 'retry_wait'")
    op.drop_index("ix_factory_side_effects_factory_id", table_name="factory_side_effects")
    op.drop_table("factory_side_effects")
    op.drop_index("ix_factory_run_events_created_at", table_name="factory_run_events")
    op.drop_column("factory_run_events", "attempt_id")
    op.drop_column("factory_run_events", "task_key")
    op.drop_index("ix_factory_runs_retry_at", table_name="factory_runs")
    for column in (
        "event_seq",
        "checkpoint",
        "input_digest",
        "retry_at",
        "retry_class",
        "end_reason",
    ):
        op.drop_column("factory_runs", column)
