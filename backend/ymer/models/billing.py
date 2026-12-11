"""Billing: the team asks a portal customer for money, and the customer pays online.

- ``payment_requests``: one amount the team asks a customer project for, either once
  (a deposit, a milestone, the final invoice) or every month or year (hosting,
  maintenance). Each names the payment provider that collects it (Stripe or Paddle, see
  ``ymer.billing``), and may hold back a step until it is paid: approving the brief, or
  the customer's download and the app going live.
- ``billing_payments``: money that actually arrived (or went back): each successful
  charge, including every renewal of a subscription. Totals per workspace come from here.
- ``billing_events``: every webhook a provider sent, by its event id, so a delivery sent
  twice is applied once. Only ids and the type are kept, never the payload (it holds the
  customer's address and card details).
"""

import enum
import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from ymer.db import Base
from ymer.models.base import TimestampMixin, uuid_pk


class PaymentKind(enum.StrEnum):
    ONE_TIME = "one_time"
    RECURRING = "recurring"


class PaymentGate(enum.StrEnum):
    NONE = "none"
    APPROVE = "approve"  # the brief is not approved (work does not start) until paid
    DELIVERY = "delivery"  # the customer's download and going live wait until paid


class PaymentStatus(enum.StrEnum):
    OPEN = "open"  # waiting for the customer
    PAID = "paid"  # a one-time payment arrived
    ACTIVE = "active"  # a subscription is running and paid up
    PAST_DUE = "past_due"  # a renewal failed; the provider keeps trying
    CANCELED = "canceled"  # withdrawn before payment, or a subscription that ended
    REFUNDED = "refunded"  # paid, then given back in full


# Statuses that count as "paid" for a gate.
SETTLED = frozenset({PaymentStatus.PAID.value, PaymentStatus.ACTIVE.value})


class PaymentRequest(TimestampMixin, Base):
    __tablename__ = "payment_requests"
    __table_args__ = (
        Index("ix_payment_requests_workspace_id", "workspace_id"),
        Index("ix_payment_requests_customer_id", "customer_id"),
        Index("ix_payment_requests_checkout", "provider", "checkout_id"),
        Index("ix_payment_requests_subscription", "provider", "subscription_id"),
        CheckConstraint("amount > 0", name="amount_positive"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    customer_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("customer_projects.id", ondelete="CASCADE"), nullable=False
    )
    provider: Mapped[str] = mapped_column(String(20), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    # In the currency's smallest unit (cents, öre; yen are whole).
    amount: Mapped[int] = mapped_column(BigInteger, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    # "month" or "year" for a recurring request.
    interval: Mapped[str | None] = mapped_column(String(10))
    gate: Mapped[str] = mapped_column(
        String(20), nullable=False, default=PaymentGate.NONE.value, server_default="none"
    )
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default=PaymentStatus.OPEN.value, server_default="open"
    )
    # The provider's ids: the latest checkout (Stripe Checkout Session, Paddle
    # transaction) and its link, the customer, the subscription, and the first payment.
    checkout_id: Mapped[str | None] = mapped_column(String(255))
    checkout_url: Mapped[str | None] = mapped_column(Text)
    checkout_created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    provider_customer_id: Mapped[str | None] = mapped_column(String(255))
    subscription_id: Mapped[str | None] = mapped_column(String(255))
    payment_id: Mapped[str | None] = mapped_column(String(255))
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    canceled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Who ended a canceled request: "team" (withdrawn or stopped) or "provider".
    ended_by: Mapped[str | None] = mapped_column(String(20))
    # A subscription told to stop: it runs until the end of the period paid for.
    cancel_at_period_end: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    current_period_end: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # The last thing that went wrong (a declined card), in the provider's words.
    last_error: Mapped[str | None] = mapped_column(Text)
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )


class BillingPaymentStatus(enum.StrEnum):
    SUCCEEDED = "succeeded"
    REFUNDED = "refunded"


class BillingPayment(Base):
    __tablename__ = "billing_payments"
    __table_args__ = (
        UniqueConstraint("provider", "provider_payment_id", name="uq_billing_payments_provider"),
        Index("ix_billing_payments_request_id", "request_id"),
        Index("ix_billing_payments_workspace_id", "workspace_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    request_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("payment_requests.id", ondelete="CASCADE"), nullable=False
    )
    provider: Mapped[str] = mapped_column(String(20), nullable=False)
    # Stripe: the PaymentIntent or invoice; Paddle: the transaction.
    provider_payment_id: Mapped[str] = mapped_column(String(255), nullable=False)
    amount: Mapped[int] = mapped_column(BigInteger, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    refunded_amount: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default="0"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class BillingEvent(Base):
    __tablename__ = "billing_events"
    __table_args__ = (
        UniqueConstraint("provider", "event_id", name="uq_billing_events_provider_event"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    provider: Mapped[str] = mapped_column(String(20), nullable=False)
    event_id: Mapped[str] = mapped_column(String(255), nullable=False)
    event_type: Mapped[str] = mapped_column(String(100), nullable=False)
    request_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("payment_requests.id", ondelete="SET NULL")
    )
    # What applying it did: applied, ignored (not ours or nothing to do).
    outcome: Mapped[str] = mapped_column(String(20), nullable=False)
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
