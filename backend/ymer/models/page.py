import enum
import uuid
from datetime import UTC, datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Computed,
    DateTime,
    Enum,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import TSVECTOR, UUID
from sqlalchemy.orm import Mapped, deferred, mapped_column

from ymer.db import Base
from ymer.models.base import TimestampMixin, uuid_pk
from ymer.models.role import Role
from ymer.models.workspace import role_enum


class PageType(enum.StrEnum):
    DOCUMENT = "document"
    DATABASE = "database"
    MINDMAP = "mindmap"
    FOLDER = "folder"
    DRAWING = "drawing"
    FACTORY = "factory"


# Page types whose content is a Yjs document edited live through the collab service.
LIVE_PAGE_TYPES = frozenset({PageType.DOCUMENT, PageType.MINDMAP, PageType.DRAWING})


class Page(TimestampMixin, Base):
    """A node in a workspace's page tree. Content lives in type-specific tables later."""

    __tablename__ = "pages"
    __table_args__ = (
        # Target for the composite parent FK below.
        UniqueConstraint("id", "workspace_id", name="uq_pages_id_workspace_id"),
        # A parent must be in the same workspace as its child.
        ForeignKeyConstraint(
            ["parent_id", "workspace_id"],
            ["pages.id", "pages.workspace_id"],
            name="fk_pages_parent_same_workspace",
            ondelete="CASCADE",
        ),
        CheckConstraint("parent_id IS NULL OR parent_id <> id", name="not_own_parent"),
        Index("ix_pages_workspace_id_parent_id", "workspace_id", "parent_id"),
        Index("ix_pages_parent_id", "parent_id"),
        Index("ix_pages_search_vector", "search_vector", postgresql_using="gin"),
        Index(
            "ix_pages_workspace_id_templates",
            "workspace_id",
            postgresql_where=text("is_template"),
        ),
        Index(
            "ix_pages_title_trgm",
            "title",
            postgresql_using="gin",
            postgresql_ops={"title": "gin_trgm_ops"},
        ),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    # PostgreSQL now() is fixed at transaction start. Pages created within one
    # transaction need distinct creation times for natural sibling ordering.
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        default=lambda: datetime.now(UTC),
    )
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    parent_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    type: Mapped[PageType] = mapped_column(
        Enum(
            PageType,
            name="page_type",
            values_callable=lambda types: [t.value for t in types],
            validate_strings=True,
        ),
        nullable=False,
    )
    title: Mapped[str] = mapped_column(
        String(500), nullable=False, default="", server_default=text("''")
    )
    position: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
    public_token: Mapped[str | None] = mapped_column(String(64), unique=True)
    public_title: Mapped[str | None] = mapped_column(String(500))
    public_content: Mapped[str | None] = deferred(mapped_column(Text))
    # Saved as a template: listed under "Templates" for the workspace (ymer.duplicate).
    is_template: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    # Plain text of a document's content, extracted from its Yjs state on every save
    # (``ymer.content``). Deferred: only search reads it.
    content_text: Mapped[str] = deferred(
        mapped_column(Text, nullable=False, default="", server_default=text("''"))
    )
    search_vector: Mapped[str] = deferred(
        mapped_column(
            TSVECTOR,
            Computed(
                "setweight(to_tsvector('simple'::regconfig, title), 'A') || "
                "setweight(to_tsvector('simple'::regconfig, content_text), 'B')",
                persisted=True,
            ),
        )
    )


class PageLink(Base):
    """A mention of ``target`` inside document ``source`` (what backlinks are made from).

    Rebuilt from the document's Yjs state each time the collab service saves it.
    """

    __tablename__ = "page_links"
    __table_args__ = (Index("ix_page_links_target_page_id", "target_page_id"),)

    source_page_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("pages.id", ondelete="CASCADE"), primary_key=True
    )
    target_page_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("pages.id", ondelete="CASCADE"), primary_key=True
    )


class PagePermission(Base):
    """An explicit grant of a role on a page (and its descendants) to one user.

    The nearest grant on a page or its ancestors overrides the user's workspace role,
    so it can widen access (share with a guest) or narrow it (make a page view-only).
    Workspace owners are never narrowed.
    """

    __tablename__ = "page_permissions"
    __table_args__ = (
        UniqueConstraint("page_id", "user_id"),
        CheckConstraint("role <> 'owner'", name="role_not_owner"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    page_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("pages.id", ondelete="CASCADE"), nullable=False
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    role: Mapped[Role] = mapped_column(role_enum, nullable=False)
    granted_by_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class PersonalPage(Base):
    """Private, per-account navigation state, independent of content editing rights."""

    __tablename__ = "personal_pages"
    __table_args__ = (
        ForeignKeyConstraint(
            ["page_id", "workspace_id"],
            ["pages.id", "pages.workspace_id"],
            name="fk_personal_pages_page_same_workspace",
            ondelete="CASCADE",
        ),
        Index("ix_personal_pages_user_workspace", "user_id", "workspace_id"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    page_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    workspace_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    favourite_position: Mapped[int | None] = mapped_column(Integer)
    opened_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
