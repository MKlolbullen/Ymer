"""Paddle Billing: Paddle is the merchant of record, so it collects and pays sales tax
and VAT itself, and the customer's receipt comes from Paddle.

A payment request becomes a Paddle transaction with a non-catalog price (nothing has to
be set up in Paddle's catalog first). Paddle's checkout runs in Paddle.js on a page of
the seller's own site: Ymer serves it at ``/pay/paddle/<request id>`` (the frontend's
``PaddleCheckoutPage``), passed as the transaction's ``checkout.url``. That domain must
be approved in Paddle (sandbox domains are approved automatically).

Webhooks (``Paddle-Signature: ts=<time>;h1=<hmac>``) are an HMAC-SHA256 of
``"<ts>:<raw body>"`` with the notification destination's secret.
"""

import hashlib
import hmac
import json
from datetime import datetime
from typing import Any
from urllib.parse import quote

from ymer.billing import base
from ymer.billing.base import (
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

API = {"sandbox": "https://sandbox-api.paddle.com", "production": "https://api.paddle.com"}

SUBSCRIPTION_STATUS = {
    "active": "active",
    "trialing": "active",
    "past_due": "past_due",
    "paused": "past_due",
    "canceled": "canceled",
}


def _message(detail: dict) -> str | None:
    text = dig(detail, "error", "detail") or dig(detail, "error", "code")
    return f"Paddle: {text}" if text else None


def _int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


class PaddleProvider:
    name = "paddle"
    label = "Paddle"

    def __init__(self, settings: Settings):
        if not (
            settings.paddle_api_key
            and settings.paddle_webhook_secret
            and settings.paddle_client_token
        ):
            raise BillingError(
                "Paddle needs YMER_PADDLE_API_KEY, YMER_PADDLE_WEBHOOK_SECRET and "
                "YMER_PADDLE_CLIENT_TOKEN."
            )
        self.key = settings.paddle_api_key
        self.webhook_secret = settings.paddle_webhook_secret
        self.environment = settings.paddle_environment
        self.base = (settings.paddle_api_base or API[settings.paddle_environment]).rstrip("/")
        self.timeout = settings.billing_timeout
        self.tolerance = settings.billing_webhook_tolerance

    @property
    def test_mode(self) -> bool:
        return self.environment == "sandbox"

    def _call(self, method: str, path: str, body: dict | None = None, *, retries: int = 1) -> dict:
        headers = {
            "Authorization": f"Bearer {self.key}",
            "Accept": "application/json",
            "Paddle-Version": "1",
        }
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        answer = base.call(
            "Paddle",
            method,
            self.base + path,
            headers=headers,
            data=data,
            timeout=self.timeout,
            message=_message,
            retries=retries,
        )
        return answer.get("data") or {}

    # --- checkout ----------------------------------------------------------------------

    def create_checkout(
        self, request: Any, *, email: str, success_url: str, cancel_url: str, page_url: str
    ) -> Checkout:
        product: dict = {"name": request.title, "tax_category": "standard"}
        if request.description.strip():
            product["description"] = request.description.strip()[:2000]
        price: dict = {
            # Paddle's internal description of the price (shown in its dashboard).
            "description": request.title,
            "name": request.title,
            "unit_price": {
                "amount": str(request.amount),
                "currency_code": request.currency.upper(),
            },
            "product": product,
        }
        if request.kind == "recurring":
            price["billing_cycle"] = {"interval": request.interval, "frequency": 1}
        body: dict = {
            "items": [{"quantity": 1, "price": price}],
            "currency_code": request.currency.upper(),
            "collection_mode": "automatic",
            "custom_data": {
                "payment_request_id": str(request.id),
                "workspace_id": str(request.workspace_id),
            },
            "checkout": {"url": page_url},
        }
        if request.provider_customer_id:
            body["customer_id"] = request.provider_customer_id
        # Paddle has no idempotency keys: a create is never repeated after a timeout,
        # which could leave a second transaction. The customer simply tries again.
        txn = self._call("POST", "/transactions", body, retries=0)
        url = dig(txn, "checkout", "url")
        if not txn.get("id") or not url:
            raise BillingError(
                "Paddle did not return a checkout link. Check that this site's domain is "
                "approved in Paddle (Checkout > Website approval)."
            )
        return Checkout(id=txn["id"], url=url)

    def expire_checkout(self, checkout_id: str) -> None:
        # A draft or ready transaction can still be paid through its checkout link, so
        # it is canceled; Paddle refuses that once it is canceled, paid or completed.
        path = f"/transactions/{quote(checkout_id, safe='')}"
        try:
            self._call("PATCH", path, {"status": "canceled"})
            return
        except BillingError:
            status = self._call("GET", path).get("status")
        if status == "canceled":
            return
        if status in ("paid", "completed", "billed"):
            raise BillingError("The customer just paid this; it shows here in a moment.")
        raise BillingError("Paddle did not close the old payment page. Try again shortly.")

    def manage_url(self, request: Any, *, return_url: str) -> str:
        if not request.provider_customer_id:
            raise BillingError("Paddle has no customer for this payment yet.")
        body = {"subscription_ids": [request.subscription_id]} if request.subscription_id else {}
        session = self._call(
            "POST",
            f"/customers/{quote(request.provider_customer_id, safe='')}/portal-sessions",
            body,
        )
        url = dig(session, "urls", "general", "overview")
        if not url:
            raise BillingError("Paddle did not return a customer portal link.")
        return url

    def cancel_subscription(self, request: Any) -> tuple[datetime | None, bool]:
        sub = self._call(
            "POST",
            f"/subscriptions/{quote(request.subscription_id, safe='')}/cancel",
            {"effective_from": "next_billing_period"},
        )
        end = from_timestamp(dig(sub, "scheduled_change", "effective_at")) or from_timestamp(
            dig(sub, "current_billing_period", "ends_at")
        )
        return end, sub.get("status") == "canceled"

    def refund_aliases(self, event: ProviderEvent) -> list[str]:
        # An adjustment names its transaction, which is what Ymer records.
        return []

    # --- webhooks ----------------------------------------------------------------------

    def verify(self, body: bytes, header: str) -> None:
        timestamp = ""
        signatures: list[str] = []
        for item in header.split(";"):
            key, _, value = item.strip().partition("=")
            if key == "ts":
                timestamp = value
            elif key == "h1":
                signatures.append(value)
        if not timestamp or not signatures:
            raise WebhookError("No Paddle signature.")
        base.check_age(timestamp, self.tolerance)
        signed = timestamp.encode() + b":" + body
        expected = hmac.new(self.webhook_secret.encode(), signed, hashlib.sha256).hexdigest()
        if not base.matches(expected, signatures):
            raise WebhookError("The Paddle signature does not match.")

    def parse_webhook(self, body: bytes, headers: dict[str, str]) -> ProviderEvent:
        self.verify(body, headers.get("paddle-signature", ""))
        return to_event(base.read_json(body))


def to_event(data: dict) -> ProviderEvent:
    event_id = data.get("event_id")
    kind = data.get("event_type")
    obj = data.get("data")
    if not event_id or not kind or not isinstance(obj, dict):
        raise WebhookError("Not a Paddle event.")
    event = ProviderEvent(id=str(event_id), type=str(kind))
    custom = obj.get("custom_data") or {}

    if kind in ("transaction.completed", "transaction.payment_failed"):
        event.request_id = custom.get("payment_request_id")
        event.checkout_id = obj.get("id")
        event.payment_id = obj.get("id")
        event.customer_id = obj.get("customer_id")
        event.subscription_id = obj.get("subscription_id")
        event.currency = (obj.get("currency_code") or "").lower() or None
        if kind == "transaction.completed":
            event.action = PAID
            event.amount = _int(dig(obj, "details", "totals", "grand_total"))
            event.period_end = from_timestamp(dig(obj, "billing_period", "ends_at"))
        else:
            event.action = PAYMENT_FAILED
            payments = obj.get("payments") or []
            code = payments[0].get("error_code") if payments else None
            event.error = (
                f"The payment did not go through ({code})."
                if code
                else ("The payment did not go through.")
            )
        return event

    if kind.startswith("subscription."):
        event.action = SUBSCRIPTION
        event.request_id = custom.get("payment_request_id")
        event.subscription_id = obj.get("id")
        event.customer_id = obj.get("customer_id")
        # subscription.created names the transaction that started it: our checkout.
        event.checkout_id = obj.get("transaction_id")
        event.status = SUBSCRIPTION_STATUS.get(obj.get("status") or "")
        event.period_end = from_timestamp(dig(obj, "current_billing_period", "ends_at"))
        event.cancel_at_period_end = dig(obj, "scheduled_change", "action") == "cancel"
        return event

    if kind in ("adjustment.created", "adjustment.updated"):
        if obj.get("action") != "refund" or obj.get("status") != "approved":
            return event
        event.action = REFUND
        event.payment_id = obj.get("transaction_id")
        event.subscription_id = obj.get("subscription_id")
        event.refunded_delta = _int(dig(obj, "totals", "total"))
        event.currency = (obj.get("currency_code") or "").lower() or None
        return event

    event.action = IGNORE
    return event


def sign(secret: str, body: bytes, timestamp: int) -> str:
    """A ``Paddle-Signature`` header for ``body`` (tests)."""
    mac = hmac.new(secret.encode(), str(timestamp).encode() + b":" + body, hashlib.sha256)
    return f"ts={timestamp};h1={mac.hexdigest()}"


def event_body(kind: str, obj: dict, event_id: str = "evt_test") -> bytes:
    return json.dumps(
        {
            "event_id": event_id,
            "event_type": kind,
            "occurred_at": "2026-12-11T10:00:00Z",
            "data": obj,
        }
    ).encode()
