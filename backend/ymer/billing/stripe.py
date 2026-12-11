"""Stripe: Stripe Checkout for payments, the Stripe customer portal for subscriptions.

No Stripe SDK: a handful of form-encoded calls to the REST API. Webhooks are checked
against the endpoint's signing secret (``Stripe-Signature``: ``t=<time>,v1=<hmac>``, an
HMAC-SHA256 of ``"<t>.<raw body>"``).

Ymer's payment request id travels as metadata on the Checkout Session, its
PaymentIntent or subscription, so every later event finds its way back. Payloads of
both older API versions (``invoice.subscription``) and newer ones
(``invoice.parent.subscription_details``) are read. A refund of a subscription payment
names its invoice on older versions (``charge.invoice``); on newer ones Stripe is asked
which invoice the charge's PaymentIntent paid (``refund_aliases``).
"""

import hashlib
import hmac
import json
import uuid
from datetime import datetime
from typing import Any
from urllib.parse import quote, urlencode

from ymer.billing import base
from ymer.billing.base import (
    CHECKOUT_EXPIRED,
    IGNORE,
    PAID,
    PAYMENT_FAILED,
    REFUND,
    SUBSCRIPTION,
    BillingError,
    Checkout,
    ProviderEvent,
    WebhookError,
    dig,
    from_timestamp,
)
from ymer.config import Settings

SUBSCRIPTION_STATUS = {
    "active": "active",
    "trialing": "active",
    "past_due": "past_due",
    "unpaid": "past_due",
    "paused": "past_due",
    "canceled": "canceled",
    "incomplete_expired": "canceled",
}


# The first API version with invoice payments (GET /v1/invoice_payments). That call
# names it, so it works whatever version the account defaults to.
INVOICE_PAYMENTS_VERSION = "2025-03-31.basil"
# The longest, in seconds, that lookup waits for Stripe. It runs inside Stripe's own
# webhook, with a database transaction open, for every refund Ymer cannot place (on a
# shared Stripe account, refunds of things Ymer never sold too), so it gives up well
# before the time other calls are allowed (YMER_BILLING_TIMEOUT).
LOOKUP_TIMEOUT = 5.0


def flatten(params: dict, prefix: str = "") -> list[tuple[str, str]]:
    """Stripe's form encoding of nested data: a[b][0][c]=v."""
    out: list[tuple[str, str]] = []
    for key, value in params.items():
        name = f"{prefix}[{key}]" if prefix else str(key)
        if value is None:
            continue
        if isinstance(value, dict):
            out += flatten(value, name)
        elif isinstance(value, list):
            for i, item in enumerate(value):
                if isinstance(item, dict):
                    out += flatten(item, f"{name}[{i}]")
                else:
                    out.append((f"{name}[{i}]", str(item)))
        elif isinstance(value, bool):
            out.append((name, "true" if value else "false"))
        else:
            out.append((name, str(value)))
    return out


def _message(detail: dict) -> str | None:
    text = dig(detail, "error", "message")
    return f"Stripe: {text}" if text else None


class StripeProvider:
    name = "stripe"
    label = "Stripe"

    def __init__(self, settings: Settings):
        if not settings.stripe_secret_key or not settings.stripe_webhook_secret:
            raise BillingError(
                "Stripe needs YMER_STRIPE_SECRET_KEY and YMER_STRIPE_WEBHOOK_SECRET."
            )
        self.key = settings.stripe_secret_key
        self.webhook_secret = settings.stripe_webhook_secret
        self.base = settings.stripe_api_base.rstrip("/")
        self.timeout = settings.billing_timeout
        self.tolerance = settings.billing_webhook_tolerance

    @property
    def test_mode(self) -> bool:
        return self.key.startswith(("sk_test_", "rk_test_"))

    def _call(
        self,
        method: str,
        path: str,
        params: dict | None = None,
        *,
        idempotency_key: str = "",
        version: str = "",
        retries: int = 1,
        timeout: float | None = None,
    ) -> dict:
        headers = {
            "Authorization": f"Bearer {self.key}",
            "Accept": "application/json",
        }
        if version:
            headers["Stripe-Version"] = version
        data = None
        if params is not None:
            data = urlencode(flatten(params)).encode()
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key
        return base.call(
            "Stripe",
            method,
            self.base + path,
            headers=headers,
            data=data,
            timeout=self.timeout if timeout is None else timeout,
            message=_message,
            retries=retries,
        )

    # --- checkout ----------------------------------------------------------------------

    def create_checkout(
        self, request: Any, *, email: str, success_url: str, cancel_url: str, page_url: str
    ) -> Checkout:
        recurring = request.kind == "recurring"
        meta = {"payment_request_id": str(request.id), "workspace_id": str(request.workspace_id)}
        product: dict = {"name": request.title}
        if request.description.strip():
            product["description"] = request.description.strip()[:500]
        price: dict = {
            "currency": request.currency,
            "unit_amount": request.amount,
            "product_data": product,
        }
        if recurring:
            price["recurring"] = {"interval": request.interval}
        params: dict = {
            "mode": "subscription" if recurring else "payment",
            "line_items": [{"quantity": 1, "price_data": price}],
            "success_url": success_url,
            "cancel_url": cancel_url,
            "client_reference_id": str(request.id),
            "metadata": meta,
        }
        if request.provider_customer_id:
            params["customer"] = request.provider_customer_id
        else:
            params["customer_email"] = email
        if recurring:
            params["subscription_data"] = {"metadata": meta}
        else:
            # A customer record, so receipts and a later subscription share one customer.
            if not request.provider_customer_id:
                params["customer_creation"] = "always"
            params["payment_intent_data"] = {"metadata": meta}
        # One key per checkout opened: base.call's retry of this request cannot open two.
        session = self._call(
            "POST",
            "/v1/checkout/sessions",
            params,
            idempotency_key=f"ymer-checkout-{request.id}-{uuid.uuid4().hex}",
        )
        if not session.get("id") or not session.get("url"):
            raise BillingError("Stripe did not return a checkout page.")
        return Checkout(id=session["id"], url=session["url"])

    def expire_checkout(self, checkout_id: str) -> None:
        path = f"/v1/checkout/sessions/{quote(checkout_id, safe='')}"
        try:
            self._call("POST", f"{path}/expire", {})
            return
        except BillingError:
            # Stripe refuses to expire a session that is no longer open: see which it is.
            status = self._call("GET", path).get("status")
        if status == "expired":
            return
        if status == "complete":
            raise BillingError("The customer just paid this; it shows here in a moment.")
        raise BillingError("Stripe did not close the old payment page. Try again shortly.")

    def manage_url(self, request: Any, *, return_url: str) -> str:
        if not request.provider_customer_id:
            raise BillingError("Stripe has no customer for this payment yet.")
        session = self._call(
            "POST",
            "/v1/billing_portal/sessions",
            {"customer": request.provider_customer_id, "return_url": return_url},
        )
        if not session.get("url"):
            raise BillingError("Stripe did not return a customer portal link.")
        return session["url"]

    def cancel_subscription(self, request: Any) -> tuple[datetime | None, bool]:
        sub = self._call(
            "POST",
            f"/v1/subscriptions/{quote(request.subscription_id, safe='')}",
            {"cancel_at_period_end": True},
        )
        return _period_end(sub), False

    def refund_aliases(self, event: ProviderEvent) -> list[str]:
        """The invoices the refunded PaymentIntent paid. A subscription's payment is
        recorded under its invoice, and since API version 2025-03-31.basil a charge no
        longer names its invoice, so Stripe is asked."""
        if event.payment_aliases or not event.payment_id:
            return []  # the charge named its invoice (older versions), or no PaymentIntent
        query = urlencode(
            {"payment[type]": "payment_intent", "payment[payment_intent]": event.payment_id}
        )
        # Asked once and not for long: this runs while Stripe waits for its webhook's
        # answer, and a refund that could not be looked up is delivered again anyway.
        found = self._call(
            "GET",
            f"/v1/invoice_payments?{query}",
            version=INVOICE_PAYMENTS_VERSION,
            retries=0,
            timeout=min(self.timeout, LOOKUP_TIMEOUT),
        )
        rows = found.get("data")
        if not isinstance(rows, list):
            raise BillingError("Stripe sent an answer Ymer could not read.")
        # Only invoices this PaymentIntent paid (Stripe's guide filters the same way): a
        # payment still open or canceled put no money on its invoice, so a refund of it
        # takes none back from what Ymer recorded there.
        invoices = [
            _id(row.get("invoice"))
            for row in rows
            if isinstance(row, dict) and row.get("status") == "paid"
        ]
        return [invoice for invoice in invoices if invoice]

    # --- webhooks ----------------------------------------------------------------------

    def verify(self, body: bytes, header: str) -> None:
        parts: dict[str, list[str]] = {}
        for item in header.split(","):
            key, _, value = item.strip().partition("=")
            parts.setdefault(key, []).append(value)
        timestamp = (parts.get("t") or [""])[0]
        signatures = parts.get("v1") or []
        if not timestamp or not signatures:
            raise WebhookError("No Stripe signature.")
        base.check_age(timestamp, self.tolerance)
        signed = timestamp.encode() + b"." + body
        expected = hmac.new(self.webhook_secret.encode(), signed, hashlib.sha256).hexdigest()
        if not base.matches(expected, signatures):
            raise WebhookError("The Stripe signature does not match.")

    def parse_webhook(self, body: bytes, headers: dict[str, str]) -> ProviderEvent:
        self.verify(body, headers.get("stripe-signature", ""))
        data = base.read_json(body)
        return to_event(data)


def _period_end(sub: dict) -> datetime | None:
    # Newer API versions keep the period on each subscription item.
    end = sub.get("current_period_end")
    if end is None:
        items = dig(sub, "items", "data")
        if isinstance(items, list) and items:
            end = items[0].get("current_period_end")
    return from_timestamp(end)


def _invoice_subscription(obj: dict) -> tuple[str | None, str | None]:
    """An invoice's subscription and Ymer request id, in old and new payload shapes."""
    details = dig(obj, "parent", "subscription_details") or {}
    sub = obj.get("subscription") or details.get("subscription")
    if isinstance(sub, dict):
        sub = sub.get("id")
    meta = details.get("metadata") or dig(obj, "subscription_details", "metadata") or {}
    return sub, meta.get("payment_request_id")


def _id(value: Any) -> str | None:
    if isinstance(value, dict):
        return value.get("id")
    return value or None


def to_event(data: dict) -> ProviderEvent:
    event_id = data.get("id")
    kind = data.get("type")
    obj = dig(data, "data", "object")
    if not event_id or not kind or not isinstance(obj, dict):
        raise WebhookError("Not a Stripe event.")
    event = ProviderEvent(id=str(event_id), type=str(kind))
    meta = obj.get("metadata") or {}

    if kind.startswith("checkout.session."):
        event.request_id = meta.get("payment_request_id") or obj.get("client_reference_id")
        event.checkout_id = obj.get("id")
        event.customer_id = _id(obj.get("customer"))
        event.subscription_id = _id(obj.get("subscription"))
        # Subscriptions are paid by invoices; a renewal's invoice.paid names the same id.
        event.payment_id = _id(obj.get("invoice")) or _id(obj.get("payment_intent"))
        event.amount = obj.get("amount_total")
        event.currency = obj.get("currency")
        if kind in ("checkout.session.completed", "checkout.session.async_payment_succeeded"):
            # Bank debits and the like finish later: async_payment_succeeded says so.
            event.action = PAID if obj.get("payment_status") == "paid" else IGNORE
        elif kind == "checkout.session.async_payment_failed":
            event.action = PAYMENT_FAILED
            event.error = "The payment did not go through."
        elif kind == "checkout.session.expired":
            event.action = CHECKOUT_EXPIRED
        return event

    if kind in ("invoice.paid", "invoice.payment_failed"):
        sub, request_id = _invoice_subscription(obj)
        if not sub:
            return event  # a one-off invoice Ymer did not create
        event.subscription_id = sub
        event.request_id = request_id
        event.customer_id = _id(obj.get("customer"))
        event.payment_id = obj.get("id")
        event.currency = obj.get("currency")
        if kind == "invoice.paid":
            event.action = PAID
            event.amount = obj.get("amount_paid")
            lines = dig(obj, "lines", "data")
            if isinstance(lines, list) and lines:
                event.period_end = from_timestamp(dig(lines[0], "period", "end"))
        else:
            event.action = PAYMENT_FAILED
            event.error = "A subscription payment failed. Stripe will try again."
        return event

    if kind.startswith("customer.subscription."):
        event.action = SUBSCRIPTION
        event.request_id = meta.get("payment_request_id")
        event.subscription_id = obj.get("id")
        event.customer_id = _id(obj.get("customer"))
        status = "canceled" if kind == "customer.subscription.deleted" else obj.get("status")
        event.status = SUBSCRIPTION_STATUS.get(status or "")
        event.period_end = _period_end(obj)
        event.cancel_at_period_end = bool(obj.get("cancel_at_period_end") or obj.get("cancel_at"))
        return event

    if kind == "charge.refunded":
        event.action = REFUND
        event.payment_id = _id(obj.get("payment_intent"))
        invoice = _id(obj.get("invoice"))
        if invoice:
            event.payment_aliases.append(invoice)
        event.refunded_total = obj.get("amount_refunded")
        event.amount = obj.get("amount")
        event.currency = obj.get("currency")
        event.request_id = meta.get("payment_request_id")
        return event

    return event


def sign(secret: str, body: bytes, timestamp: int) -> str:
    """A ``Stripe-Signature`` header for ``body`` (tests and `flask billing-test-event`)."""
    mac = hmac.new(secret.encode(), str(timestamp).encode() + b"." + body, hashlib.sha256)
    return f"t={timestamp},v1={mac.hexdigest()}"


def event_body(kind: str, obj: dict, event_id: str = "evt_test") -> bytes:
    return json.dumps({"id": event_id, "type": kind, "data": {"object": obj}}).encode()
