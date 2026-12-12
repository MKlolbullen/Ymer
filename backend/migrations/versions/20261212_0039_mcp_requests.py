"""Governed write tools for Ymer's MCP gateway (roadmap YM-06-04): write tokens and the
requests they record for a person to apply.

Revision ID: 0039
Revises: 0038
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0039"
down_revision = "0038"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_constraint("ck_mcp_tokens_scope", "mcp_tokens", type_="check")
    op.create_check_constraint("ck_mcp_tokens_scope", "mcp_tokens", "scope IN ('read', 'write')")
    op.create_table(
        "mcp_requests",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column(
            "workspace_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "factory_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("factory_projects.page_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "token_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("mcp_tokens.id", ondelete="SET NULL"),
        ),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("status", sa.String(20), nullable=False, server_default="pending"),
        sa.Column("idempotency_key", sa.String(64), nullable=False),
        sa.Column("args_hash", sa.String(64), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False, server_default=""),
        sa.Column("payload", postgresql.JSONB(), nullable=False),
        sa.Column("result", postgresql.JSONB()),
        sa.Column(
            "reviewer_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
        ),
        sa.Column("review_note", sa.Text()),
        sa.Column("reviewed_at", sa.DateTime(timezone=True)),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.CheckConstraint(
            "kind IN ('task_update', 'patch', 'check', 'approval')", name="ck_mcp_requests_kind"
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'applied', 'rejected', 'failed', 'done')",
            name="ck_mcp_requests_status",
        ),
        sa.UniqueConstraint(
            "workspace_id", "user_id", "idempotency_key", name="uq_mcp_requests_idempotency"
        ),
    )
    op.create_index(
        "ix_mcp_requests_workspace_status",
        "mcp_requests",
        ["workspace_id", "status", "created_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_mcp_requests_workspace_status", table_name="mcp_requests")
    op.drop_table("mcp_requests")
    op.execute(
        "UPDATE mcp_tokens SET revoked_at = now() WHERE scope = 'write' AND revoked_at IS NULL"
    )
    op.execute("UPDATE mcp_tokens SET scope = 'read' WHERE scope = 'write'")
    op.drop_constraint("ck_mcp_tokens_scope", "mcp_tokens", type_="check")
    op.create_check_constraint("ck_mcp_tokens_scope", "mcp_tokens", "scope IN ('read')")
