"""Billing's rules, the same for every provider: payment requests, checkouts, webhook
events, gates and totals.

A webhook is applied once (``billing_events`` remembers each event id), and every
payment once (``billing_payments`` is unique per provider payment id), so a provider
retrying a delivery, or sending the same payment under two event types (Stripe's
checkout.session.completed and invoice.paid), never counts money twice. Events may
arrive in any order: the first payment is recognised by ``paid_at`` being empty, not
by the request's status.
"""

import logging
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import and_, func, or_, select
from sqlalchemy.exc import IntegrityError, InvalidRequestError
from sqlalchemy.orm import Session

from ymer import audit, mail
from ymer.billing import LABELS, BillingError, configured, default_provider, get_provider
from ymer.billing.base import (
    CHECKOUT_EXPIRED,
    IGNORE,
    PAID,
    PAYMENT_FAILED,
    REFUND,
    SUBSCRIPTION,
    ProviderEvent,
    format_amount,
)
from ymer.config import Settings
from ymer.models import (
    SETTLED,
    BillingEvent,
    BillingPayment,
    BillingPaymentStatus,
    CustomerEventKind,
    CustomerProject,
    IntakePortal,
    Page,
    PaymentGate,
    PaymentKind,
    PaymentRequest,
    PaymentStatus,
)

log = logging.getLogger(__name__)


class RetryLater(Exception):
    """The event cannot be applied yet (a refund ahead of its payment, or one the
    provider could not be asked about). Nothing of it is kept, and the webhook answers
    so the provider delivers it again later."""


# session.info key: deployments a cleared delivery gate queued, started after commit.
DEPLOYS_KEY = "ymer_billing_deploys"

# A checkout page is offered again for this long; Stripe's sessions last 24 hours.
CHECKOUT_REUSE = timedelta(hours=23)
MAX_OPEN_REQUESTS = 20


def _now() -> datetime:
    return datetime.now(UTC)


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


# --- the workspace's choices ----------------------------------------------------------------


def _portal(session: Session, workspace_id: uuid.UUID) -> IntakePortal | None:
    return session.scalar(select(IntakePortal).where(IntakePortal.workspace_id == workspace_id))


def workspace_provider(session: Session, workspace_id: uuid.UUID, settings: Settings) -> str | None:
    portal = _portal(session, workspace_id)
    if portal is not None and portal.billing_provider in configured(settings):
        return portal.billing_provider
    return default_provider(settings)


def workspace_currency(session: Session, workspace_id: uuid.UUID, settings: Settings) -> str:
    portal = _portal(session, workspace_id)
    return (portal.billing_currency if portal and portal.billing_currency else None) or (
        settings.billing_currency
    )


# --- payment requests -----------------------------------------------------------------------


def requests_of(session: Session, customer_id: uuid.UUID) -> list[PaymentRequest]:
    return list(
        session.scalars(
            select(PaymentRequest)
            .where(PaymentRequest.customer_id == customer_id)
            .order_by(PaymentRequest.created_at, PaymentRequest.id)
        )
    )


def payments_of(session: Session, request_id: uuid.UUID) -> list[BillingPayment]:
    return list(
        session.scalars(
            select(BillingPayment)
            .where(BillingPayment.request_id == request_id)
            .order_by(BillingPayment.created_at, BillingPayment.id)
        )
    )


def create_request(
    session: Session,
    customer: CustomerProject,
    *,
    provider: str,
    title: str,
    description: str,
    amount: int,
    currency: str,
    kind: PaymentKind,
    interval: str | None,
    gate: PaymentGate,
    user_id: uuid.UUID | None,
) -> PaymentRequest:
    from ymer.portal import add_event
    from ymer.portal_mail import notify_customer

    open_count = sum(
        r.status == PaymentStatus.OPEN.value for r in requests_of(session, customer.id)
    )
    if open_count >= MAX_OPEN_REQUESTS:
        raise BillingError("This customer already has many open payment requests.")
    request = PaymentRequest(
        workspace_id=customer.workspace_id,
        customer_id=customer.id,
        provider=provider,
        title=title,
        description=description,
        amount=amount,
        currency=currency,
        kind=kind.value,
        interval=interval if kind is PaymentKind.RECURRING else None,
        gate=gate.value,
        status=PaymentStatus.OPEN.value,
        created_by_id=user_id,
    )
    session.add(request)
    session.flush()
    text = describe_amount(request)
    add_event(
        session,
        customer,
        CustomerEventKind.PAYMENT_REQUESTED,
        author="team",
        user_id=user_id,
        body=f"{title}: {text}",
    )
    notify_customer(session, customer, "payment_request", body=f"{title}: {text}")
    return request


def describe_amount(request: PaymentRequest) -> str:
    text = format_amount(request.amount, request.currency)
    if request.kind == PaymentKind.RECURRING.value:
        text += " a month" if request.interval == "month" else " a year"
    return text


def _urls(settings: Settings, request: PaymentRequest) -> dict[str, str]:
    back = f"/portal/return?payment={request.id}"
    return {
        "success_url": mail.absolute(settings, f"{back}&result=paid"),
        "cancel_url": mail.absolute(settings, f"{back}&result=canceled"),
        "page_url": mail.absolute(settings, f"/pay/paddle/{request.id}"),
    }


def start_checkout(
    session: Session, request: PaymentRequest, customer: CustomerProject, settings: Settings
) -> str:
    """A checkout page for the customer: the one opened recently, or a new one.

    The request row stays locked until the caller commits, so two clicks at once share
    one checkout instead of opening two that could both be paid."""
    try:
        session.refresh(request, with_for_update=True)
    except InvalidRequestError as exc:  # deleted with its factory while we waited
        raise BillingError("This payment is not open.") from exc
    if request.status != PaymentStatus.OPEN.value:
        raise BillingError("This payment is not open.")
    if (
        request.checkout_url
        and request.checkout_created_at
        and _now() - request.checkout_created_at < CHECKOUT_REUSE
    ):
        return request.checkout_url
    provider = get_provider(request.provider, settings)
    if request.checkout_id:
        # Close the old page first, so the same request can never be paid twice. If it
        # cannot be closed (or was just paid), no new page is opened.
        provider.expire_checkout(request.checkout_id)
    checkout = provider.create_checkout(request, email=customer.email, **_urls(settings, request))
    request.checkout_id = checkout.id
    request.checkout_url = checkout.url
    request.checkout_created_at = _now()
    return checkout.url


def manage_link(request: PaymentRequest, settings: Settings) -> str:
    if request.kind != PaymentKind.RECURRING.value or request.status not in (
        PaymentStatus.ACTIVE.value,
        PaymentStatus.PAST_DUE.value,
    ):
        raise BillingError("There is no running subscription to manage.")
    provider = get_provider(request.provider, settings)
    return provider.manage_url(request, return_url=_urls(settings, request)["cancel_url"])


def cancel_request(session: Session, request: PaymentRequest, settings: Settings) -> str:
    """Withdraw an open request, or stop a subscription at the end of its period.
    Answers what happened: withdrawn, ending or ended."""
    session.refresh(request, with_for_update=True)
    if request.status == PaymentStatus.OPEN.value:
        if request.checkout_id:
            # Withdrawn only once its payment page is closed, so it cannot be paid later.
            get_provider(request.provider, settings).expire_checkout(request.checkout_id)
        request.status = PaymentStatus.CANCELED.value
        request.canceled_at = _now()
        request.ended_by = "team"
        request.checkout_url = None
        return "withdrawn"
    if request.kind == PaymentKind.RECURRING.value and request.status in (
        PaymentStatus.ACTIVE.value,
        PaymentStatus.PAST_DUE.value,
    ):
        if not request.subscription_id:
            raise BillingError("The provider has not told Ymer the subscription's id yet.")
        if request.cancel_at_period_end:
            raise BillingError("This subscription already ends at the end of its period.")
        ends, immediate = get_provider(request.provider, settings).cancel_subscription(request)
        if immediate:
            request.status = PaymentStatus.CANCELED.value
            request.canceled_at = _now()
            request.ended_by = "team"
            return "ended"
        request.cancel_at_period_end = True
        if ends:
            request.current_period_end = ends
        return "ending"
    raise BillingError("Only open requests and running subscriptions can be stopped.")


def waive_gate(session: Session, request: PaymentRequest, settings: Settings) -> str:
    """Stop waiting for a request the customer can no longer pay (refunded in full, or a
    subscription that ended), so it no longer holds its step back. Answers the gate it
    held. The request keeps its status and its payments: only the gate goes."""
    session.refresh(request, with_for_update=True)
    if not can_waive(request):
        raise BillingError(
            "Only a refunded payment or an ended subscription that still holds a step back "
            "can be let go."
        )
    gate = request.gate
    request.gate = PaymentGate.NONE.value
    if not blockers(session, request.customer_id, "delivery"):
        # It was the last thing delivery waited for (either gate holds delivery back):
        # a release accepted while it waited deploys now, as it would on a payment. One
        # that was live already stays as the team left it: clearing up a payment must
        # not publish an app the team took down.
        _resume_delivery(session, request, settings, by="payment let go", unless_went_live=True)
    return gate


# --- webhook events ---------------------------------------------------------------------------


def _parse_uuid(value: str | None) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value)) if value else None
    except ValueError:
        return None


def _payment_row(session: Session, provider: str, ids: list[str]) -> BillingPayment | None:
    ids = [i for i in ids if i]
    if not ids:
        return None
    # Several ids can name several rows (one Stripe PaymentIntent may pay more than one
    # invoice). The oldest, so every event about that payment lands on the same row.
    return session.scalar(
        select(BillingPayment)
        .where(BillingPayment.provider == provider, BillingPayment.provider_payment_id.in_(ids))
        .order_by(BillingPayment.created_at, BillingPayment.id)
        .limit(1)
    )


def find_request(session: Session, provider: str, event: ProviderEvent) -> PaymentRequest | None:
    """The payment request an event is about: by Ymer's id in the provider's metadata,
    else by the checkout, subscription or payment ids Ymer saw before."""
    rid = _parse_uuid(event.request_id)
    if rid is not None:
        request = session.get(PaymentRequest, rid)
        if request is not None and request.provider == provider:
            return request
    for column, value in (
        (PaymentRequest.checkout_id, event.checkout_id),
        (PaymentRequest.subscription_id, event.subscription_id),
    ):
        if value:
            request = session.scalar(
                select(PaymentRequest).where(PaymentRequest.provider == provider, column == value)
            )
            if request is not None:
                return request
    row = _payment_row(session, provider, [event.payment_id or "", *event.payment_aliases])
    if row is not None:
        return session.get(PaymentRequest, row.request_id)
    if event.payment_id:
        request = session.scalar(
            select(PaymentRequest).where(
                PaymentRequest.provider == provider, PaymentRequest.payment_id == event.payment_id
            )
        )
        if request is not None:
            return request
        # Paddle's checkout is a transaction: a refund that comes before its
        # transaction.completed names the checkout Ymer opened.
        return session.scalar(
            select(PaymentRequest).where(
                PaymentRequest.provider == provider, PaymentRequest.checkout_id == event.payment_id
            )
        )
    return None


def apply_event(
    session: Session, provider: str, event: ProviderEvent, settings: Settings | None = None
) -> str:
    """Apply one verified event. Answers applied, ignored or duplicate."""
    settings = settings or mail.current_settings()
    record = BillingEvent(
        provider=provider, event_id=event.id[:255], event_type=event.type[:100], outcome="ignored"
    )
    try:
        with session.begin_nested():
            session.add(record)
            session.flush()
    except IntegrityError:
        return "duplicate"
    if event.action == IGNORE:
        return "ignored"
    request = find_request(session, provider, event)
    if request is None and event.action == REFUND:
        request = _find_refunded(session, provider, event, settings)
    if request is None:
        log.info("%s event %s (%s) matches no payment request", provider, event.id, event.type)
        return "ignored"
    record.request_id = request.id
    _remember_ids(request, event)
    waited = bool(blockers(session, request.customer_id, "delivery"))
    handler = {
        PAID: _paid,
        PAYMENT_FAILED: _failed,
        CHECKOUT_EXPIRED: _expired,
        SUBSCRIPTION: _subscription,
        REFUND: _refund,
    }[event.action]
    changed = handler(session, request, event, settings)
    record.outcome = "applied" if changed else "ignored"
    if changed and waited and not blockers(session, request.customer_id, "delivery"):
        _resume_delivery(session, request, settings)
    return record.outcome


def _find_refunded(
    session: Session, provider: str, event: ProviderEvent, settings: Settings
) -> PaymentRequest | None:
    """A refund that names its payment by an id Ymer never saw: Stripe names the
    PaymentIntent, and a subscription's payment is recorded under its invoice. The
    provider says which other ids the payment goes by."""
    try:
        aliases = get_provider(provider, settings).refund_aliases(event)
    except BillingError as exc:
        # Not ignored: it would never be counted. The provider delivers it again.
        log.warning("Could not ask %s which payment refund %s is of: %s", provider, event.id, exc)
        raise RetryLater(f"refund {event.id} waits for {provider} to say what it refunds") from exc
    if not aliases:
        return None
    event.payment_aliases.extend(aliases)
    return find_request(session, provider, event)


def _remember_ids(request: PaymentRequest, event: ProviderEvent) -> None:
    if event.customer_id and not request.provider_customer_id:
        request.provider_customer_id = event.customer_id
    if event.subscription_id and not request.subscription_id:
        request.subscription_id = event.subscription_id


def _customer(session: Session, request: PaymentRequest) -> CustomerProject | None:
    return session.get(CustomerProject, request.customer_id)


def _paid(session: Session, request: PaymentRequest, event: ProviderEvent, settings) -> bool:
    from ymer.portal import add_event
    from ymer.portal_mail import notify_customer, notify_team

    payment_id = event.payment_id or event.checkout_id
    amount = event.amount if event.amount is not None else request.amount
    currency = (event.currency or request.currency).lower()[:3]
    if payment_id and _payment_row(session, request.provider, [payment_id]) is None:
        try:
            # Two event types for one payment can arrive at once (Stripe's
            # checkout.session.completed and invoice.paid): the unique key settles it.
            with session.begin_nested():
                session.add(
                    BillingPayment(
                        workspace_id=request.workspace_id,
                        request_id=request.id,
                        provider=request.provider,
                        provider_payment_id=payment_id[:255],
                        amount=amount,
                        currency=currency,
                        status=BillingPaymentStatus.SUCCEEDED.value,
                        created_at=_now(),
                    )
                )
                session.flush()
        except IntegrityError:
            log.info("Payment %s was recorded by another delivery", payment_id)
    first = request.paid_at is None
    if first:
        request.paid_at = _now()
        request.payment_id = request.payment_id or payment_id
    request.last_error = None
    request.checkout_url = None
    if request.kind == PaymentKind.ONE_TIME.value:
        if request.status in (PaymentStatus.OPEN.value, PaymentStatus.CANCELED.value):
            request.status = PaymentStatus.PAID.value
    elif request.status != PaymentStatus.CANCELED.value:
        request.status = PaymentStatus.ACTIVE.value
    elif first and request.ended_by != "provider":
        # A first payment of a request withdrawn while the customer was paying: the
        # subscription now runs, and the team sees it. One the provider already ended
        # stays ended; the payment is still counted.
        request.status = PaymentStatus.ACTIVE.value
        request.canceled_at = None
        request.ended_by = None
    if event.period_end:
        request.current_period_end = event.period_end
    elif first and request.kind == PaymentKind.RECURRING.value and request.provider == "fake":
        from ymer.billing.fake import period_end

        request.current_period_end = period_end(request)
    if first:
        customer = _customer(session, request)
        if customer is not None:
            # What was collected (with tax, say), not only what was asked for.
            text = f"{request.title}: {format_amount(amount, currency)}"
            add_event(
                session,
                customer,
                CustomerEventKind.PAYMENT_RECEIVED,
                author="customer",
                body=text,
            )
            notify_customer(session, customer, "payment_received", body=text, settings=settings)
            notify_team(session, customer, "paid", body=text, settings=settings)
        audit.record(
            "billing.paid",
            workspace_id=request.workspace_id,
            details={"request": str(request.id), "provider": request.provider},
        )
    return True


def _failed(session: Session, request: PaymentRequest, event: ProviderEvent, settings) -> bool:
    from ymer.portal_mail import notify_team

    row = _payment_row(session, request.provider, [event.payment_id or ""])
    if row is not None:
        return False  # a failed attempt of an invoice that was paid after all
    request.last_error = (event.error or "A payment did not go through.")[:500]
    if request.status == PaymentStatus.ACTIVE.value:
        request.status = PaymentStatus.PAST_DUE.value
        customer = _customer(session, request)
        if customer is not None:
            notify_team(
                session,
                customer,
                "payment_failed",
                body=f"{request.title}: {request.last_error}",
                settings=settings,
            )
    return True


def _expired(session: Session, request: PaymentRequest, event: ProviderEvent, settings) -> bool:
    if request.status != PaymentStatus.OPEN.value or request.checkout_id != event.checkout_id:
        return False
    request.checkout_url = None
    request.checkout_created_at = None
    return True


def _subscription(
    session: Session, request: PaymentRequest, event: ProviderEvent, settings
) -> bool:
    from ymer.portal_mail import notify_team

    if request.kind != PaymentKind.RECURRING.value:
        return False
    if event.period_end:
        request.current_period_end = event.period_end
    if event.cancel_at_period_end is not None:
        request.cancel_at_period_end = event.cancel_at_period_end
    before = request.status
    if event.status == "active":
        # Running counts once money came in (the payment event does that); a
        # subscription the provider already ended is not revived by an old event.
        if request.paid_at is not None and before != PaymentStatus.CANCELED.value:
            request.status = PaymentStatus.ACTIVE.value
            request.last_error = None
    elif event.status == "past_due":
        if before in (PaymentStatus.ACTIVE.value, PaymentStatus.OPEN.value):
            request.status = PaymentStatus.PAST_DUE.value
    elif event.status == "canceled" and before != PaymentStatus.CANCELED.value:
        request.status = PaymentStatus.CANCELED.value
        request.canceled_at = _now()
        request.cancel_at_period_end = False
        request.ended_by = "provider"
        customer = _customer(session, request)
        if customer is not None and before in (
            PaymentStatus.ACTIVE.value,
            PaymentStatus.PAST_DUE.value,
        ):
            notify_team(
                session, customer, "subscription_ended", body=request.title, settings=settings
            )
    return True


def _refund(session: Session, request: PaymentRequest, event: ProviderEvent, settings) -> bool:
    row = _payment_row(session, request.provider, [event.payment_id or "", *event.payment_aliases])
    if row is None:
        # A refund ahead of its payment: applied once the payment is known.
        raise RetryLater(f"refund {event.id} waits for its payment")
    if event.refunded_total is not None:
        # Stripe's total is cumulative; an older event never lowers it.
        row.refunded_amount = max(row.refunded_amount, min(event.refunded_total, row.amount))
    elif event.refunded_delta:
        row.refunded_amount = min(row.refunded_amount + event.refunded_delta, row.amount)
    if row.refunded_amount >= row.amount:
        row.status = BillingPaymentStatus.REFUNDED.value
    if request.kind == PaymentKind.ONE_TIME.value and all(
        p.status == BillingPaymentStatus.REFUNDED.value for p in payments_of(session, request.id)
    ):
        request.status = PaymentStatus.REFUNDED.value
    return True


# --- gates ------------------------------------------------------------------------------------


def _spent(request: PaymentRequest) -> bool:
    """Paid once and now over, so the customer cannot pay it again."""
    if request.status == PaymentStatus.REFUNDED.value:
        return True
    # A subscription that ran and then ended (not one withdrawn before it was paid).
    return request.status == PaymentStatus.CANCELED.value and request.paid_at is not None


def _blocks(request: PaymentRequest) -> bool:
    if request.status in (PaymentStatus.OPEN.value, PaymentStatus.PAST_DUE.value):
        return True
    if request.status in SETTLED and request.paid_at is None:
        return True  # running, says the provider, but no money came in yet
    return _spent(request)


def can_waive(request: PaymentRequest) -> bool:
    """A spent request would hold its step back for good: no payment can clear it, so
    the team may let it go (``waive_gate``)."""
    return request.gate != PaymentGate.NONE.value and _spent(request)


def blockers(session: Session, customer_id: uuid.UUID, step: str) -> list[PaymentRequest]:
    """Payment requests holding ``step`` back: approve (the brief) or delivery (download
    and deploy). Delivery also waits for anything approval waited for."""
    gates = {"approve": {"approve"}, "delivery": {"approve", "delivery"}}[step]
    return [r for r in requests_of(session, customer_id) if r.gate in gates and _blocks(r)]


def delivery_hold(session: Session, customer_id: uuid.UUID) -> str | None:
    """What the customer's download waits for: ``payment`` while a payment they can
    still make holds delivery back, ``team`` when only payments they can no longer make
    do (an owner lets those go), None when nothing does."""
    waiting = blockers(session, customer_id, "delivery")
    if not waiting:
        return None
    return "team" if all(_spent(r) for r in waiting) else "payment"


def gate_problem(session: Session, customer_id: uuid.UUID, step: str) -> str | None:
    waiting = blockers(session, customer_id, step)
    if not waiting:
        return None
    unpaid = [r for r in waiting if not _spent(r)]
    spent = [r for r in waiting if _spent(r)]
    parts = []
    if unpaid:
        names = ", ".join(f"“{r.title}”" for r in unpaid[:3])
        if step == "approve":
            parts.append(
                f"The customer has not paid {names} yet, which approving the brief waits for."
            )
        else:
            parts.append(f"Delivery waits for the customer to pay {names}.")
    if spent:
        # Nothing the customer does clears these; say so, and who can.
        names = ", ".join(
            f"“{r.title}” ({'refunded' if r.status == PaymentStatus.REFUNDED.value else 'ended'})"
            for r in spent[:3]
        )
        what = "Approving the brief" if step == "approve" else "Delivery"
        it = "it" if len(spent) == 1 else "them"
        parts.append(
            f"{what} waits for {names}, which the customer can no longer pay. An owner can "
            f"stop waiting for {it} under the customer's payments."
        )
    return " ".join(parts)


# --- JSON ---------------------------------------------------------------------------------------


def request_json(
    session: Session, request: PaymentRequest, *, for_team: bool, history: bool = True
) -> dict:
    out = {
        "id": str(request.id),
        "title": request.title,
        "description": request.description,
        "amount": request.amount,
        "currency": request.currency,
        "amount_text": describe_amount(request),
        "kind": request.kind,
        "interval": request.interval,
        "gate": request.gate,
        "status": request.status,
        "provider": request.provider,
        "provider_label": LABELS.get(request.provider, request.provider),
        "paid_at": _iso(request.paid_at),
        "canceled_at": _iso(request.canceled_at),
        "cancel_at_period_end": request.cancel_at_period_end,
        "current_period_end": _iso(request.current_period_end),
        "created_at": _iso(request.created_at),
        "can_pay": request.status == PaymentStatus.OPEN.value,
        "can_manage": request.kind == PaymentKind.RECURRING.value
        and request.status in (PaymentStatus.ACTIVE.value, PaymentStatus.PAST_DUE.value)
        and bool(request.provider_customer_id or request.provider == "fake"),
        # The customer sees that a payment failed, not the provider's reason.
        "failed": bool(request.last_error),
    }
    if for_team:
        out["last_error"] = request.last_error
        out["can_cancel"] = request.status == PaymentStatus.OPEN.value or (
            request.kind == PaymentKind.RECURRING.value
            and request.status in (PaymentStatus.ACTIVE.value, PaymentStatus.PAST_DUE.value)
            and not request.cancel_at_period_end
        )
        out["can_waive"] = can_waive(request)
        out["provider_ids"] = {
            "customer": request.provider_customer_id,
            "subscription": request.subscription_id,
            "payment": request.payment_id,
        }
    if for_team and history:
        out["payments"] = [
            {
                "amount": p.amount,
                "currency": p.currency,
                "status": p.status,
                "refunded_amount": p.refunded_amount,
                "at": _iso(p.created_at),
            }
            for p in payments_of(session, request.id)
        ]
    return out


def customer_payments(session: Session, customer: CustomerProject, *, for_team: bool) -> list:
    rows = requests_of(session, customer.id)
    if not for_team:
        # Requests withdrawn before anything was paid are of no interest to the customer.
        rows = [
            r for r in rows if not (r.status == PaymentStatus.CANCELED.value and r.paid_at is None)
        ]
    return [request_json(session, r, for_team=for_team) for r in rows]


def summary(session: Session, workspace_id: uuid.UUID) -> dict:
    """Money in, money asked for, and subscriptions, per currency; and every request."""
    totals: dict[str, dict[str, int]] = {}

    def bucket(currency: str) -> dict[str, int]:
        return totals.setdefault(
            currency, {"received": 0, "refunded": 0, "outstanding": 0, "monthly": 0}
        )

    for p in session.scalars(
        select(BillingPayment).where(BillingPayment.workspace_id == workspace_id)
    ):
        b = bucket(p.currency)
        b["received"] += p.amount - p.refunded_amount
        b["refunded"] += p.refunded_amount
    rows = session.execute(
        select(PaymentRequest, CustomerProject, Page)
        .join(CustomerProject, CustomerProject.id == PaymentRequest.customer_id)
        .join(Page, Page.id == CustomerProject.factory_id)
        .where(PaymentRequest.workspace_id == workspace_id)
        .order_by(PaymentRequest.created_at.desc())
    ).all()
    requests = []
    for request, customer, page in rows:
        b = bucket(request.currency)
        if request.status == PaymentStatus.OPEN.value:
            b["outstanding"] += request.amount
        if request.kind == PaymentKind.RECURRING.value and request.status in SETTLED | {
            PaymentStatus.PAST_DUE.value
        }:
            b["monthly"] += request.amount if request.interval == "month" else request.amount // 12
        data = request_json(session, request, for_team=True, history=False)
        data["customer"] = customer.name
        data["company"] = customer.company
        data["project"] = page.title
        data["page_id"] = str(page.id)
        requests.append(data)
    return {
        "totals": [{"currency": c, **v} for c, v in sorted(totals.items())],
        "requests": requests,
    }


# --- after a payment clears the way -------------------------------------------------------------


def _went_live(session: Session, factory_id: uuid.UUID, number: int) -> bool:
    """The release with this number, or a newer one, has been live at some time."""
    from ymer.models import FactoryDeployment, FactoryRelease

    return (
        session.scalar(
            select(FactoryDeployment.id)
            .join(FactoryRelease, FactoryRelease.id == FactoryDeployment.release_id)
            .where(
                FactoryDeployment.factory_id == factory_id,
                FactoryDeployment.live_at.is_not(None),
                FactoryRelease.number >= number,
            )
            .limit(1)
        )
        is not None
    )


def _resume_delivery(
    session: Session,
    request: PaymentRequest,
    settings: Settings,
    *,
    by: str = "payment",
    unless_went_live: bool = False,
) -> None:
    """The customer accepted a release while delivery waited for this payment: deploy it
    now, as acceptance would have, when the team turned automatic deploys on. ``by`` is
    what cleared the way, for the audit log. ``unless_went_live`` deploys nothing when
    the accepted release, or a newer one, was live before: the acceptance was acted on
    then, and the app is down now because the team took it down."""
    from ymer.factory import deploy
    from ymer.models import CustomerEvent, FactoryRelease

    customer = _customer(session, request)
    if customer is None:
        return
    number = session.scalar(
        select(CustomerEvent.release_number)
        .where(
            CustomerEvent.project_id == customer.id,
            CustomerEvent.kind == CustomerEventKind.RELEASE_ACCEPTED.value,
            CustomerEvent.release_number.is_not(None),
        )
        .order_by(CustomerEvent.created_at.desc())
        .limit(1)
    )
    if number is None:
        return
    release = session.scalar(
        select(FactoryRelease).where(
            FactoryRelease.factory_id == customer.factory_id, FactoryRelease.number == number
        )
    )
    target = deploy.target_for(session, customer.factory_id)
    if release is None or target is None or not target.auto_on_accept:
        return
    if unless_went_live and _went_live(session, customer.factory_id, release.number):
        return
    try:
        row, queued = deploy.request_deploy(
            session, release, target, settings, customer_id=customer.id, only_if_newer=True
        )
    except deploy.DeployError as exc:
        audit.record(
            "factory.deploy_skipped",
            workspace_id=customer.workspace_id,
            target=("page", customer.factory_id),
            details={"release": release.number, "reason": str(exc)[:300]},
        )
        return
    if not queued or row is None:
        return
    audit.record(
        "factory.deploy",
        workspace_id=customer.workspace_id,
        target=("page", customer.factory_id),
        details={"release": release.number, "kind": row.kind, "by": by},
    )
    session.info.setdefault(DEPLOYS_KEY, []).append(row.id)


def running_subscriptions(
    session: Session, *, page_ids=None, workspace_id: uuid.UUID | None = None
) -> int:
    """Subscriptions that will bill customers of these factories (pages, or a whole
    workspace) again. Deleting them would lose the only handle to stop them.

    Locks the scope's recurring requests first: a checkout being opened right now holds
    its request's lock (``start_checkout``), so this waits for it and then counts the
    page it opened, and a checkout asked for after this sees the request gone."""
    lock = (
        select(PaymentRequest.id)
        .join(CustomerProject, CustomerProject.id == PaymentRequest.customer_id)
        .where(PaymentRequest.kind == PaymentKind.RECURRING.value)
        .with_for_update(of=PaymentRequest)
    )
    if page_ids is not None:
        lock = lock.where(CustomerProject.factory_id.in_(list(page_ids)))
    if workspace_id is not None:
        lock = lock.where(PaymentRequest.workspace_id == workspace_id)
    session.execute(lock).all()
    query = (
        select(func.count())
        .select_from(PaymentRequest)
        .join(CustomerProject, CustomerProject.id == PaymentRequest.customer_id)
        .where(
            PaymentRequest.kind == PaymentKind.RECURRING.value,
            # One told to stop at the end of its period ends by itself.
            PaymentRequest.cancel_at_period_end.is_(False),
            or_(
                # A subscription Ymer knows of...
                and_(
                    PaymentRequest.subscription_id.is_not(None),
                    PaymentRequest.status.in_(
                        (
                            PaymentStatus.OPEN.value,
                            PaymentStatus.ACTIVE.value,
                            PaymentStatus.PAST_DUE.value,
                        )
                    ),
                ),
                # ...or a checkout page that may start one before its webhook arrives.
                # Withdrawing the request closes the page and lifts this.
                and_(
                    PaymentRequest.status == PaymentStatus.OPEN.value,
                    PaymentRequest.checkout_id.is_not(None),
                ),
            ),
        )
    )
    if page_ids is not None:
        query = query.where(CustomerProject.factory_id.in_(list(page_ids)))
    if workspace_id is not None:
        query = query.where(PaymentRequest.workspace_id == workspace_id)
    return session.scalar(query) or 0
