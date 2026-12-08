"""Persisted provenance, derived only from successful domain operations."""

import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from ymer.db import Base
from ymer.models.base import uuid_pk


class LineageEdge(Base):
    __tablename__ = "lineage_edges"
    __table_args__ = (
        ForeignKeyConstraint(
            ["anchor_page_id", "workspace_id"],
            ["pages.id", "pages.workspace_id"],
            name="fk_lineage_anchor_same_workspace",
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "source_type IN ('page', 'run', 'release', 'proposal')"
            " AND target_type IN ('page', 'run', 'release', 'proposal')",
            name="node_types",
        ),
        CheckConstraint(
            "relation IN ('generated_by', 'updated_by', 'derived_from', 'evidence_for')",
            name="relation",
        ),
        UniqueConstraint(
            "workspace_id",
            "source_type",
            "source_id",
            "target_type",
            "target_id",
            "relation",
            name="uq_lineage_edge",
        ),
        Index("ix_lineage_source", "workspace_id", "source_type", "source_id", "created_at"),
        Index("ix_lineage_target", "workspace_id", "target_type", "target_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("workspaces.id", ondelete="CASCADE")
    )
    anchor_page_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    source_type: Mapped[str] = mapped_column(String(20))
    source_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    target_type: Mapped[str] = mapped_column(String(20))
    target_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    relation: Mapped[str] = mapped_column(String(30))
    run_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("factory_runs.id", ondelete="CASCADE")
    )
    release_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("factory_releases.id", ondelete="CASCADE")
    )
    proposal_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("proposals.id", ondelete="CASCADE")
    )
    created_by_agent: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
