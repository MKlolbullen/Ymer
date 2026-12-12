"""Billing: payment requests to portal customers, Stripe and Paddle behind one interface,
signed webhooks applied once, gates on approval and delivery, and the team's totals.

No real Stripe or Paddle account is used: the providers' HTTP APIs are stood in for by
a small local server that records what Ymer sends, and webhooks are signed here with
the same scheme the providers use."""

import io
import json
import threading
import time
import zipfile
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace
from urllib.parse import parse_qsl

import pytest
from sqlalchemy import event

from tests.factories import make_user, make_workspace
from ymer import billing, mail
from ymer.billing import base as base_mod
from ymer.billing import paddle as paddle_mod
from ymer.billing import service
from ymer.billing import stripe as stripe_mod
from ymer.billing.base import BillingError, WebhookError, format_amount, parse_amount
from ymer.db import db_session
from ymer.factory import deploy as deploy_mod
from ymer.factory.runner import work_deploys_once, work_once
from ymer.models import (
    AuditEvent,
    BillingEvent,
    BillingPayment,
    CustomerEvent,
    CustomerProject,
    FactoryDeployment,
    FactoryFile,
    FactoryRelease,
    PaymentRequest,
    Role,
)

BASE = "https://ymer.example.com"
STRIPE_WHSEC = "whsec_test_secret"
PADDLE_KEY = "paddle-key"  # stand-in, not a real key
PADDLE_WHSEC = "pdl_ntfset_test_secret"

IDEA = {
    "name": "Grace Hopper",
    "email": "grace@example.com",
    "company": "Harbour Tours",
    "title": "Boat booking app",
    "idea": "Customers book a seat on our harbour boat tours.",
    "goals": "",
    "audience": "",
    "platforms": ["web"],
    "timeline": "",
    "budget": "",
}


def set_settings(app, **changes):
    app.extensions["ymer_settings"] = app.extensions["ymer_settings"].model_copy(update=changes)


# --- a stand-in for the providers' HTTP APIs -----------------------------------------------------


UNSET = object()


class FakeApi:
    """Answers Stripe- and Paddle-shaped calls and remembers each request."""

    def __init__(self):
        self.calls: list[SimpleNamespace] = []
        # Set to "open" or "complete"/"completed" to make closing a checkout fail.
        self.refuse_close: str | None = None
        # Stripe: the invoice a PaymentIntent paid, as GET /v1/invoice_payments tells it.
        self.invoice_of: dict[str, str] = {}
        # Set to an HTTP status to make that lookup fail.
        self.refuse_lookup: int | None = None
        # What became of the PaymentIntent's payment on that invoice: paid, open, canceled.
        self.invoice_payment_status = "paid"
        # Set to any JSON to answer that lookup with it instead (a list, a string, null).
        self.lookup_answer = UNSET
        # Set to an unset threading.Event to keep that lookup waiting until it is set.
        self.hold_lookup: threading.Event | None = None
        api = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _answer(self):
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b""
                ctype = self.headers.get("Content-Type", "")
                if "json" in ctype:
                    body = json.loads(raw or b"{}")
                else:
                    body = dict(parse_qsl(raw.decode()))
                api.calls.append(
                    SimpleNamespace(
                        method=self.command, path=self.path, body=body, headers=dict(self.headers)
                    )
                )
                status, answer = api.route(self.command, self.path, body)
                data = json.dumps(answer).encode()
                try:
                    self.send_response(status)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                except OSError:
                    pass  # the caller stopped waiting for a held answer

            do_GET = do_POST = do_PATCH = do_DELETE = _answer

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def route(self, method, path, body):
        n = len(self.calls)
        # Stripe
        if path == "/v1/checkout/sessions":
            return 200, {"id": f"cs_test_{n}", "url": f"https://checkout.stripe.com/c/pay/cs_{n}"}
        if path.startswith("/v1/checkout/sessions/") and path.endswith("/expire"):
            if self.refuse_close:
                return 400, {"error": {"message": "This Checkout Session is not open."}}
            return 200, {"id": path.split("/")[4], "status": "expired"}
        if path.startswith("/v1/checkout/sessions/") and method == "GET":
            return 200, {"id": path.split("/")[4], "status": self.refuse_close or "expired"}
        if path == "/v1/billing_portal/sessions":
            return 200, {"url": "https://billing.stripe.com/p/session/test"}
        if path.startswith("/v1/invoice_payments?") and method == "GET":
            if self.hold_lookup is not None:
                self.hold_lookup.wait(3)
            if self.refuse_lookup:
                return self.refuse_lookup, {"error": {"message": "Not now."}}
            if self.lookup_answer is not UNSET:
                return 200, self.lookup_answer
            intent = dict(parse_qsl(path.split("?", 1)[1])).get("payment[payment_intent]", "")
            found = [
                {
                    "id": f"inpay_test_{n}",
                    "object": "invoice_payment",
                    "invoice": self.invoice_of[intent],
                    "payment": {"type": "payment_intent", "payment_intent": intent},
                    "status": self.invoice_payment_status,
                }
                for _ in range(intent in self.invoice_of)
            ]
            return 200, {"object": "list", "url": "/v1/invoice_payments", "data": found}
        if path.startswith("/v1/subscriptions/"):
            return 200, {
                "id": path.rsplit("/", 1)[1],
                "cancel_at_period_end": True,
                "items": {"data": [{"current_period_end": 1_900_000_000}]},
            }
        # Paddle
        if path == "/transactions":
            txn = f"txn_test_{n}"
            return 201, {
                "data": {"id": txn, "checkout": {"url": f"{body['checkout']['url']}?_ptxn={txn}"}}
            }
        if path.startswith("/transactions/") and method == "PATCH":
            if self.refuse_close:
                return 400, {"error": {"detail": "Transaction cannot be canceled."}}
            return 200, {"data": {"id": path.split("/")[2], "status": body["status"]}}
        if path.startswith("/transactions/") and method == "GET":
            return 200, {"data": {"id": path.split("/")[2], "status": self.refuse_close}}
        if path.endswith("/portal-sessions"):
            return 201, {
                "data": {"urls": {"general": {"overview": "https://customer-portal.paddle.com/x"}}}
            }
        if path.endswith("/cancel"):
            return 200, {
                "data": {
                    "status": "active",
                    "scheduled_change": {
                        "action": "cancel",
                        "effective_at": "2027-01-11T00:00:00Z",
                    },
                }
            }
        return 404, {"error": {"message": "No such route", "detail": "No such route"}}

    def close(self):
        self.server.shutdown()


@pytest.fixture
def api():
    server = FakeApi()
    yield server
    server.close()


@pytest.fixture
def outbox():
    mail.sent.clear()
    yield mail.sent
    mail.sent.clear()


@pytest.fixture
def shop(app, db, client, outbox, api):
    set_settings(
        app,
        email_backend="memory",
        email_send_inline=True,
        public_url=BASE,
        billing_provider="auto",
        stripe_secret_key="sk_test_123",
        stripe_webhook_secret=STRIPE_WHSEC,
        stripe_api_base=api.url,
        paddle_api_key=PADDLE_KEY,
        paddle_webhook_secret=PADDLE_WHSEC,
        paddle_client_token="test_client_token",
        paddle_environment="sandbox",
        paddle_api_base=api.url,
    )
    owner = make_user(app, "owner")
    editor = make_user(app, "editor")
    viewer = make_user(app, "viewer")
    ws = make_workspace(owner, {editor: Role.EDITOR, viewer: Role.VIEWER})
    base = f"/api/workspaces/{ws.id}"
    form = client.put(
        f"{base}/intake-portal", json={"enabled": True}, headers=owner.headers
    ).get_json()["portal"]["path"]
    resp = client.post("/api" + form, json=IDEA)
    assert resp.status_code == 201
    portal = "/api" + resp.get_json()["path"]
    customer = db_session.query(CustomerProject).one()
    factory = f"{base}/factories/{customer.factory_id}"
    assert client.post(f"{factory}/customer/accept", headers=editor.headers).status_code == 200
    payments = f"{factory}/customer/payments"
    return SimpleNamespace(**locals())


def _ask(client, shop, **body):
    resp = client.post(
        shop.payments,
        json={"title": "Deposit", "amount": "1250.00", **body},
        headers=shop.owner.headers,
    )
    assert resp.status_code == 201, resp.get_json()
    # Rows made in one test transaction share created_at, so find the new one by id.
    answer = resp.get_json()
    return next(p for p in answer["payments"] if p["id"] == answer["created"])


def _stripe(client, kind, obj, event_id, *, secret=STRIPE_WHSEC, at=None):
    body = stripe_mod.event_body(kind, obj, event_id)
    header = stripe_mod.sign(secret, body, at or int(time.time()))
    return client.post(
        "/api/billing/webhooks/stripe",
        data=body,
        headers={"Stripe-Signature": header, "Content-Type": "application/json"},
    )


def _paddle(client, kind, obj, event_id, *, secret=PADDLE_WHSEC):
    body = paddle_mod.event_body(kind, obj, event_id)
    header = paddle_mod.sign(secret, body, int(time.time()))
    return client.post(
        "/api/billing/webhooks/paddle",
        data=body,
        headers={"Paddle-Signature": header, "Content-Type": "application/json"},
    )


# --- money and configuration ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "currency", "minor"),
    [
        ("1250", "usd", 125000),
        ("1250.5", "eur", 125050),
        ("1 250,50", "sek", 125050),
        ("1,250.00", "usd", 125000),
        ("5000", "jpy", 5000),
        # Whole krónur, counted in hundredths as Stripe wants them.
        ("5", "isk", 500),
        ("1 250,00", "isk", 125000),
    ],
)
def test_amounts_are_read_as_people_write_them(text, currency, minor):
    assert parse_amount(text, currency) == minor


@pytest.mark.parametrize(
    ("text", "currency"),
    [
        ("0", "usd"),
        ("-5", "usd"),
        ("1.234", "usd"),
        ("12.5", "jpy"),
        ("100.50", "isk"),
        ("0.5", "isk"),
        ("abc", "usd"),
        ("1", "kwd"),
        ("Infinity", "usd"),
        ("sNaN", "usd"),
        ("1e200000", "usd"),
        ("1.0000000000000000000000000001", "usd"),
        ("1000000", "usd"),
        ("5", "us1"),
    ],
)
def test_bad_amounts_are_refused(text, currency):
    with pytest.raises(ValueError):
        parse_amount(text, currency)


def test_amounts_are_shown_in_their_currency():
    assert format_amount(125050, "usd") == "1,250.50 USD"
    assert format_amount(5000, "jpy") == "5,000 JPY"


def test_providers_come_from_the_keys_that_are_set(app):
    # From a known baseline, whatever a developer's own environment sets.
    settings = app.extensions["ymer_settings"].model_copy(
        update={
            "billing_provider": "auto",
            "env": "development",
            "stripe_secret_key": None,
            "stripe_webhook_secret": None,
            "paddle_api_key": None,
            "paddle_webhook_secret": None,
            "paddle_client_token": None,
            "paddle_environment": "sandbox",
        }
    )
    assert billing.configured(settings) == []
    assert billing.default_provider(settings) is None

    both = settings.model_copy(
        update={
            "stripe_secret_key": "sk_test_1",
            "stripe_webhook_secret": "whsec_1",
            "paddle_api_key": "k",
            "paddle_webhook_secret": "s",
            "paddle_client_token": "t",
        }
    )
    assert billing.configured(both) == ["stripe", "paddle"]
    assert billing.default_provider(both) == "stripe"  # auto prefers Stripe
    paddle_first = both.model_copy(update={"billing_provider": "paddle"})
    assert billing.default_provider(paddle_first) == "paddle"
    assert [p["test_mode"] for p in billing.describe(both)] == [True, True]
    off = both.model_copy(update={"billing_provider": "off"})
    # Off stops new requests; payments asked for earlier still reach their provider.
    assert billing.configured(off) == [] and billing.default_provider(off) is None
    assert billing.available(off) == ["stripe", "paddle"]
    assert billing.get_provider("paddle", off) is not None

    # Paddle needs its client token too; a missing key is reported, not guessed around.
    half = settings.model_copy(update={"billing_provider": "paddle", "paddle_api_key": "k"})
    assert billing.configured(half) == [] and "PADDLE_CLIENT_TOKEN" in billing.problem(half)

    fake = settings.model_copy(update={"billing_provider": "fake"})
    assert billing.configured(fake) == ["fake"]
    assert billing.configured(fake.model_copy(update={"env": "production"})) == []


# --- webhook signatures -----------------------------------------------------------------------


def _stripe_provider(app):
    settings = app.extensions["ymer_settings"].model_copy(
        update={"stripe_secret_key": "sk_test_1", "stripe_webhook_secret": STRIPE_WHSEC}
    )
    return stripe_mod.StripeProvider(settings)


def test_stripe_signatures_are_checked(app):
    provider = _stripe_provider(app)
    body = stripe_mod.event_body("checkout.session.expired", {"id": "cs_1"}, "evt_1")
    good = stripe_mod.sign(STRIPE_WHSEC, body, int(time.time()))
    assert provider.parse_webhook(body, {"stripe-signature": good}).checkout_id == "cs_1"
    for header in (
        stripe_mod.sign("whsec_wrong", body, int(time.time())),
        stripe_mod.sign(STRIPE_WHSEC, body, int(time.time()) - 3600),  # a replay
        "",
        "t=abc,v1=00",
    ):
        with pytest.raises(WebhookError):
            provider.parse_webhook(body, {"stripe-signature": header})
    with pytest.raises(WebhookError):  # a body changed after signing
        provider.parse_webhook(body + b" ", {"stripe-signature": good})


def test_paddle_signatures_are_checked(app):
    settings = app.extensions["ymer_settings"].model_copy(
        update={
            "paddle_api_key": "k",
            "paddle_webhook_secret": PADDLE_WHSEC,
            "paddle_client_token": "t",
        }
    )
    provider = paddle_mod.PaddleProvider(settings)
    body = paddle_mod.event_body("transaction.completed", {"id": "txn_1"}, "evt_1")
    good = paddle_mod.sign(PADDLE_WHSEC, body, int(time.time()))
    assert provider.parse_webhook(body, {"paddle-signature": good}).payment_id == "txn_1"
    for header in (paddle_mod.sign("wrong", body, int(time.time())), "ts=1;h1=00", ""):
        with pytest.raises(WebhookError):
            provider.parse_webhook(body, {"paddle-signature": header})


def test_stripe_form_encoding_of_nested_data():
    flat = stripe_mod.flatten(
        {"mode": "payment", "line_items": [{"quantity": 1, "price_data": {"currency": "usd"}}]}
    )
    assert ("line_items[0][quantity]", "1") in flat
    assert ("line_items[0][price_data][currency]", "usd") in flat


# --- asking for a payment ---------------------------------------------------------------------


def test_only_owners_ask_for_payments(client, shop):
    for who in (shop.editor, shop.viewer):
        resp = client.post(
            shop.payments, json={"title": "Deposit", "amount": "10"}, headers=who.headers
        )
        assert resp.status_code == 409
    listed = client.get(shop.payments, headers=shop.viewer.headers).get_json()
    assert listed["payments"] == [] and listed["can_request"] is False
    assert listed["provider"] == "stripe" and len(listed["providers"]) == 2
    assert client.get(f"{shop.base}/billing", headers=shop.editor.headers).status_code == 403


def test_a_payment_request_reaches_the_customer(client, shop, outbox):
    made = _ask(client, shop, description="Half up front.", gate="approve")
    assert made["amount"] == 125000 and made["currency"] == "usd" and made["provider"] == "stripe"
    assert made["status"] == "open" and made["can_pay"] and made["gate"] == "approve"

    project = client.get(shop.portal).get_json()["project"]
    (seen,) = project["payments"]
    assert seen["amount_text"] == "1,250.00 USD" and "provider_ids" not in seen
    assert "last_error" not in seen and "payments" not in seen
    kinds = [e["kind"] for e in project["events"]]
    assert "payment_requested" in kinds
    (email,) = [m for m in outbox if m.kind == "customer.payment_request"]
    assert email.to == "grace@example.com" and "1,250.00 USD" in email.body

    # Bad requests are refused with a reason.
    for body in (
        {"title": "x", "amount": "0"},
        {"title": "x", "amount": "10", "kind": "recurring"},
        {"title": "x", "amount": "10", "provider": "nope"},
        {"title": " ", "amount": "10"},
    ):
        assert client.post(shop.payments, json=body, headers=shop.owner.headers).status_code == 400


def test_icelandic_kronur_are_asked_for_whole_and_sent_in_hundredths(client, shop, api):
    # Stripe charges no fractions of ISK: asking for one would only fail at checkout.
    resp = client.post(
        shop.payments,
        json={"title": "Deposit", "amount": "100.50", "currency": "ISK"},
        headers=shop.owner.headers,
    )
    assert resp.status_code == 400 and "no fractions" in resp.get_json()["message"]
    assert db_session.query(PaymentRequest).count() == 0

    made = _ask(client, shop, amount="100", currency="ISK")
    assert made["amount"] == 10000 and made["amount_text"] == "100.00 ISK"
    client.post(f"{shop.portal}/payments/{made['id']}/checkout")
    (call,) = [c for c in api.calls if c.path == "/v1/checkout/sessions"]
    # Stripe: "to charge 5 ISK, provide an amount value of 500".
    assert call.body["line_items[0][price_data][unit_amount]"] == "10000"
    assert call.body["line_items[0][price_data][currency]"] == "isk"


def test_stripe_one_time_payment_end_to_end(client, shop, api, outbox):
    made = _ask(client, shop)
    pay = f"{shop.portal}/payments/{made['id']}/checkout"

    url = client.post(pay).get_json()["url"]
    assert url.startswith("https://checkout.stripe.com/")
    (call,) = [c for c in api.calls if c.path == "/v1/checkout/sessions"]
    assert call.headers["Authorization"] == "Bearer sk_test_123"
    assert call.headers["Idempotency-Key"].startswith(f"ymer-checkout-{made['id']}")
    sent = call.body
    assert sent["mode"] == "payment" and sent["line_items[0][price_data][unit_amount]"] == "125000"
    assert sent["metadata[payment_request_id]"] == made["id"]
    assert sent["customer_email"] == "grace@example.com"
    # The private portal link never goes to the provider.
    assert shop.portal.rsplit("/", 1)[1] not in json.dumps(sent)
    assert sent["success_url"].startswith(f"{BASE}/portal/return?payment={made['id']}")

    # Opening it again soon reuses the same page: one customer, one checkout.
    assert client.post(pay).get_json()["url"] == url
    assert len([c for c in api.calls if c.path == "/v1/checkout/sessions"]) == 1

    session = {
        "id": "cs_test_0",
        "payment_status": "paid",
        "amount_total": 125000,
        "currency": "usd",
        "customer": "cus_1",
        "payment_intent": "pi_1",
        "metadata": {"payment_request_id": made["id"]},
    }
    resp = _stripe(client, "checkout.session.completed", session, "evt_paid")
    assert resp.status_code == 200 and resp.get_json()["outcome"] == "applied"
    # The same delivery again changes nothing.
    assert (
        _stripe(client, "checkout.session.completed", session, "evt_paid").get_json()["outcome"]
        == "duplicate"
    )

    row = db_session.get(PaymentRequest, made["id"])
    assert row.status == "paid" and row.paid_at and row.provider_customer_id == "cus_1"
    assert db_session.query(BillingPayment).count() == 1
    assert client.post(pay).status_code == 409  # settled
    project = client.get(shop.portal).get_json()["project"]
    assert project["payments"][0]["status"] == "paid"
    assert "payment_received" in [e["kind"] for e in project["events"]]
    assert {m.kind for m in outbox} >= {"customer.payment_received", "team.paid"}
    assert db_session.query(AuditEvent).filter_by(action="billing.paid").count() == 1

    # A full refund in Stripe's dashboard shows up in Ymer.
    refund = {"id": "ch_1", "payment_intent": "pi_1", "amount": 125000, "amount_refunded": 125000}
    assert _stripe(client, "charge.refunded", refund, "evt_refund").get_json()["outcome"] == (
        "applied"
    )
    assert db_session.get(PaymentRequest, made["id"]).status == "refunded"
    summary = client.get(f"{shop.base}/billing", headers=shop.owner.headers).get_json()
    (usd,) = summary["totals"]
    assert usd["received"] == 0 and usd["refunded"] == 125000


def test_stripe_webhooks_need_a_valid_signature(client, shop):
    made = _ask(client, shop)
    obj = {"id": "cs_x", "payment_status": "paid", "metadata": {"payment_request_id": made["id"]}}
    assert (
        _stripe(client, "checkout.session.completed", obj, "e1", secret="nope").status_code == 400
    )
    old = int(time.time()) - 3600
    assert _stripe(client, "checkout.session.completed", obj, "e2", at=old).status_code == 400
    assert db_session.get(PaymentRequest, made["id"]).status == "open"
    assert db_session.query(BillingEvent).count() == 0
    # Events for things Ymer did not create are acknowledged and ignored.
    other = {"id": "cs_other", "payment_status": "paid", "metadata": {}}
    resp = _stripe(client, "checkout.session.completed", other, "e3")
    assert resp.status_code == 200 and resp.get_json()["outcome"] == "ignored"
    assert client.post("/api/billing/webhooks/square", data=b"{}").status_code == 404


def test_stripe_subscription_lifecycle(client, shop, api, outbox):
    made = _ask(client, shop, title="Hosting", amount="49", kind="recurring", interval="month")
    assert made["amount_text"] == "49.00 USD a month"
    client.post(f"{shop.portal}/payments/{made['id']}/checkout")
    sent = [c for c in api.calls if c.path == "/v1/checkout/sessions"][0].body
    assert sent["mode"] == "subscription"
    assert sent["line_items[0][price_data][recurring][interval]"] == "month"
    assert sent["subscription_data[metadata][payment_request_id]"] == made["id"]

    meta = {"payment_request_id": made["id"]}
    # Stripe sends these in no fixed order: the subscription may come first.
    sub = {
        "id": "sub_1",
        "customer": "cus_1",
        "status": "active",
        "metadata": meta,
        "items": {"data": [{"current_period_end": 1_900_000_000}]},
    }
    _stripe(client, "customer.subscription.created", sub, "evt_sub")
    session = {
        "id": "cs_test_0",
        "mode": "subscription",
        "payment_status": "paid",
        "subscription": "sub_1",
        "customer": "cus_1",
        "invoice": "in_1",
        "amount_total": 4900,
        "currency": "usd",
        "metadata": meta,
    }
    _stripe(client, "checkout.session.completed", session, "evt_cs")
    first_invoice = {
        "id": "in_1",
        "customer": "cus_1",
        "amount_paid": 4900,
        "currency": "usd",
        "parent": {"subscription_details": {"subscription": "sub_1", "metadata": meta}},
    }
    _stripe(client, "invoice.paid", first_invoice, "evt_in1")
    row = db_session.get(PaymentRequest, made["id"])
    assert row.status == "active" and row.subscription_id == "sub_1"
    # The checkout and its invoice are one payment, counted once.
    assert db_session.query(BillingPayment).count() == 1
    assert len([m for m in outbox if m.kind == "customer.payment_received"]) == 1

    # A renewal (older API shape: invoice.subscription), then a failed one.
    renewal = {"id": "in_2", "subscription": "sub_1", "amount_paid": 4900, "currency": "usd"}
    _stripe(client, "invoice.paid", renewal, "evt_in2")
    assert db_session.query(BillingPayment).count() == 2
    failed = {"id": "in_3", "subscription": "sub_1", "currency": "usd"}
    _stripe(client, "invoice.payment_failed", failed, "evt_in3")
    assert db_session.get(PaymentRequest, made["id"]).status == "past_due"
    assert any(m.kind == "team.payment_failed" for m in outbox)

    # The customer manages their card in Stripe's portal.
    manage = client.post(f"{shop.portal}/payments/{made['id']}/manage").get_json()
    assert manage["url"] == "https://billing.stripe.com/p/session/test"
    portal_call = [c for c in api.calls if c.path == "/v1/billing_portal/sessions"][0]
    assert portal_call.body["customer"] == "cus_1"

    # The owner stops it at the end of the period; Stripe ends it later.
    resp = client.post(f"{shop.payments}/{made['id']}/cancel", headers=shop.owner.headers)
    assert resp.status_code == 200 and resp.get_json()["outcome"] == "ending"
    cancel = [c for c in api.calls if c.path == "/v1/subscriptions/sub_1"][0]
    assert cancel.body == {"cancel_at_period_end": "true"}
    assert db_session.get(PaymentRequest, made["id"]).cancel_at_period_end
    _stripe(client, "customer.subscription.deleted", {**sub, "status": "canceled"}, "evt_del")
    assert db_session.get(PaymentRequest, made["id"]).status == "canceled"
    assert any(m.kind == "team.subscription_ended" for m in outbox)
    summary = client.get(f"{shop.base}/billing", headers=shop.owner.headers).get_json()
    assert summary["totals"][0]["received"] == 9800 and summary["totals"][0]["monthly"] == 0


# --- Paddle ---------------------------------------------------------------------------------


def test_paddle_payments_end_to_end(client, shop, api, outbox):
    made = _ask(
        client,
        shop,
        title="Support",
        amount="20",
        kind="recurring",
        interval="year",
        currency="EUR",
        provider="paddle",
    )
    assert made["provider"] == "paddle" and made["currency"] == "eur"
    url = client.post(f"{shop.portal}/payments/{made['id']}/checkout").get_json()["url"]
    # Paddle's checkout runs on Ymer's own page, which loads Paddle.js.
    assert url.startswith(f"{BASE}/pay/paddle/{made['id']}?_ptxn=txn_test_")
    (call,) = [c for c in api.calls if c.path == "/transactions"]
    assert call.headers["Authorization"] == f"Bearer {PADDLE_KEY}"
    item = call.body["items"][0]["price"]
    assert item["unit_price"] == {"amount": "2000", "currency_code": "EUR"}
    assert item["billing_cycle"] == {"interval": "year", "frequency": 1}
    assert item["product"]["tax_category"] == "standard"
    assert call.body["custom_data"]["payment_request_id"] == made["id"]
    txn_id = url.split("_ptxn=")[1]

    page = client.get(f"/api/billing/paddle/{made['id']}").get_json()
    assert page == {"client_token": "test_client_token", "environment": "sandbox"}

    completed = {
        "id": txn_id,
        "status": "completed",
        "customer_id": "ctm_1",
        "subscription_id": "sub_p1",
        "currency_code": "EUR",
        "origin": "web",
        "custom_data": {"payment_request_id": made["id"]},
        "details": {"totals": {"grand_total": "2500"}},  # tax added on top by Paddle
        "billing_period": {"ends_at": "2027-12-11T10:00:00Z"},
    }
    assert _paddle(client, "transaction.completed", completed, "evt_p1").status_code == 200
    created = {
        "id": "sub_p1",
        "status": "active",
        "customer_id": "ctm_1",
        "transaction_id": txn_id,
        "current_billing_period": {"ends_at": "2027-12-11T10:00:00Z"},
    }
    _paddle(client, "subscription.created", created, "evt_p2")
    row = db_session.get(PaymentRequest, made["id"])
    assert row.status == "active" and row.provider_customer_id == "ctm_1"
    assert row.current_period_end.year == 2027
    (payment,) = db_session.query(BillingPayment).all()
    assert payment.amount == 2500 and payment.currency == "eur"

    # A renewal carries no custom data: it is found by its subscription.
    renewal = {
        **completed,
        "id": "txn_renew",
        "origin": "subscription_recurring",
        "custom_data": None,
    }
    _paddle(client, "transaction.completed", renewal, "evt_p3")
    assert db_session.query(BillingPayment).count() == 2
    # A refund approved in Paddle.
    adjustment = {
        "action": "refund",
        "status": "approved",
        "transaction_id": "txn_renew",
        "totals": {"total": "2500"},
        "currency_code": "EUR",
    }
    _paddle(client, "adjustment.updated", adjustment, "evt_p4")
    refunded = db_session.query(BillingPayment).filter_by(provider_payment_id="txn_renew").one()
    assert refunded.status == "refunded"

    manage = client.post(f"{shop.portal}/payments/{made['id']}/manage").get_json()
    assert manage["url"].startswith("https://customer-portal.paddle.com/")
    assert [c for c in api.calls if c.path == "/customers/ctm_1/portal-sessions"][0].body == {
        "subscription_ids": ["sub_p1"]
    }
    resp = client.post(f"{shop.payments}/{made['id']}/cancel", headers=shop.owner.headers)
    assert resp.get_json()["outcome"] == "ending"
    assert [c for c in api.calls if c.path == "/subscriptions/sub_p1/cancel"][0].body == {
        "effective_from": "next_billing_period"
    }
    _paddle(client, "subscription.canceled", {**created, "status": "canceled"}, "evt_p5")
    assert db_session.get(PaymentRequest, made["id"]).status == "canceled"

    bad = paddle_mod.event_body("transaction.completed", completed, "evt_bad")
    resp = client.post(
        "/api/billing/webhooks/paddle", data=bad, headers={"Paddle-Signature": "ts=1;h1=00"}
    )
    assert resp.status_code == 400


# --- gates and the fake provider -----------------------------------------------------------------


def _brief_ready(client, shop):
    h = shop.editor.headers
    client.patch(f"{shop.factory}/customer", json={"require_signoff": False}, headers=h)
    data = client.post(f"{shop.factory}/brief", headers=h).get_json()["factory"]
    for q in data["questions"]:
        client.patch(f"{shop.factory}/questions/{q['id']}", json={"status": "dismissed"}, headers=h)


def test_a_deposit_holds_approval_back_until_paid(app, client, shop):
    set_settings(app, billing_provider="fake")
    _brief_ready(client, shop)
    made = _ask(client, shop, gate="approve")
    assert made["provider"] == "fake"
    resp = client.post(f"{shop.factory}/approve", headers=shop.editor.headers)
    assert resp.status_code == 409 and "Deposit" in resp.get_json()["message"]

    # The customer pays on the fake checkout page; it goes through apply_event like a
    # real webhook.
    url = client.post(f"{shop.portal}/payments/{made['id']}/checkout").get_json()["url"]
    assert url.startswith(f"{BASE}/api/billing/fake/checkout/fake_cs_")
    path = url[len(BASE) :]
    page = client.get(path)
    assert page.status_code == 200 and b"1,250.00 USD" in page.data
    declined = client.post(f"{path}/decline")
    assert declined.status_code == 302 and "result=canceled" in declined.headers["Location"]
    project = client.get(shop.portal).get_json()["project"]
    assert project["payments"][0]["failed"] and project["payments"][0]["status"] == "open"
    paid = client.post(f"{path}/pay")
    assert paid.headers["Location"] == f"{BASE}/portal/return?payment={made['id']}&result=paid"

    assert client.post(f"{shop.factory}/approve", headers=shop.editor.headers).status_code == 200


def test_delivery_waits_for_payment(app, client, shop):
    set_settings(app, billing_provider="fake")
    _brief_ready(client, shop)
    h = shop.editor.headers
    assert client.post(f"{shop.factory}/approve", headers=h).status_code == 200
    client.post(f"{shop.factory}/architecture", json={"stack": "static-web"}, headers=h)
    client.post(f"{shop.factory}/approve-plan", headers=h)
    client.post(f"{shop.factory}/runs", headers=h)
    work_once(app)
    assert client.post(f"{shop.factory}/releases", json={}, headers=h).status_code == 201

    made = _ask(client, shop, title="Final invoice", amount="3000", gate="delivery")
    project = client.get(shop.portal).get_json()["project"]
    assert project["delivery_waits_for_payment"]
    resp = client.get(f"{shop.portal}/releases/1/download")
    assert resp.status_code == 409 and "payment" in resp.get_json()["message"]

    # Withdrawing the request lifts the gate; so does paying it.
    client.post(f"{shop.payments}/{made['id']}/cancel", headers=shop.owner.headers)
    zipped = client.get(f"{shop.portal}/releases/1/download")
    assert zipped.status_code == 200
    assert zipfile.ZipFile(io.BytesIO(zipped.data)).namelist()
    project = client.get(shop.portal).get_json()["project"]
    assert project["payments"] == []  # withdrawn before payment: not the customer's concern


def test_workspace_settings_choose_among_configured_providers(client, shop):
    url = f"{shop.base}/billing"
    data = client.get(url, headers=shop.owner.headers).get_json()
    assert data["provider"] == "stripe" and data["currency"] == "usd"
    assert data["webhooks"]["paddle"] == f"{BASE}/api/billing/webhooks/paddle"
    resp = client.put(
        url, json={"provider": "paddle", "currency": "SEK"}, headers=shop.owner.headers
    )
    assert resp.status_code == 200 and resp.get_json()["provider"] == "paddle"
    assert resp.get_json()["currency"] == "sek"
    made = _ask(client, shop)
    assert made["provider"] == "paddle" and made["currency"] == "sek"
    assert client.put(url, json={"provider": "fake"}, headers=shop.owner.headers).status_code == 400
    assert client.put(url, json={"provider": "x"}, headers=shop.editor.headers).status_code == 403
    assert (
        client.put(url, json={"currency": "dollars"}, headers=shop.owner.headers).status_code == 422
    )


def test_payments_off_without_keys(app, client, shop):
    set_settings(app, stripe_secret_key=None, paddle_api_key=None)
    resp = client.post(
        shop.payments, json={"title": "Deposit", "amount": "10"}, headers=shop.owner.headers
    )
    assert resp.status_code == 503
    assert client.post("/api/billing/webhooks/stripe", data=b"{}").status_code == 404


def _second_customer(client, shop):
    form = client.get(f"{shop.base}/intake-portal", headers=shop.owner.headers).get_json()
    path = client.post(
        "/api" + form["portal"]["path"], json={**IDEA, "email": "other@example.com"}
    ).get_json()["path"]
    row = db_session.query(CustomerProject).filter_by(email="other@example.com").one()
    factory = f"{shop.base}/factories/{row.factory_id}"
    return SimpleNamespace(portal="/api" + path, factory=factory)


def test_customers_only_reach_their_own_payments(client, shop):
    made = _ask(client, shop)
    other = _second_customer(client, shop)
    # Not taken on yet: no payment can be asked of them.
    resp = client.post(
        f"{other.factory}/customer/payments",
        json={"title": "Deposit", "amount": "10"},
        headers=shop.owner.headers,
    )
    assert resp.status_code == 409
    client.post(f"{other.factory}/customer/accept", headers=shop.editor.headers)
    theirs = client.post(
        f"{other.factory}/customer/payments",
        json={"title": "Deposit", "amount": "10"},
        headers=shop.owner.headers,
    ).get_json()["payments"][0]
    assert client.post(f"{other.portal}/payments/{theirs['id']}/checkout").status_code == 200
    # The first customer's payment is not theirs to open.
    resp = client.post(f"{other.portal}/payments/{made['id']}/checkout")
    assert resp.status_code == 404
    assert client.post(f"{other.portal}/payments/{made['id']}/manage").status_code == 404
    assert db_session.query(CustomerEvent).filter_by(kind="payment_received").count() == 0


# --- review follow-ups: closing checkouts, order of events, refunds, deletes ----------------------


def test_withdrawing_closes_the_payment_page_at_the_provider(client, shop, api):
    made = _ask(client, shop, provider="paddle")
    client.post(f"{shop.portal}/payments/{made['id']}/checkout")
    txn = db_session.get(PaymentRequest, made["id"]).checkout_id

    # Paddle cannot cancel it (it was paid a moment ago): nothing is withdrawn.
    api.refuse_close = "completed"
    resp = client.post(f"{shop.payments}/{made['id']}/cancel", headers=shop.owner.headers)
    assert resp.status_code == 409 and "just paid" in resp.get_json()["message"]
    db_session.expire_all()
    assert db_session.get(PaymentRequest, made["id"]).status == "open"

    api.refuse_close = None
    resp = client.post(f"{shop.payments}/{made['id']}/cancel", headers=shop.owner.headers)
    assert resp.get_json()["outcome"] == "withdrawn"
    patch = [c for c in api.calls if c.method == "PATCH"][-1]
    assert patch.path == f"/transactions/{txn}" and patch.body == {"status": "canceled"}

    # A Stripe session that already expired by itself is fine to replace.
    made = _ask(client, shop, title="Second")
    client.post(f"{shop.portal}/payments/{made['id']}/checkout")
    row = db_session.get(PaymentRequest, made["id"])
    row.checkout_created_at = row.checkout_created_at.replace(year=2020)
    db_session.commit()
    api.refuse_close = "expired"
    url = client.post(f"{shop.portal}/payments/{made['id']}/checkout").get_json()["url"]
    assert url.startswith("https://checkout.stripe.com/")
    assert len([c for c in api.calls if c.path == "/v1/checkout/sessions"]) == 2
    # One still open that Stripe would not expire: no second page is opened.
    row = db_session.get(PaymentRequest, made["id"])
    row.checkout_created_at = row.checkout_created_at.replace(year=2020)
    db_session.commit()
    api.refuse_close = "open"
    assert client.post(f"{shop.portal}/payments/{made['id']}/checkout").status_code == 409
    assert len([c for c in api.calls if c.path == "/v1/checkout/sessions"]) == 2


def _stripe_subscription(client, shop):
    made = _ask(client, shop, title="Hosting", amount="49", kind="recurring", interval="month")
    meta = {"payment_request_id": made["id"]}
    sub = {"id": "sub_9", "customer": "cus_9", "status": "active", "metadata": meta}
    invoice = {
        "id": "in_9",
        "customer": "cus_9",
        "amount_paid": 4900,
        "currency": "usd",
        "parent": {"subscription_details": {"subscription": "sub_9", "metadata": meta}},
    }
    return made, sub, invoice


def test_a_subscription_counts_as_paid_only_once_money_came_in(client, shop):
    made, sub, invoice = _stripe_subscription(client, shop)
    row = db_session.get(PaymentRequest, made["id"])
    row.gate = "delivery"
    db_session.commit()
    _stripe(client, "customer.subscription.created", sub, "evt_a")
    db_session.expire_all()
    row = db_session.get(PaymentRequest, made["id"])
    assert row.status == "open" and row.subscription_id == "sub_9"
    assert client.get(shop.portal).get_json()["project"]["delivery_waits_for_payment"]

    # A failed attempt of an invoice that was then paid does not undo the payment.
    _stripe(client, "invoice.paid", invoice, "evt_b")
    _stripe(client, "invoice.payment_failed", invoice, "evt_c")
    db_session.expire_all()
    row = db_session.get(PaymentRequest, made["id"])
    assert row.status == "active" and row.last_error is None
    assert not client.get(shop.portal).get_json()["project"]["delivery_waits_for_payment"]


def test_a_subscription_the_provider_ended_stays_ended(client, shop, outbox):
    made, sub, invoice = _stripe_subscription(client, shop)
    _stripe(client, "customer.subscription.deleted", {**sub, "status": "canceled"}, "evt_a")
    _stripe(client, "invoice.paid", invoice, "evt_b")  # its first payment, late
    _stripe(client, "customer.subscription.updated", sub, "evt_c")  # an old update, late
    db_session.expire_all()
    row = db_session.get(PaymentRequest, made["id"])
    assert row.status == "canceled" and row.ended_by == "provider"
    assert db_session.query(BillingPayment).count() == 1  # the money still counts


def test_refunds_wait_for_their_payment_and_never_shrink(client, shop):
    made = _ask(client, shop)
    meta = {"payment_request_id": made["id"]}
    charge = {"id": "ch_1", "payment_intent": "pi_1", "amount_refunded": 125000, "metadata": meta}
    # The refund comes first: it is not kept, and the provider sends it again later.
    assert _stripe(client, "charge.refunded", charge, "evt_r1").status_code == 503
    assert db_session.query(BillingEvent).count() == 0
    session = {
        "id": "cs_1",
        "mode": "payment",
        "payment_status": "paid",
        "payment_intent": "pi_1",
        "customer": "cus_1",
        "amount_total": 125000,
        "currency": "usd",
        "metadata": meta,
    }
    _stripe(client, "checkout.session.completed", session, "evt_pay")
    assert _stripe(client, "charge.refunded", charge, "evt_r1").status_code == 200
    # An older event with a smaller total arrives last: the full refund stands.
    _stripe(client, "charge.refunded", {**charge, "amount_refunded": 20000}, "evt_r0")
    db_session.expire_all()
    (payment,) = db_session.query(BillingPayment).all()
    assert payment.refunded_amount == 125000 and payment.status == "refunded"
    assert db_session.get(PaymentRequest, made["id"]).status == "refunded"


def test_an_early_paddle_refund_waits_for_its_transaction(client, shop):
    made = _ask(client, shop, provider="paddle")
    url = client.post(f"{shop.portal}/payments/{made['id']}/checkout").get_json()["url"]
    txn_id = url.split("_ptxn=")[1]
    adjustment = {
        "action": "refund",
        "status": "approved",
        "transaction_id": txn_id,
        "totals": {"total": "125000"},
        "currency_code": "USD",
    }
    # The refund names only the transaction, which Ymer knows as the open checkout.
    assert _paddle(client, "adjustment.created", adjustment, "evt_a1").status_code == 503
    assert db_session.query(BillingEvent).count() == 0
    # A refund for a transaction Ymer never opened is acknowledged and ignored.
    other = {**adjustment, "transaction_id": "txn_elsewhere"}
    assert _paddle(client, "adjustment.created", other, "evt_a2").status_code == 200
    completed = {
        "id": txn_id,
        "status": "completed",
        "customer_id": "ctm_1",
        "currency_code": "USD",
        "origin": "web",
        "custom_data": {"payment_request_id": made["id"]},
        "details": {"totals": {"grand_total": "125000"}},
    }
    assert _paddle(client, "transaction.completed", completed, "evt_a3").status_code == 200
    assert _paddle(client, "adjustment.created", adjustment, "evt_a1").status_code == 200
    db_session.expire_all()
    (payment,) = db_session.query(BillingPayment).all()
    assert payment.status == "refunded"
    assert db_session.get(PaymentRequest, made["id"]).status == "refunded"


def test_a_running_subscription_keeps_its_factory_from_being_deleted(client, shop):
    made, sub, invoice = _stripe_subscription(client, shop)
    page = shop.factory.replace("/factories/", "/pages/")
    # A subscription checkout is open: paying it could start a subscription any moment.
    client.post(f"{shop.portal}/payments/{made['id']}/checkout")
    statements = []
    engine = db_session.get_bind().engine

    def seen(conn, cursor, statement, *args):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", seen)
    try:
        assert client.delete(page, headers=shop.owner.headers).status_code == 409
        assert client.delete(shop.base, headers=shop.owner.headers).status_code == 409
    finally:
        event.remove(engine, "before_cursor_execute", seen)
    # Both checks lock the requests first, so a checkout being opened is waited for.
    locks = [s for s in statements if "payment_requests" in s and "FOR UPDATE" in s]
    assert len(locks) >= 2
    _stripe(client, "invoice.paid", invoice, "evt_b")
    resp = client.delete(page, headers=shop.owner.headers)
    assert resp.status_code == 409 and "subscription" in resp.get_json()["message"]
    resp = client.delete(shop.base, headers=shop.owner.headers)
    assert resp.status_code == 409 and "subscription" in resp.get_json()["message"]
    # Once it is told to stop, it ends by itself, and the page can go.
    client.post(f"{shop.payments}/{made['id']}/cancel", headers=shop.owner.headers)
    assert client.delete(page, headers=shop.owner.headers).status_code == 204


def test_payments_off_still_serves_payments_asked_for_earlier(app, client, shop):
    made, sub, invoice = _stripe_subscription(client, shop)
    set_settings(app, billing_provider="off")
    resp = client.post(
        shop.payments, json={"title": "More", "amount": "10"}, headers=shop.owner.headers
    )
    assert resp.status_code == 503
    assert _stripe(client, "invoice.paid", invoice, "evt_b").status_code == 200
    assert db_session.get(PaymentRequest, made["id"]).status == "active"


def test_the_notice_says_what_was_collected_and_currency_defaults_are_checked(client, shop, outbox):
    made = _ask(client, shop, amount="20", currency="EUR", provider="paddle")
    completed = {
        "id": "txn_9",
        "status": "completed",
        "customer_id": "ctm_9",
        "currency_code": "EUR",
        "origin": "web",
        "custom_data": {"payment_request_id": made["id"]},
        "details": {"totals": {"grand_total": "2500"}},
    }
    _paddle(client, "transaction.completed", completed, "evt_9")
    (email,) = [m for m in outbox if m.kind == "customer.payment_received"]
    assert "25.00 EUR" in email.body
    resp = client.put(f"{shop.base}/billing", json={"currency": "KWD"}, headers=shop.owner.headers)
    assert resp.status_code == 422


def test_a_fake_checkout_is_paid_once(app, client, shop):
    set_settings(app, billing_provider="fake")
    made = _ask(client, shop)
    url = client.post(f"{shop.portal}/payments/{made['id']}/checkout").get_json()["url"]
    path = url[len(BASE) :]
    assert client.post(f"{path}/pay").status_code == 302
    assert client.post(f"{path}/pay").status_code == 409
    assert db_session.query(BillingPayment).count() == 1


def test_a_release_accepted_before_payment_deploys_once_paid(app, client, shop):
    set_settings(app, billing_provider="fake", factory_deploy_url="http://*.app.test")
    _brief_ready(client, shop)
    h = shop.editor.headers
    client.post(f"{shop.factory}/approve", headers=h)
    client.post(f"{shop.factory}/architecture", json={"stack": "static-web"}, headers=h)
    client.post(f"{shop.factory}/approve-plan", headers=h)
    client.post(f"{shop.factory}/runs", headers=h)
    work_once(app)
    client.post(f"{shop.factory}/releases", json={}, headers=h)
    target = {"kind": "hosted", "name": "harbour", "auto_on_accept": True}
    assert client.put(f"{shop.factory}/deploy/target", json=target, headers=h).status_code == 200
    made = _ask(client, shop, title="Final invoice", amount="3000", gate="delivery")

    # Accepted while the final invoice is open: nothing deploys yet.
    client.post(f"{shop.portal}/releases/1/accept", json={})
    assert db_session.query(FactoryDeployment).count() == 0
    url = client.post(f"{shop.portal}/payments/{made['id']}/checkout").get_json()["url"]
    client.post(f"{url[len(BASE) :]}/pay")
    (row,) = db_session.query(FactoryDeployment).all()
    assert row.status == "queued" and row.customer_id is not None

    # Refunded before the worker gets to it: the deploy stops before going live.
    payment = db_session.query(BillingPayment).one()
    payment.status = "refunded"
    payment.refunded_amount = payment.amount
    db_session.get(PaymentRequest, made["id"]).status = "refunded"
    db_session.commit()
    work_deploys_once(app)
    db_session.expire_all()
    row = db_session.query(FactoryDeployment).one()
    assert row.status == "failed" and "Final invoice" in (row.error or "")


def test_a_refund_during_a_hosted_deploy_stops_it_going_live(app, client, shop, monkeypatch):
    from ymer.factory import deploy as deploy_mod

    set_settings(app, billing_provider="fake", factory_deploy_url="http://*.app.test")
    _brief_ready(client, shop)
    h = shop.editor.headers
    client.post(f"{shop.factory}/approve", headers=h)
    client.post(f"{shop.factory}/architecture", json={"stack": "static-web"}, headers=h)
    client.post(f"{shop.factory}/approve-plan", headers=h)
    client.post(f"{shop.factory}/runs", headers=h)
    work_once(app)
    client.post(f"{shop.factory}/releases", json={}, headers=h)
    target = {"kind": "hosted", "name": "harbour"}
    client.put(f"{shop.factory}/deploy/target", json=target, headers=h)
    assert client.post(f"{shop.factory}/releases/1/deploy", headers=h).status_code in (
        200,
        201,
        202,
    )
    # Paid when the worker starts; refunded by the time the app would go live.
    answers = iter([None, "Delivery waits for the customer to pay “Final invoice”."])
    monkeypatch.setattr(deploy_mod, "_payment_problem", lambda *_: next(answers))
    work_deploys_once(app)
    db_session.expire_all()
    row = db_session.query(FactoryDeployment).one()
    assert row.status == "failed" and row.live_at is None and "Final invoice" in row.error


# --- a payment that can no longer be paid: the team stops waiting for it --------------------------


def _pay_once(client, made, n):
    """The customer pays a one-time Stripe request; answers the metadata its charge carries."""
    meta = {"payment_request_id": made["id"]}
    session = {
        "id": f"cs_{n}",
        "mode": "payment",
        "payment_status": "paid",
        "payment_intent": f"pi_{n}",
        "customer": "cus_1",
        "amount_total": made["amount"],
        "currency": "usd",
        "metadata": meta,
    }
    assert _stripe(client, "checkout.session.completed", session, f"evt_pay{n}").status_code == 200
    return meta


def _refund_once(client, made, n, meta):
    charge = {
        "id": f"ch_{n}",
        "payment_intent": f"pi_{n}",
        "amount_refunded": made["amount"],
        "metadata": meta,
    }
    assert _stripe(client, "charge.refunded", charge, f"evt_refund{n}").status_code == 200


def test_the_team_stops_waiting_for_a_refunded_payment(client, shop):
    first = _ask(client, shop, gate="delivery")
    _refund_once(client, first, 1, _pay_once(client, first, 1))
    # The team asks again (the right amount, say) and the customer pays that.
    second = _ask(client, shop, title="Deposit again", gate="delivery")
    _pay_once(client, second, 2)
    db_session.expire_all()
    customer_id = db_session.query(CustomerProject).one().id

    # The refund holds delivery back, as the docs say, and the reason says what happened.
    problem = service.gate_problem(db_session, customer_id, "delivery")
    assert problem and "“Deposit” (refunded)" in problem and "Deposit again" not in problem
    assert "An owner" in problem
    assert client.get(shop.portal).get_json()["project"]["delivery_waits_for_payment"]
    listed = client.get(shop.payments, headers=shop.owner.headers).get_json()["payments"]
    by_id = {p["id"]: p for p in listed}
    assert by_id[first["id"]]["can_waive"] and not by_id[first["id"]]["can_cancel"]
    assert not by_id[second["id"]]["can_waive"]

    # Only an owner lets it go; a paid request has nothing to let go of.
    waive = f"{shop.payments}/{first['id']}/waive"
    assert client.post(waive, headers=shop.editor.headers).status_code == 409
    resp = client.post(f"{shop.payments}/{second['id']}/waive", headers=shop.owner.headers)
    assert resp.status_code == 409
    db_session.expire_all()
    assert service.gate_problem(db_session, customer_id, "delivery")

    resp = client.post(waive, headers=shop.owner.headers)
    assert resp.status_code == 200 and resp.get_json()["outcome"] == "waived"
    after = {p["id"]: p for p in resp.get_json()["payments"]}[first["id"]]
    # It stays refunded in the books; it only holds nothing back any more.
    assert after["status"] == "refunded" and after["gate"] == "none" and not after["can_waive"]
    db_session.expire_all()
    assert service.gate_problem(db_session, customer_id, "delivery") is None
    assert not client.get(shop.portal).get_json()["project"]["delivery_waits_for_payment"]
    (audited,) = db_session.query(AuditEvent).filter_by(action="billing.waive").all()
    assert audited.details == {"request": first["id"], "gate": "delivery"}
    # Nothing is left to let go of.
    assert client.post(waive, headers=shop.owner.headers).status_code == 409
    assert db_session.query(AuditEvent).filter_by(action="billing.waive").count() == 1


def test_the_team_stops_waiting_for_a_subscription_that_ended(client, shop):
    made, sub, invoice = _stripe_subscription(client, shop)
    row = db_session.get(PaymentRequest, made["id"])
    row.gate = "approve"
    db_session.commit()
    waive = f"{shop.payments}/{made['id']}/waive"
    customer_id = row.customer_id

    # Open, then running: the customer can still pay, so there is nothing to waive.
    assert client.post(waive, headers=shop.owner.headers).status_code == 409
    problem = service.gate_problem(db_session, customer_id, "approve")
    assert (
        problem == "The customer has not paid “Hosting” yet, which approving the brief waits for."
    )
    _stripe(client, "invoice.paid", invoice, "evt_a")
    db_session.expire_all()
    assert service.gate_problem(db_session, customer_id, "approve") is None
    assert client.post(waive, headers=shop.owner.headers).status_code == 409

    # It ran and then ended: it holds the brief back again, and now the team can let go.
    _stripe(client, "customer.subscription.deleted", {**sub, "status": "canceled"}, "evt_b")
    db_session.expire_all()
    for step in ("approve", "delivery"):
        problem = service.gate_problem(db_session, customer_id, step)
        assert problem and "“Hosting” (ended)" in problem
    assert client.post(waive, headers=shop.owner.headers).status_code == 200
    db_session.expire_all()
    assert service.gate_problem(db_session, customer_id, "approve") is None
    assert service.gate_problem(db_session, customer_id, "delivery") is None
    assert db_session.get(PaymentRequest, made["id"]).status == "canceled"


def _built_to_deploy_on_acceptance(app, client, shop):
    """One release, on a target that deploys when the customer accepts."""
    set_settings(app, billing_provider="fake", factory_deploy_url="http://*.app.test")
    _brief_ready(client, shop)
    h = shop.editor.headers
    client.post(f"{shop.factory}/approve", headers=h)
    client.post(f"{shop.factory}/architecture", json={"stack": "static-web"}, headers=h)
    client.post(f"{shop.factory}/approve-plan", headers=h)
    client.post(f"{shop.factory}/runs", headers=h)
    work_once(app)
    client.post(f"{shop.factory}/releases", json={}, headers=h)
    target = {"kind": "hosted", "name": "harbour", "auto_on_accept": True}
    assert client.put(f"{shop.factory}/deploy/target", json=target, headers=h).status_code == 200


def _pay_the_stand_in(client, shop, made):
    url = client.post(f"{shop.portal}/payments/{made['id']}/checkout").get_json()["url"]
    assert client.post(f"{url[len(BASE) :]}/pay").status_code == 302


def _refunded_in_full(made):
    payment = db_session.query(BillingPayment).filter_by(request_id=made["id"]).one()
    payment.status = "refunded"
    payment.refunded_amount = payment.amount
    db_session.get(PaymentRequest, made["id"]).status = "refunded"
    db_session.commit()


def _accepted_after_a_refund(app, client, shop):
    """A customer whose deposit (held for delivery) was paid and refunded, and who then
    accepted a release on a target that deploys on acceptance. Answers the deposit."""
    _built_to_deploy_on_acceptance(app, client, shop)
    made = _ask(client, shop, gate="delivery")
    _pay_the_stand_in(client, shop, made)
    _refunded_in_full(made)
    # Accepted while the refunded deposit holds delivery back: nothing deploys.
    assert client.post(f"{shop.portal}/releases/1/accept", json={}).status_code == 200
    assert db_session.query(FactoryDeployment).count() == 0
    return made


def test_letting_a_payment_go_deploys_the_release_the_customer_accepted(app, client, shop):
    made = _accepted_after_a_refund(app, client, shop)
    waive = f"{shop.payments}/{made['id']}/waive"
    # Refused (not an owner): nothing is let go, so nothing deploys.
    assert client.post(waive, headers=shop.editor.headers).status_code == 409
    assert db_session.query(FactoryDeployment).count() == 0

    # Nothing else holds delivery back, so the accepted release deploys, as it would
    # have on a payment that cleared the way.
    resp = client.post(waive, headers=shop.owner.headers)
    assert resp.status_code == 200 and resp.get_json()["outcome"] == "waived"
    db_session.expire_all()
    (row,) = db_session.query(FactoryDeployment).all()
    assert row.status == "queued" and row.customer_id is not None
    (audited,) = db_session.query(AuditEvent).filter_by(action="factory.deploy").all()
    assert audited.details["release"] == 1 and audited.details["by"] == "payment let go"
    # The worker finds nothing in its way.
    work_deploys_once(app)
    db_session.expire_all()
    assert db_session.query(FactoryDeployment).one().status == "live"


def test_letting_a_payment_go_deploys_nothing_while_another_holds_delivery(app, client, shop):
    made = _accepted_after_a_refund(app, client, shop)
    final = _ask(client, shop, title="Final invoice", amount="3000", gate="delivery")
    resp = client.post(f"{shop.payments}/{made['id']}/waive", headers=shop.owner.headers)
    assert resp.status_code == 200
    assert db_session.query(FactoryDeployment).count() == 0
    # The payment that clears the way deploys it, once.
    url = client.post(f"{shop.portal}/payments/{final['id']}/checkout").get_json()["url"]
    client.post(f"{url[len(BASE) :]}/pay")
    db_session.expire_all()
    (row,) = db_session.query(FactoryDeployment).all()
    assert row.status == "queued"
    (audited,) = db_session.query(AuditEvent).filter_by(action="factory.deploy").all()
    assert audited.details["by"] == "payment"


def test_letting_a_payment_go_leaves_down_an_app_the_team_took_down(app, client, shop):
    # Paid and accepted: the release went live, so the acceptance was acted on.
    _built_to_deploy_on_acceptance(app, client, shop)
    made = _ask(client, shop, gate="delivery")
    _pay_the_stand_in(client, shop, made)
    assert client.post(f"{shop.portal}/releases/1/accept", json={}).status_code == 200
    work_deploys_once(app)
    db_session.expire_all()
    assert db_session.query(FactoryDeployment).one().status == "live"
    # The team takes the app down, and the payment is refunded later.
    assert client.delete(f"{shop.factory}/deploy", headers=shop.editor.headers).status_code == 200
    _refunded_in_full(made)

    # Clearing up the payment does not publish the app again: taking it down was the
    # team's choice, and the acceptance asks for nothing more.
    resp = client.post(f"{shop.payments}/{made['id']}/waive", headers=shop.owner.headers)
    assert resp.status_code == 200 and resp.get_json()["outcome"] == "waived"
    db_session.expire_all()
    assert [d.status for d in db_session.query(FactoryDeployment)] == ["stopped"]
    assert db_session.query(AuditEvent).filter_by(action="factory.deploy").count() == 1
    assert db_session.get(PaymentRequest, made["id"]).gate == "none"
    # The team can still deploy it by hand.
    deploy = f"{shop.factory}/releases/1/deploy"
    assert client.post(deploy, headers=shop.editor.headers).status_code == 202


def test_letting_a_payment_go_leaves_stopped_a_deploy_the_team_stopped_while_it_waited(
    app, client, shop
):
    # Paid and accepted: the deploy is queued. The team stops it before it starts, so
    # the release was never live.
    _built_to_deploy_on_acceptance(app, client, shop)
    made = _ask(client, shop, gate="delivery")
    _pay_the_stand_in(client, shop, made)
    assert client.post(f"{shop.portal}/releases/1/accept", json={}).status_code == 200
    assert client.delete(f"{shop.factory}/deploy", headers=shop.editor.headers).status_code == 200
    db_session.expire_all()
    row = db_session.query(FactoryDeployment).one()
    assert row.status == "stopped" and row.live_at is None
    _refunded_in_full(made)

    # Stopping it was the team's choice as much as taking a live app down is.
    statements = []
    engine = db_session.get_bind().engine

    def seen(conn, cursor, statement, *args):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", seen)
    try:
        resp = client.post(f"{shop.payments}/{made['id']}/waive", headers=shop.owner.headers)
    finally:
        event.remove(engine, "before_cursor_execute", seen)
    assert resp.status_code == 200 and resp.get_json()["outcome"] == "waived"
    db_session.expire_all()
    assert [d.status for d in db_session.query(FactoryDeployment)] == ["stopped"]
    # The deployments are looked at with the factory's target locked, as taking the app
    # down locks it, so a stop at the same moment is not missed.
    locks = [
        i for i, s in enumerate(statements) if "factory_deploy_targets" in s and "FOR UPDATE" in s
    ]
    reads = [i for i, s in enumerate(statements) if "FROM factory_deployments" in s]
    assert locks and reads and locks[0] < reads[0]
    assert db_session.query(AuditEvent).filter_by(action="factory.deploy").count() == 1
    assert work_deploys_once(app) is False  # nothing is queued
    # The team can still deploy it by hand.
    deploy = f"{shop.factory}/releases/1/deploy"
    assert client.post(deploy, headers=shop.editor.headers).status_code == 202


# How the deploy of the accepted release stood when the payment was let go, as (status,
# it was live, why it ended), and whether letting the payment go deploys the release again.
DEPLOYS_WHEN_LET_GO = [
    # On its way: the worker goes on with it, there is nothing more to start.
    ("queued", False, None, False),
    ("deploying", False, None, False),
    ("live", True, None, False),
    # It was live and the team put another release in its place.
    ("replaced", True, "replaced", False),
    # Taken down, or stopped while it waited, by the team.
    ("stopped", True, "stopped", False),
    ("stopped", False, "stopped", False),
    ("stopped", False, deploy_mod.ABANDONED, False),
    # An unfinished move to the new release that the team cleared away, or gave up
    # together with its server.
    ("failed", False, deploy_mod.RECONCILED, False),
    ("failed", False, deploy_mod.ABANDONED, False),
    # Never live and nobody stopped it: tried again.
    ("failed", False, "failed", True),
    ("failed", False, "worker lost", True),
]


@pytest.mark.parametrize(("status", "was_live", "reason", "again"), DEPLOYS_WHEN_LET_GO)
def test_letting_a_payment_go_deploys_only_what_nobody_decided_about(
    app, client, shop, status, was_live, reason, again
):
    _built_to_deploy_on_acceptance(app, client, shop)
    made = _ask(client, shop, gate="delivery")
    _pay_the_stand_in(client, shop, made)
    assert client.post(f"{shop.portal}/releases/1/accept", json={}).status_code == 200
    row = db_session.query(FactoryDeployment).one()
    moment = deploy_mod.now()
    row.status, row.stop_reason = status, reason
    row.live_at = moment if was_live else None
    row.stopped_at = moment if reason else None
    _refunded_in_full(made)

    resp = client.post(f"{shop.payments}/{made['id']}/waive", headers=shop.owner.headers)
    assert resp.status_code == 200 and resp.get_json()["outcome"] == "waived"
    db_session.expire_all()
    statuses = sorted(d.status for d in db_session.query(FactoryDeployment))
    assert statuses == sorted([status, "queued"] if again else [status])
    by = [e.details["by"] for e in db_session.query(AuditEvent).filter_by(action="factory.deploy")]
    assert sorted(by) == (
        ["customer acceptance", "payment let go"] if again else ["customer acceptance"]
    )


def _another_release(app, client, shop):
    """The next release of the shop's app: one file changed, checked again, released."""
    h = shop.editor.headers
    row = (
        db_session.query(FactoryFile)
        .filter_by(factory_id=shop.customer.factory_id)
        .order_by(FactoryFile.path)
        .first()
    )
    row.content += "\n<!-- changed -->\n"
    db_session.commit()
    client.post(f"{shop.factory}/checks", headers=h)
    work_once(app)
    resp = client.post(f"{shop.factory}/releases", json={}, headers=h)
    assert resp.status_code == 201, resp.get_json()


def _deploys():
    """Every deploy so far, oldest first, as (release number, status)."""
    db_session.expire_all()
    rows = db_session.query(FactoryDeployment).order_by(FactoryDeployment.created_at)
    return [(db_session.get(FactoryRelease, d.release_id).number, d.status) for d in rows]


@pytest.mark.parametrize("subscription", [False, True])
def test_letting_a_payment_go_leaves_down_an_app_taken_down_after_the_acceptance(
    app, client, shop, subscription
):
    # Release 1 is live. The payment stops counting (refunded, or its subscription falls
    # behind), the customer accepts release 2 while delivery is held, and only then does
    # the team take the app down.
    _built_to_deploy_on_acceptance(app, client, shop)
    recurring = {"kind": "recurring", "interval": "month"} if subscription else {}
    made = _ask(client, shop, gate="delivery", **recurring)
    _pay_the_stand_in(client, shop, made)
    assert client.post(f"{shop.portal}/releases/1/accept", json={}).status_code == 200
    work_deploys_once(app)
    _another_release(app, client, shop)
    if subscription:
        db_session.get(PaymentRequest, made["id"]).status = "past_due"
        db_session.commit()
    else:
        _refunded_in_full(made)
    assert client.post(f"{shop.portal}/releases/2/accept", json={}).status_code == 200
    assert _deploys() == [(1, "live")]
    assert client.delete(f"{shop.factory}/deploy", headers=shop.editor.headers).status_code == 200
    if subscription:  # it then ends, so nothing the customer does can clear it
        db_session.get(PaymentRequest, made["id"]).status = "canceled"
        db_session.commit()

    # Release 2 was never live and nobody stopped a deploy of it, but the team took the
    # app down knowing of the acceptance: letting the payment go must not publish it.
    resp = client.post(f"{shop.payments}/{made['id']}/waive", headers=shop.owner.headers)
    assert resp.status_code == 200 and resp.get_json()["outcome"] == "waived"
    assert _deploys() == [(1, "stopped")]
    by = [e.details["by"] for e in db_session.query(AuditEvent).filter_by(action="factory.deploy")]
    assert by == ["customer acceptance"]
    assert work_deploys_once(app) is False  # nothing is queued
    # The team can still deploy it by hand.
    deploy = f"{shop.factory}/releases/2/deploy"
    assert client.post(deploy, headers=shop.editor.headers).status_code == 202


def test_letting_a_payment_go_leaves_stopped_a_deploy_that_took_the_accepted_ones_place(
    app, client, shop
):
    # Release 2 is accepted and its deploy waits. The team deploys release 1 by hand,
    # which takes the waiting deploy's place, and then stops that.
    _built_to_deploy_on_acceptance(app, client, shop)
    made = _ask(client, shop, gate="delivery")
    _pay_the_stand_in(client, shop, made)
    _another_release(app, client, shop)
    assert client.post(f"{shop.portal}/releases/2/accept", json={}).status_code == 200
    assert _deploys() == [(2, "queued")]
    by_hand = f"{shop.factory}/releases/1/deploy"
    assert client.post(by_hand, headers=shop.editor.headers).status_code == 202
    assert _deploys() == [(1, "queued")]
    assert client.delete(f"{shop.factory}/deploy", headers=shop.editor.headers).status_code == 200
    _refunded_in_full(made)

    # No deploy of release 2 is on record any more, but the team stopped what it had put
    # in its place: nothing goes out by itself.
    resp = client.post(f"{shop.payments}/{made['id']}/waive", headers=shop.owner.headers)
    assert resp.status_code == 200 and resp.get_json()["outcome"] == "waived"
    assert _deploys() == [(1, "stopped")]
    assert work_deploys_once(app) is False


def test_letting_a_payment_go_deploys_a_release_accepted_after_the_app_was_taken_down(
    app, client, shop
):
    # The same steps in another order: the team takes the app down first, and the
    # customer accepts release 2 afterwards, while delivery is held.
    _built_to_deploy_on_acceptance(app, client, shop)
    made = _ask(client, shop, gate="delivery")
    _pay_the_stand_in(client, shop, made)
    assert client.post(f"{shop.portal}/releases/1/accept", json={}).status_code == 200
    work_deploys_once(app)
    _another_release(app, client, shop)
    _refunded_in_full(made)
    assert client.delete(f"{shop.factory}/deploy", headers=shop.editor.headers).status_code == 200
    assert client.post(f"{shop.portal}/releases/2/accept", json={}).status_code == 200
    assert _deploys() == [(1, "stopped")]

    # Without the hold this acceptance would have deployed release 2, down or not, so
    # letting the payment go does.
    resp = client.post(f"{shop.payments}/{made['id']}/waive", headers=shop.owner.headers)
    assert resp.status_code == 200
    assert _deploys() == [(1, "stopped"), (2, "queued")]
    work_deploys_once(app)
    assert _deploys() == [(1, "stopped"), (2, "live")]


def test_letting_a_payment_go_deploys_a_release_stopped_by_the_payment_check(app, client, shop):
    # Paid and accepted, but refunded before the queued deploy started: the deploy
    # checks the payment again and stops, so the release was never live.
    _built_to_deploy_on_acceptance(app, client, shop)
    made = _ask(client, shop, gate="delivery")
    _pay_the_stand_in(client, shop, made)
    assert client.post(f"{shop.portal}/releases/1/accept", json={}).status_code == 200
    _refunded_in_full(made)
    work_deploys_once(app)
    db_session.expire_all()
    assert db_session.query(FactoryDeployment).one().status == "failed"

    resp = client.post(f"{shop.payments}/{made['id']}/waive", headers=shop.owner.headers)
    assert resp.status_code == 200
    db_session.expire_all()
    statuses = sorted(d.status for d in db_session.query(FactoryDeployment))
    assert statuses == ["failed", "queued"]
    work_deploys_once(app)
    db_session.expire_all()
    assert sorted(d.status for d in db_session.query(FactoryDeployment)) == ["failed", "live"]


def test_a_customer_is_not_told_to_pay_what_they_can_no_longer_pay(app, client, shop):
    _built_to_deploy_on_acceptance(app, client, shop)
    download = f"{shop.portal}/releases/1/download"

    def told():
        project = client.get(shop.portal).get_json()["project"]
        held = client.get(download)
        assert held.status_code == 409
        return (
            project["delivery_waits_for_payment"],
            project["delivery_waits_for_team"],
            held.get_json()["message"],
        )

    # Something to pay: the customer is told the payment opens the download.
    made = _ask(client, shop, gate="delivery")
    pay = "The download opens once the payment the team asked for is made."
    assert told() == (True, False, pay)

    # Paid and refunded: the download is still held, but no payment of theirs opens it.
    _pay_the_stand_in(client, shop, made)
    _refunded_in_full(made)
    waits, for_team, message = told()
    assert waits and for_team
    assert "payment" not in message and "on hold" in message and "team" in message

    # Next to one they can still pay, paying is what they are asked for; once that is
    # paid, only the team is left to wait for.
    final = _ask(client, shop, title="Final invoice", amount="3000", gate="delivery")
    assert told() == (True, False, pay)
    _pay_the_stand_in(client, shop, final)
    assert told()[:2] == (True, True)

    # An owner lets the refunded one go: nothing is held any more.
    resp = client.post(f"{shop.payments}/{made['id']}/waive", headers=shop.owner.headers)
    assert resp.status_code == 200
    project = client.get(shop.portal).get_json()["project"]
    assert not project["delivery_waits_for_payment"] and not project["delivery_waits_for_team"]
    assert client.get(download).status_code == 200


def test_a_gate_names_what_the_customer_can_still_pay_and_what_they_cannot(client, shop):
    first = _ask(client, shop, title="Deposit", gate="delivery")
    _refund_once(client, first, 1, _pay_once(client, first, 1))
    _ask(client, shop, title="Final invoice", gate="delivery")
    db_session.expire_all()
    customer_id = db_session.query(CustomerProject).one().id
    problem = service.gate_problem(db_session, customer_id, "delivery")
    assert problem.startswith("Delivery waits for the customer to pay “Final invoice”.")
    assert "“Deposit” (refunded)" in problem
    assert problem.endswith("An owner can stop waiting for it under the customer's payments.")

    # Two the customer can no longer pay are "them", not "it".
    second = _ask(client, shop, title="Design fee", gate="approve")
    _refund_once(client, second, 2, _pay_once(client, second, 2))
    db_session.expire_all()
    problem = service.gate_problem(db_session, customer_id, "delivery")
    assert "“Deposit” (refunded)" in problem and "“Design fee” (refunded)" in problem
    assert problem.endswith("An owner can stop waiting for them under the customer's payments.")
    # Approving the brief waits for one of them only.
    problem = service.gate_problem(db_session, customer_id, "approve")
    assert problem == (
        "Approving the brief waits for “Design fee” (refunded), which the customer can no "
        "longer pay. An owner can stop waiting for it under the customer's payments."
    )


def test_a_refund_named_by_two_recorded_payments_goes_to_the_older_one(client, shop):
    # Stripe lets one PaymentIntent pay several invoices. Ymer's own checkouts never do
    # that, but should both be on record, the refund goes to the same one every time.
    made, _sub, _invoice = _stripe_subscription(client, shop)
    request = db_session.get(PaymentRequest, made["id"])
    now = service._now()
    # The newer one is stored first and sorts first by id, so only the order asked for
    # can put the older one ahead.
    for payment_id, age in (("in_a_newer", 0), ("in_z_older", 1)):
        db_session.add(
            BillingPayment(
                workspace_id=request.workspace_id,
                request_id=request.id,
                provider="stripe",
                provider_payment_id=payment_id,
                amount=4900,
                currency="usd",
                status="succeeded",
                created_at=now - timedelta(days=age),
            )
        )
        db_session.flush()
    db_session.commit()
    for ids in (["in_a_newer", "in_z_older"], ["in_z_older", "in_a_newer"]):
        assert service._payment_row(db_session, "stripe", ids).provider_payment_id == "in_z_older"
    only = service._payment_row(db_session, "stripe", ["in_a_newer"])
    assert only.provider_payment_id == "in_a_newer"
    assert service._payment_row(db_session, "stripe", ["", "in_none"]) is None


def test_another_customers_payment_cannot_be_waived(client, shop):
    made = _ask(client, shop, gate="delivery")
    _refund_once(client, made, 1, _pay_once(client, made, 1))
    other = _second_customer(client, shop)
    resp = client.post(
        f"{other.factory}/customer/payments/{made['id']}/waive", headers=shop.owner.headers
    )
    assert resp.status_code == 404
    assert db_session.get(PaymentRequest, made["id"]).gate == "delivery"


# --- Stripe refunds of subscription payments, whose charge names no invoice -----------------------


def _paid_subscription(client, shop):
    """A Stripe subscription whose first payment Ymer recorded, under its invoice in_9."""
    made, _sub, invoice = _stripe_subscription(client, shop)
    session = {
        "id": "cs_sub",
        "mode": "subscription",
        "payment_status": "paid",
        "subscription": "sub_9",
        "invoice": "in_9",
        "customer": "cus_9",
        "amount_total": 4900,
        "currency": "usd",
        "metadata": {"payment_request_id": made["id"]},
    }
    assert _stripe(client, "checkout.session.completed", session, "evt_cs").status_code == 200
    assert _stripe(client, "invoice.paid", invoice, "evt_inv").status_code == 200
    return made


def _lookups(api):
    return [c for c in api.calls if c.path.startswith("/v1/invoice_payments")]


# Since API version 2025-03-31.basil a charge names its PaymentIntent but no invoice, and
# a subscription's charge carries none of Ymer's metadata.
SUBSCRIPTION_CHARGE = {
    "id": "ch_9",
    "payment_intent": "pi_9",
    "amount": 4900,
    "currency": "usd",
    "metadata": {},
}


def test_a_refunded_subscription_payment_is_found_through_its_invoice(client, shop, api):
    made = _paid_subscription(client, shop)
    api.invoice_of["pi_9"] = "in_9"

    part = {**SUBSCRIPTION_CHARGE, "amount_refunded": 1900}
    # Stripe is asked on the word of a signed event only.
    forged = _stripe(client, "charge.refunded", part, "evt_ref1", secret="whsec_someone_else")
    assert forged.status_code == 400 and _lookups(api) == []
    resp = _stripe(client, "charge.refunded", part, "evt_ref1")
    assert resp.status_code == 200 and resp.get_json()["outcome"] == "applied"
    # Ymer asked Stripe which invoice that PaymentIntent paid.
    (call,) = _lookups(api)
    asked = dict(parse_qsl(call.path.split("?", 1)[1]))
    assert call.method == "GET" and call.headers["Authorization"] == "Bearer sk_test_123"
    assert asked["payment[type]"] == "payment_intent"
    assert asked["payment[payment_intent]"] == "pi_9"
    # The endpoint exists from this version on, whatever the account's default is.
    assert call.headers["Stripe-Version"] == "2025-03-31.basil"
    db_session.expire_all()
    (payment,) = db_session.query(BillingPayment).all()
    assert payment.provider_payment_id == "in_9"
    assert payment.refunded_amount == 1900 and payment.status == "succeeded"

    full = {**SUBSCRIPTION_CHARGE, "amount_refunded": 4900}
    assert _stripe(client, "charge.refunded", full, "evt_ref2").get_json()["outcome"] == "applied"
    db_session.expire_all()
    (payment,) = db_session.query(BillingPayment).all()
    assert payment.refunded_amount == 4900 and payment.status == "refunded"
    # One refunded payment does not end the subscription.
    assert db_session.get(PaymentRequest, made["id"]).status == "active"
    summary = client.get(f"{shop.base}/billing", headers=shop.owner.headers).get_json()
    (usd,) = summary["totals"]
    assert usd["received"] == 0 and usd["refunded"] == 4900

    # A delivery sent again is answered before anything is asked.
    assert _stripe(client, "charge.refunded", full, "evt_ref2").get_json()["outcome"] == (
        "duplicate"
    )
    assert len(_lookups(api)) == 2


def test_a_refund_that_names_its_payment_asks_stripe_nothing(client, shop, api):
    _paid_subscription(client, shop)
    # Older API versions: the charge names its invoice.
    old = {**SUBSCRIPTION_CHARGE, "invoice": "in_9", "amount_refunded": 4900}
    assert _stripe(client, "charge.refunded", old, "evt_ref1").get_json()["outcome"] == "applied"
    # A one-time payment is recorded under its PaymentIntent.
    once = _ask(client, shop)
    _pay_once(client, once, 1)
    charge = {"id": "ch_1", "payment_intent": "pi_1", "amount_refunded": once["amount"]}
    assert _stripe(client, "charge.refunded", charge, "evt_ref2").get_json()["outcome"] == (
        "applied"
    )
    db_session.expire_all()
    assert {p.status for p in db_session.query(BillingPayment)} == {"refunded"}
    assert _lookups(api) == []


def test_a_refund_of_something_ymer_did_not_sell_is_ignored(client, shop, api):
    _paid_subscription(client, shop)
    # A charge that paid no invoice, and one that paid an invoice Ymer never recorded.
    api.invoice_of["pi_else"] = "in_else"
    for n, intent in enumerate(("pi_other", "pi_else")):
        charge = {**SUBSCRIPTION_CHARGE, "payment_intent": intent, "amount_refunded": 4900}
        resp = _stripe(client, "charge.refunded", charge, f"evt_ref{n}")
        assert resp.status_code == 200 and resp.get_json()["outcome"] == "ignored"
    assert len(_lookups(api)) == 2
    # A charge with no PaymentIntent leaves nothing to ask about.
    bare = {"id": "ch_old", "amount_refunded": 4900, "metadata": {}}
    assert _stripe(client, "charge.refunded", bare, "evt_bare").get_json()["outcome"] == "ignored"
    assert len(_lookups(api)) == 2
    db_session.expire_all()
    (payment,) = db_session.query(BillingPayment).all()
    assert payment.refunded_amount == 0 and payment.status == "succeeded"


def test_a_refund_comes_again_when_stripe_cannot_be_asked(client, shop, api):
    _paid_subscription(client, shop)
    api.invoice_of["pi_9"] = "in_9"
    charge = {**SUBSCRIPTION_CHARGE, "amount_refunded": 4900}
    # A restricted key that may not read invoices, say: the refund is not kept, so Stripe
    # delivers it again, and it counts once the key is put right.
    api.refuse_lookup = 403
    assert _stripe(client, "charge.refunded", charge, "evt_ref").status_code == 503
    db_session.expire_all()
    assert db_session.query(BillingEvent).filter_by(event_id="evt_ref").count() == 0
    assert db_session.query(BillingPayment).one().refunded_amount == 0

    # Stripe is having trouble: it is asked once, not again while its own webhook waits.
    # The next delivery is the next try.
    api.refuse_lookup = 503
    assert _stripe(client, "charge.refunded", charge, "evt_ref").status_code == 503
    assert len(_lookups(api)) == 2
    db_session.expire_all()
    assert db_session.query(BillingEvent).filter_by(event_id="evt_ref").count() == 0

    # An answer that is not what Stripe sends (a proxy in between, say) is no answer.
    api.refuse_lookup = None
    for odd in ([], "busy", None, {"object": "list"}, {"data": None}, {"data": {}}):
        api.lookup_answer = odd
        assert _stripe(client, "charge.refunded", charge, "evt_ref").status_code == 503, odd
        db_session.expire_all()
        assert db_session.query(BillingEvent).filter_by(event_id="evt_ref").count() == 0
    assert db_session.query(BillingPayment).one().refunded_amount == 0

    api.lookup_answer = UNSET
    resp = _stripe(client, "charge.refunded", charge, "evt_ref")
    assert resp.status_code == 200 and resp.get_json()["outcome"] == "applied"
    db_session.expire_all()
    assert db_session.query(BillingPayment).one().status == "refunded"


def test_a_provider_answer_that_is_not_an_object_is_refused_for_every_call(api):
    # The check sits where both providers' calls go through, not in the refund lookup.
    for odd in ([], "busy", None, 7):
        api.lookup_answer = odd
        with pytest.raises(BillingError, match="Paddle sent an answer Ymer could not read"):
            base_mod.call(
                "Paddle",
                "GET",
                f"{api.url}/v1/invoice_payments?any=call",
                headers={},
                data=None,
                timeout=5,
                message=lambda detail: None,
            )
    api.lookup_answer = {"data": []}
    answer = base_mod.call(
        "Paddle",
        "GET",
        f"{api.url}/v1/invoice_payments?any=call",
        headers={},
        data=None,
        timeout=5,
        message=lambda detail: None,
    )
    assert answer == {"data": []}


def test_a_slow_refund_lookup_does_not_keep_stripe_waiting(client, shop, api, monkeypatch):
    _paid_subscription(client, shop)
    api.invoice_of["pi_9"] = "in_9"
    charge = {**SUBSCRIPTION_CHARGE, "amount_refunded": 4900}
    # Stripe's API does not answer. The lookup gives up after its own short wait, not the
    # 20 seconds other calls are allowed, and the refund comes again.
    assert shop.app.extensions["ymer_settings"].billing_timeout == 20
    monkeypatch.setattr(stripe_mod, "LOOKUP_TIMEOUT", 0.2)
    api.hold_lookup = threading.Event()
    resp = _stripe(client, "charge.refunded", charge, "evt_ref")
    api.hold_lookup.set()
    assert resp.status_code == 503 and resp.get_json()["retry"] is True
    assert len(_lookups(api)) == 1
    db_session.expire_all()
    assert db_session.query(BillingEvent).filter_by(event_id="evt_ref").count() == 0
    assert db_session.query(BillingPayment).one().refunded_amount == 0

    api.hold_lookup = None
    resp = _stripe(client, "charge.refunded", charge, "evt_ref")
    assert resp.status_code == 200 and resp.get_json()["outcome"] == "applied"
    db_session.expire_all()
    assert db_session.query(BillingPayment).one().status == "refunded"


def test_only_the_refund_lookup_has_the_short_wait(app, client, shop, api, monkeypatch):
    waits: dict[str, float] = {}
    real = base_mod.call

    def call(provider, method, url, **kwargs):
        waits[url.split("?")[0].rsplit("/", 1)[1]] = kwargs["timeout"]
        return real(provider, method, url, **kwargs)

    monkeypatch.setattr(base_mod, "call", call)
    made = _paid_subscription(client, shop)
    api.invoice_of["pi_9"] = "in_9"
    assert client.post(f"{shop.portal}/payments/{made['id']}/manage").status_code == 200
    part = {**SUBSCRIPTION_CHARGE, "amount_refunded": 1900}
    assert _stripe(client, "charge.refunded", part, "evt_ref1").status_code == 200
    assert waits == {"sessions": 20, "invoice_payments": 5}

    # A server set to wait less than that everywhere waits no longer here.
    set_settings(app, billing_timeout=2.0)
    full = {**SUBSCRIPTION_CHARGE, "amount_refunded": 4900}
    assert _stripe(client, "charge.refunded", full, "evt_ref2").status_code == 200
    assert waits["invoice_payments"] == 2


def test_a_refund_counts_only_against_an_invoice_its_payment_paid(client, shop, api):
    _paid_subscription(client, shop)
    api.invoice_of["pi_9"] = "in_9"
    charge = {**SUBSCRIPTION_CHARGE, "amount_refunded": 4900}
    # The PaymentIntent was tried on the invoice but did not pay it (the invoice was paid
    # another way): its refund is not money back from the payment Ymer recorded.
    for status in ("canceled", "open"):
        api.invoice_payment_status = status
        resp = _stripe(client, "charge.refunded", charge, f"evt_{status}")
        assert resp.status_code == 200 and resp.get_json()["outcome"] == "ignored"
    db_session.expire_all()
    payment = db_session.query(BillingPayment).one()
    assert payment.refunded_amount == 0 and payment.status == "succeeded"

    api.invoice_payment_status = "paid"
    assert _stripe(client, "charge.refunded", charge, "evt_paid").get_json()["outcome"] == "applied"
    db_session.expire_all()
    assert db_session.query(BillingPayment).one().status == "refunded"


def test_a_paddle_refund_of_something_ymer_did_not_sell_asks_nobody(client, shop, api):
    adjustment = {
        "action": "refund",
        "status": "approved",
        "transaction_id": "txn_elsewhere",
        "totals": {"total": "125000"},
        "currency_code": "USD",
    }
    resp = _paddle(client, "adjustment.created", adjustment, "evt_adj")
    assert resp.status_code == 200 and resp.get_json()["outcome"] == "ignored"
    # An adjustment names its transaction, so there is nothing to look up.
    assert api.calls == []
