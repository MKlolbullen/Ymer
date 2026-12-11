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
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace
from urllib.parse import parse_qsl

import pytest

from tests.factories import make_user, make_workspace
from ymer import billing, mail
from ymer.billing import paddle as paddle_mod
from ymer.billing import stripe as stripe_mod
from ymer.billing.base import WebhookError, format_amount, parse_amount
from ymer.db import db_session
from ymer.factory.runner import work_once
from ymer.models import (
    AuditEvent,
    BillingEvent,
    BillingPayment,
    CustomerEvent,
    CustomerProject,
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


class FakeApi:
    """Answers Stripe- and Paddle-shaped calls and remembers each request."""

    def __init__(self):
        self.calls: list[SimpleNamespace] = []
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
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = do_DELETE = _answer

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def route(self, method, path, body):
        n = len(self.calls)
        # Stripe
        if path == "/v1/checkout/sessions":
            return 200, {"id": f"cs_test_{n}", "url": f"https://checkout.stripe.com/c/pay/cs_{n}"}
        if path.startswith("/v1/checkout/sessions/") and path.endswith("/expire"):
            return 200, {"id": path.split("/")[4], "status": "expired"}
        if path == "/v1/billing_portal/sessions":
            return 200, {"url": "https://billing.stripe.com/p/session/test"}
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
    return resp.get_json()["payments"][-1]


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
    ],
)
def test_amounts_are_read_as_people_write_them(text, currency, minor):
    assert parse_amount(text, currency) == minor


@pytest.mark.parametrize(
    ("text", "currency"),
    [("0", "usd"), ("-5", "usd"), ("1.234", "usd"), ("12.5", "jpy"), ("abc", "usd"), ("1", "kwd")],
)
def test_bad_amounts_are_refused(text, currency):
    with pytest.raises(ValueError):
        parse_amount(text, currency)


def test_amounts_are_shown_in_their_currency():
    assert format_amount(125050, "usd") == "1,250.50 USD"
    assert format_amount(5000, "jpy") == "5,000 JPY"


def test_providers_come_from_the_keys_that_are_set(app):
    settings = app.extensions["ymer_settings"]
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
    assert billing.configured(both.model_copy(update={"billing_provider": "off"})) == []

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


def test_customers_only_reach_their_own_payments(client, shop):
    made = _ask(client, shop)
    other = client.post(
        "/api"
        + client.get(f"{shop.base}/intake-portal", headers=shop.owner.headers).get_json()["portal"][
            "path"
        ],
        json={**IDEA, "email": "other@example.com"},
    ).get_json()["path"]
    resp = client.post(f"/api{other}/payments/{made['id']}/checkout")
    assert resp.status_code in (404, 409)  # not theirs (or not taken on yet)
    assert db_session.query(CustomerEvent).filter_by(kind="payment_received").count() == 0
