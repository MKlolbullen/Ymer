"""The customer portal: people outside the workspace bring an idea and follow its build.

- ``intake_portals``: one per workspace. While it is on, anyone with its link can send in
  an idea. Each idea becomes a factory page (plus a spec page as its source) under the
  portal's folder page.
- ``customer_projects``: one per idea sent in, tied to its factory page. The customer
  reaches it with a private link; only a hash of that link's secret is stored, so the
  link can be shown once and replaced, never read back.
- ``customer_events``: what the customer and the team said and decided, in order:
  messages both ways, answers to the factory's questions, sign-off of the brief, and
  each release accepted or sent back with changes.
"""

import enum
import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    func,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from ymer.db import Base
from ymer.models.base import TimestampMixin, uuid_pk


class IntakePortal(TimestampMixin, Base):
    __tablename__ = "intake_portals"

    id: Mapped[uuid.UUID] = uuid_pk()
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("workspaces.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
    )
    enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    # The public form's link. Public by design (it is shared on a website or in an
    # email), so it is stored as is; replacing it turns the old link off.
    token: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    intro: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    # The page new requests go under (created on first use when missing).
    folder_page_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("pages.id", ondelete="SET NULL")
    )
    # The member pages and builds are attributed to; the owner who set the portal up.
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
    # Email (when the server can send it, see ``ymer.mail``): customers hear about their
    # project's steps, and the team hears when a customer does something.
    email_customers: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    email_team: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    # Where the team's notices go (and customers' replies), e.g. a shared inbox. Empty:
    # the workspace's owners.
    team_email: Mapped[str | None] = mapped_column(String(320))
    # Billing (ymer.billing): which configured provider new payment requests use (None:
    # the server's default) and the currency they start in (None: the server's default).
    billing_provider: Mapped[str | None] = mapped_column(String(20))
    billing_currency: Mapped[str | None] = mapped_column(String(3))


class CustomerStatus(enum.StrEnum):
    NEW = "new"  # sent in; the team has not taken it on yet
    ACTIVE = "active"  # the team took it on; the customer follows the factory
    DECLINED = "declined"  # the team turned it down, with a reason
    CLOSED = "closed"  # finished; the customer can still read it


class CustomerProject(TimestampMixin, Base):
    __tablename__ = "customer_projects"
    __table_args__ = (Index("ix_customer_projects_workspace_id", "workspace_id"),)

    id: Mapped[uuid.UUID] = uuid_pk()
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    factory_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("factory_projects.page_id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
    )
    spec_page_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("pages.id", ondelete="SET NULL")
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    email: Mapped[str] = mapped_column(String(320), nullable=False)
    company: Mapped[str | None] = mapped_column(String(200))
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default=CustomerStatus.NEW.value
    )
    decline_reason: Mapped[str | None] = mapped_column(Text)
    # SHA-256 of the private link's secret; None once the team turned the link off.
    access_hash: Mapped[str | None] = mapped_column(String(64), unique=True)
    access_issued_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Whether the team must wait for the customer to sign off the brief before approving.
    require_signoff: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    # The brief page the customer signed off, and when. A rewritten brief is a new page,
    # so an older sign-off no longer counts.
    signed_brief_page_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("pages.id", ondelete="SET NULL")
    )
    signed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class CustomerEventKind(enum.StrEnum):
    SUBMITTED = "submitted"  # the idea was sent in
    MESSAGE = "message"
    ANSWER = "answer"  # the customer answered one of the factory's questions
    SIGNOFF = "signoff"  # the customer signed off the brief
    ACCEPTED = "accepted"  # the team took the request on
    DECLINED = "declined"
    RELEASE_ACCEPTED = "release_accepted"
    CHANGES_REQUESTED = "changes_requested"  # the customer sent a release back
    PAYMENT_REQUESTED = "payment_requested"  # the team asked for a payment
    PAYMENT_RECEIVED = "payment_received"  # a payment arrived (first one of a request)


class CustomerEvent(Base):
    __tablename__ = "customer_events"
    __table_args__ = (Index("ix_customer_events_project_id", "project_id", "created_at"),)

    id: Mapped[uuid.UUID] = uuid_pk()
    project_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("customer_projects.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(30), nullable=False)
    # "customer" or "team". A team event names the member; a customer one names nobody.
    author: Mapped[str] = mapped_column(String(10), nullable=False)
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
    body: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    release_number: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
