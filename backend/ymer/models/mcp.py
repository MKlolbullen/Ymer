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

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, String, func
from sqlalchemy.dialects.postgresql import ARRAY, UUID
from sqlalchemy.orm import Mapped, mapped_column

from ymer.db import Base
from ymer.models.base import uuid_pk

MCP_SCOPES = ("read",)


class McpToken(Base):
    __tablename__ = "mcp_tokens"
    __table_args__ = (
        CheckConstraint("scope IN ('read')", name="ck_mcp_tokens_scope"),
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
