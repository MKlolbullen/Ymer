"""Usage ledger for model calls (roadmap YM-03-06): reservations against the budgets,
then actual usage, model version and cost with its price source.

Revision ID: 0037
Revises: 0036
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0037"
down_revision = "0036"
branch_labels = None
depends_on = None


def _uuid_fk(name: str, target: str, ondelete: str, nullable: bool = True) -> sa.Column:
    return sa.Column(
        name,
        postgresql.UUID(as_uuid=True),
        sa.ForeignKey(target, ondelete=ondelete),
        nullable=nullable,
    )


def upgrade() -> None:
    op.create_table(
        "ai_usage",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        _uuid_fk("workspace_id", "workspaces.id", "CASCADE", nullable=False),
        _uuid_fk("factory_id", "factory_projects.page_id", "SET NULL"),
        _uuid_fk("run_id", "factory_runs.id", "SET NULL"),
        _uuid_fk("ci_run_id", "factory_ci_runs.id", "SET NULL"),
        sa.Column("role", sa.String(12), nullable=False),
        sa.Column("provider", sa.String(40), nullable=False),
        sa.Column("model", sa.String(200), nullable=False),
        sa.Column("model_version", sa.String(200)),
        sa.Column("catalog_id", sa.String(40)),
        sa.Column("state", sa.String(12), nullable=False),
        sa.Column("reserved", sa.Integer(), nullable=False),
        sa.Column("input_tokens", sa.Integer(), nullable=False),
        sa.Column("output_tokens", sa.Integer(), nullable=False),
        sa.Column("cache_read_tokens", sa.Integer(), nullable=False),
        sa.Column("cache_write_tokens", sa.Integer(), nullable=False),
        sa.Column("weighted", sa.Integer(), nullable=False),
        sa.Column("reported", sa.Boolean()),
        sa.Column("cost_usd", sa.Float()),
        sa.Column("price_source", sa.String(200)),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column("settled_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint(
            "state IN ('reserved', 'settled', 'released')", name="ck_ai_usage_state"
        ),
        sa.CheckConstraint("role IN ('build', 'review')", name="ck_ai_usage_role"),
    )
    op.create_index("ix_ai_usage_workspace_created", "ai_usage", ["workspace_id", "created_at"])
    op.create_index(
        "ix_ai_usage_open",
        "ai_usage",
        ["workspace_id"],
        postgresql_where=sa.text("state = 'reserved'"),
    )
    op.create_index("ix_ai_usage_run", "ai_usage", ["run_id"])
    op.create_index("ix_ai_usage_ci_run", "ai_usage", ["ci_run_id"])


def downgrade() -> None:
    op.drop_table("ai_usage")
