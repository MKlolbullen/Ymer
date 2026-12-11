"""Billing: payment requests to portal customers, payments received, webhook events.

Revision ID: 0035
Revises: 0034
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0035"
down_revision = "0034"
branch_labels = None
depends_on = None


def _id() -> sa.Column:
    return sa.Column(
        "id",
        postgresql.UUID(as_uuid=True),
        primary_key=True,
        server_default=sa.text("gen_random_uuid()"),
    )


def _now(name: str) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now())


def upgrade() -> None:
    op.create_table(
        "payment_requests",
        _id(),
        sa.Column(
            "workspace_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "customer_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("customer_projects.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("provider", sa.String(20), nullable=False),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("amount", sa.BigInteger(), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("interval", sa.String(10)),
        sa.Column("gate", sa.String(20), nullable=False, server_default="none"),
        sa.Column("status", sa.String(20), nullable=False, server_default="open"),
        sa.Column("checkout_id", sa.String(255)),
        sa.Column("checkout_url", sa.Text()),
        sa.Column("checkout_created_at", sa.DateTime(timezone=True)),
        sa.Column("provider_customer_id", sa.String(255)),
        sa.Column("subscription_id", sa.String(255)),
        sa.Column("payment_id", sa.String(255)),
        sa.Column("paid_at", sa.DateTime(timezone=True)),
        sa.Column("canceled_at", sa.DateTime(timezone=True)),
        sa.Column("ended_by", sa.String(20)),
        sa.Column("cancel_at_period_end", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("current_period_end", sa.DateTime(timezone=True)),
        sa.Column("last_error", sa.Text()),
        sa.Column(
            "created_by_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
        ),
        _now("created_at"),
        _now("updated_at"),
        sa.CheckConstraint("amount > 0", name=op.f("ck_payment_requests_amount_positive")),
    )
    op.create_index("ix_payment_requests_workspace_id", "payment_requests", ["workspace_id"])
    op.create_index("ix_payment_requests_customer_id", "payment_requests", ["customer_id"])
    op.create_index("ix_payment_requests_checkout", "payment_requests", ["provider", "checkout_id"])
    op.create_index(
        "ix_payment_requests_subscription", "payment_requests", ["provider", "subscription_id"]
    )

    op.create_table(
        "billing_payments",
        _id(),
        sa.Column(
            "workspace_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "request_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("payment_requests.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("provider", sa.String(20), nullable=False),
        sa.Column("provider_payment_id", sa.String(255), nullable=False),
        sa.Column("amount", sa.BigInteger(), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("refunded_amount", sa.BigInteger(), nullable=False, server_default="0"),
        _now("created_at"),
        sa.UniqueConstraint("provider", "provider_payment_id", name="uq_billing_payments_provider"),
    )
    op.create_index("ix_billing_payments_request_id", "billing_payments", ["request_id"])
    op.create_index(
        "ix_billing_payments_workspace_id", "billing_payments", ["workspace_id", "created_at"]
    )

    op.create_table(
        "billing_events",
        _id(),
        sa.Column("provider", sa.String(20), nullable=False),
        sa.Column("event_id", sa.String(255), nullable=False),
        sa.Column("event_type", sa.String(100), nullable=False),
        sa.Column(
            "request_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("payment_requests.id", ondelete="SET NULL"),
        ),
        sa.Column("outcome", sa.String(20), nullable=False),
        _now("received_at"),
        sa.UniqueConstraint("provider", "event_id", name="uq_billing_events_provider_event"),
    )

    op.add_column("intake_portals", sa.Column("billing_provider", sa.String(20)))
    op.add_column("intake_portals", sa.Column("billing_currency", sa.String(3)))


def downgrade() -> None:
    op.drop_column("intake_portals", "billing_currency")
    op.drop_column("intake_portals", "billing_provider")
    op.drop_table("billing_events")
    op.drop_index("ix_billing_payments_workspace_id", table_name="billing_payments")
    op.drop_index("ix_billing_payments_request_id", table_name="billing_payments")
    op.drop_table("billing_payments")
    op.drop_index("ix_payment_requests_subscription", table_name="payment_requests")
    op.drop_index("ix_payment_requests_checkout", table_name="payment_requests")
    op.drop_index("ix_payment_requests_customer_id", table_name="payment_requests")
    op.drop_index("ix_payment_requests_workspace_id", table_name="payment_requests")
    op.drop_table("payment_requests")
