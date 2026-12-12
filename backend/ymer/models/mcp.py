"""Access tokens for Ymer's MCP gateway (roadmap YM-06-03, ``ymer.mcp``).

A person makes a token in a workspace to let an AI client (Claude Code, Codex, any MCP
client) read that workspace's Factory projects. The token acts as that person, never
more: every call loads their workspace scope again, so losing access to the workspace
or a page also takes it away from the token. A token can be narrowed to some Factory
projects, expires, and is revoked at once (the next call is refused).

Only the SHA-256 of the token is stored; the token itself is shown once.
"""

import uuid
from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from ymer.db import Base
from ymer.models.base import uuid_pk

# "write" also reads; its tools only ask (see McpRequest), they never publish or deploy.
MCP_SCOPES = ("read", "write")
MCP_REQUEST_KINDS = ("task_update", "patch", "check", "approval")
MCP_REQUEST_STATUSES = ("pending", "applied", "rejected", "failed", "done")


class McpToken(Base):
    __tablename__ = "mcp_tokens"
    __table_args__ = (
        CheckConstraint("scope IN ('read', 'write')", name="ck_mcp_tokens_scope"),
        Index("ix_mcp_tokens_workspace_user", "workspace_id", "user_id"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(80), nullable=False)
    # hex SHA-256 of the whole token; unique, so a token names one row.
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    # The first characters of the token, so a person can tell their tokens apart.
    prefix: Mapped[str] = mapped_column(String(16), nullable=False)
    scope: Mapped[str] = mapped_column(String(12), nullable=False, default="read")
    # NULL: every Factory project the person can see in the workspace.
    factory_ids: Mapped[list[uuid.UUID] | None] = mapped_column(ARRAY(UUID(as_uuid=True)))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class McpRequest(Base):
    """One governed write from an MCP client (roadmap YM-06-04, ``ymer.mcp_write``).

    A write tool never changes a project by itself: it records what the client asks for
    here, and a person applies or rejects it in Ymer. The exception is ``check``, which
    only queues the project's checks and is recorded ``done`` with the check run it
    started. ``idempotency_key`` makes a repeated call safe: the same key returns the
    same request, and the same key with other arguments is refused (``args_hash``).
    """

    __tablename__ = "mcp_requests"
    __table_args__ = (
        CheckConstraint(
            "kind IN ('task_update', 'patch', 'check', 'approval')", name="ck_mcp_requests_kind"
        ),
        CheckConstraint(
            "status IN ('pending', 'applied', 'rejected', 'failed', 'done')",
            name="ck_mcp_requests_status",
        ),
        UniqueConstraint(
            "workspace_id", "user_id", "idempotency_key", name="uq_mcp_requests_idempotency"
        ),
        Index("ix_mcp_requests_workspace_status", "workspace_id", "status", "created_at"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    factory_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("factory_projects.page_id", ondelete="CASCADE"),
        nullable=False,
    )
    # The token that asked; kept when the token is deleted, so the record stays readable.
    token_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("mcp_tokens.id", ondelete="SET NULL")
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="pending")
    idempotency_key: Mapped[str] = mapped_column(String(64), nullable=False)
    # sha256 of the call's arguments: one key names one call.
    args_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False, default="")
    payload: Mapped[dict] = mapped_column(JSONB, nullable=False)
    result: Mapped[dict | None] = mapped_column(JSONB)
    reviewer_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
    review_note: Mapped[str | None] = mapped_column(Text)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
