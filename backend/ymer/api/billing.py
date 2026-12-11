"""Billing: payment requests to portal customers, their checkouts, and provider webhooks.

For the workspace (signed in):

- ``GET  /api/workspaces/<ws>/billing``     which providers this server has, the
                                             workspace's choice, totals and every request
                                             (owners)
- ``PUT  /api/workspaces/<ws>/billing``     {provider?, currency?} (owners)

For one factory that came in through the customer portal, under
``/api/workspaces/<ws>/factories/<factory page id>/customer``:

- ``GET  /payments``                        the requests and the payments received (viewer)
- ``POST /payments``                        {title, description?, amount, currency?, kind,
                                             interval?, gate?, provider?}: ask the customer
                                             for a payment (owners)
- ``POST /payments/<id>/cancel``            withdraw an open request, or stop a
                                             subscription at the end of its period (owners)

Public, with no Ymer account:

- ``POST /api/portal/<secret>/payments/<id>/checkout``  the provider's checkout page
- ``POST /api/portal/<secret>/payments/<id>/manage``    the provider's subscription page
- ``POST /api/billing/webhooks/<stripe|paddle>``         the providers' webhooks (signed)
- ``GET  /api/billing/paddle/<id>``                      what the Paddle checkout page loads
- ``GET  /api/billing/fake/checkout/<id>`` (+ ``/pay``, ``/decline``)  the fake provider's
                                             stand-in checkout (development only)

Only workspace owners ask for money or stop a subscription; the team's other members
see the payments. Customers never see a provider's internal ids or error details.
"""

import html
import uuid
from typing import Literal

from flask import Blueprint, Response, current_app, redirect, request
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from werkzeug.exceptions import BadRequest, Conflict, NotFound, ServiceUnavailable

from ymer import audit, billing, mail, ratelimit
from ymer.api.portal import _customer, _no_cache, _portal, _project, _taken_on
from ymer.api.validation import parse_body
from ymer.api.workspaces import scope_for
from ymer.app import settings_for
from ymer.auth import current_user, login_required
from ymer.billing import BillingError, WebhookError, service
from ymer.billing.base import PAID, PAYMENT_FAILED, ProviderEvent, parse_amount
from ymer.db import db_session
from ymer.models import (
    IntakePortal,
    PaymentGate,
    PaymentKind,
    PaymentRequest,
    PaymentStatus,
    Role,
)
from ymer.portal import new_token

workspace_bp = Blueprint("billing", __name__, url_prefix="/workspaces/<uuid:workspace_id>")
team_bp = Blueprint(
    "customer_payments",
    __name__,
    url_prefix="/workspaces/<uuid:workspace_id>/factories/<uuid:page_id>/customer/payments",
)
public_bp = Blueprint("billing_public", __name__)


def _settings():
    return settings_for(current_app)


def _billing_error(exc: BillingError) -> Conflict:
    return Conflict(str(exc))


# --- the workspace ------------------------------------------------------------------------


def _workspace_json(workspace_id: uuid.UUID) -> dict:
    settings = _settings()
    portal = _portal(workspace_id)
    return {
        "providers": billing.describe(settings),
        "default_provider": billing.default_provider(settings),
        "provider": service.workspace_provider(db_session, workspace_id, settings),
        "chosen_provider": portal.billing_provider if portal else None,
        "currency": service.workspace_currency(db_session, workspace_id, settings),
        "webhooks": {
            name: mail.absolute(settings, f"/api/billing/webhooks/{name}")
            for name in ("stripe", "paddle")
        },
    }


@workspace_bp.get("/billing")
@login_required
def get_billing(workspace_id: uuid.UUID):
    scope = scope_for(workspace_id)
    scope.require_workspace_role(Role.OWNER)
    data = {**_workspace_json(workspace_id), **service.summary(db_session, workspace_id)}
    db_session.rollback()
    return _no_cache(data)


class BillingSettingsBody(BaseModel):
    # "" goes back to the server's default.
    provider: str | None = None
    currency: str | None = Field(default=None, max_length=3)

    @field_validator("currency")
    @classmethod
    def _currency(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip().lower()
        if value and (len(value) != 3 or not value.isalpha()):
            raise ValueError("Use a 3-letter currency code, e.g. USD or EUR.")
        return value


@workspace_bp.put("/billing")
@login_required
def update_billing(workspace_id: uuid.UUID):
    scope = scope_for(workspace_id)
    scope.require_workspace_role(Role.OWNER)
    body = parse_body(BillingSettingsBody)
    portal = _portal(workspace_id)
    if portal is None:
        portal = IntakePortal(
            workspace_id=workspace_id,
            token=new_token(),
            title=f"Start a project with {scope.workspace.name}"[:200],
            intro="",
            enabled=False,
            created_by_id=current_user().id,
        )
        db_session.add(portal)
    if body.provider is not None:
        if body.provider and body.provider not in billing.configured(_settings()):
            raise BadRequest("That payment provider is not set up on this server.")
        portal.billing_provider = body.provider or None
    if body.currency is not None:
        portal.billing_currency = body.currency or None
    audit.record(
        "billing.settings",
        actor=current_user(),
        workspace_id=workspace_id,
        details={"provider": portal.billing_provider, "currency": portal.billing_currency},
    )
    db_session.flush()
    data = _workspace_json(workspace_id)
    db_session.commit()
    return _no_cache(data)


# --- one customer's payments, for the team -------------------------------------------------


def _team_payments(customer) -> list[dict]:
    return service.customer_payments(db_session, customer, for_team=True)


@team_bp.get("")
@login_required
def list_payments(workspace_id: uuid.UUID, page_id: uuid.UUID):
    scope, _page, _project_row, customer = _customer(workspace_id, page_id, Role.VIEWER)
    settings = _settings()
    data = {
        "payments": _team_payments(customer),
        "can_request": scope.is_owner,
        "providers": billing.describe(settings),
        "provider": service.workspace_provider(db_session, workspace_id, settings),
        "currency": service.workspace_currency(db_session, workspace_id, settings),
    }
    db_session.rollback()
    return _no_cache(data)


class PaymentBody(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=2000)
    # As people write it: "1250", "1250.50" or "1 250,50".
    amount: str = Field(min_length=1, max_length=30)
    currency: str | None = Field(default=None, min_length=3, max_length=3)
    kind: Literal["one_time", "recurring"] = "one_time"
    interval: Literal["month", "year"] | None = None
    gate: Literal["none", "approve", "delivery"] = "none"
    provider: str | None = None


@team_bp.post("")
@login_required
def request_payment(workspace_id: uuid.UUID, page_id: uuid.UUID):
    scope, page, _project_row, customer = _customer(workspace_id, page_id, Role.VIEWER)
    if not scope.is_owner:
        raise Conflict("Only the workspace's owners ask customers for payments.")
    body = parse_body(PaymentBody)
    settings = _settings()
    provider = body.provider or service.workspace_provider(db_session, workspace_id, settings)
    if not provider:
        raise ServiceUnavailable(
            "Payments are not set up on this server. Set Stripe or Paddle keys in ymer.env."
        )
    if provider not in billing.configured(settings):
        raise BadRequest("That payment provider is not set up on this server.")
    title = " ".join(body.title.split())
    if not title:
        raise BadRequest("Give the payment a name the customer understands.")
    currency = body.currency or service.workspace_currency(db_session, workspace_id, settings)
    currency = currency.lower()
    if not currency.isalpha():
        raise BadRequest("Use a 3-letter currency code, e.g. USD or EUR.")
    try:
        amount = parse_amount(body.amount, currency)
    except ValueError as exc:
        raise BadRequest(str(exc)) from exc
    kind = PaymentKind(body.kind)
    if kind is PaymentKind.RECURRING and body.interval is None:
        raise BadRequest("Say how often a subscription is paid: every month or every year.")
    try:
        row = service.create_request(
            db_session,
            customer,
            provider=provider,
            title=title,
            description=body.description.strip(),
            amount=amount,
            currency=currency,
            kind=kind,
            interval=body.interval,
            gate=PaymentGate(body.gate),
            user_id=current_user().id,
        )
    except BillingError as exc:
        raise _billing_error(exc) from exc
    audit.record(
        "billing.request",
        actor=current_user(),
        workspace_id=workspace_id,
        target=("page", page.id),
        details={"request": str(row.id), "amount": amount, "currency": currency, "kind": kind},
    )
    payments = _team_payments(customer)
    db_session.commit()
    return _no_cache({"payments": payments}, 201)


def _team_request(customer, request_id: uuid.UUID) -> PaymentRequest:
    row = db_session.get(PaymentRequest, request_id)
    if row is None or row.customer_id != customer.id:
        raise NotFound("No such payment request.")
    return row


@team_bp.post("/<uuid:request_id>/cancel")
@login_required
def cancel_payment(workspace_id: uuid.UUID, page_id: uuid.UUID, request_id: uuid.UUID):
    scope, page, _project_row, customer = _customer(workspace_id, page_id, Role.VIEWER)
    if not scope.is_owner:
        raise Conflict("Only the workspace's owners stop payments.")
    row = _team_request(customer, request_id)
    try:
        outcome = service.cancel_request(db_session, row, _settings())
    except BillingError as exc:
        raise _billing_error(exc) from exc
    audit.record(
        "billing.cancel",
        actor=current_user(),
        workspace_id=workspace_id,
        target=("page", page.id),
        details={"request": str(row.id), "outcome": outcome},
    )
    payments = _team_payments(customer)
    db_session.commit()
    return _no_cache({"payments": payments, "outcome": outcome})


# --- the customer -------------------------------------------------------------------------------


def _customer_request(customer, request_id: uuid.UUID) -> PaymentRequest:
    row = db_session.get(PaymentRequest, request_id)
    if row is None or row.customer_id != customer.id:
        raise NotFound("This payment is not part of your project.")
    return row


@public_bp.post("/portal/<secret>/payments/<uuid:request_id>/checkout")
def customer_checkout(secret: str, request_id: uuid.UUID):
    customer, _page, _project_row = _project(secret, write=True)
    _taken_on(customer)
    row = _customer_request(customer, request_id)
    if row.status != PaymentStatus.OPEN.value:
        raise Conflict("This payment is already settled.")
    try:
        url = service.start_checkout(db_session, row, customer, _settings())
    except BillingError as exc:
        db_session.rollback()
        raise Conflict(
            "The payment page could not be opened. Try again in a minute, or write to the team."
        ) from exc
    db_session.commit()
    return _no_cache({"url": url})


@public_bp.post("/portal/<secret>/payments/<uuid:request_id>/manage")
def customer_manage(secret: str, request_id: uuid.UUID):
    customer, _page, _project_row = _project(secret, write=True)
    row = _customer_request(customer, request_id)
    try:
        url = service.manage_link(row, _settings())
    except BillingError as exc:
        db_session.rollback()
        raise Conflict(
            "The subscription page could not be opened. Try again in a minute, or write to "
            "the team."
        ) from exc
    db_session.rollback()
    return _no_cache({"url": url})


# --- webhooks -----------------------------------------------------------------------------------


@public_bp.post("/billing/webhooks/<provider>")
def webhook(provider: str):
    if provider not in ("stripe", "paddle"):
        raise NotFound()
    settings = _settings()
    try:
        handler = billing.get_provider(provider, settings)
    except BillingError as exc:
        raise NotFound("This payment provider is not set up here.") from exc
    body = request.get_data(cache=False)
    headers = {k.lower(): v for k, v in request.headers.items()}
    try:
        event = handler.parse_webhook(body, headers)
    except WebhookError as exc:
        current_app.logger.warning("Refused a %s webhook: %s", provider, exc)
        raise BadRequest("Invalid webhook.") from exc
    try:
        outcome = service.apply_event(db_session, provider, event, settings)
        db_session.commit()
    except Exception:
        db_session.rollback()
        current_app.logger.exception("Could not apply %s event %s", provider, event.id)
        # A 5xx makes the provider deliver it again later.
        raise
    return _no_cache({"received": True, "outcome": outcome})


@public_bp.get("/billing/paddle/<uuid:request_id>")
def paddle_page(request_id: uuid.UUID):
    """What the Paddle checkout page needs. The client token is public by design."""
    settings = _settings()
    if "paddle" not in billing.configured(settings):
        raise NotFound("Paddle is not set up here.")
    db_session.rollback()
    return _no_cache(
        {"client_token": settings.paddle_client_token, "environment": settings.paddle_environment}
    )


# --- the fake provider's checkout (development) --------------------------------------------------


def _fake_request(checkout_id: str) -> PaymentRequest:
    if _settings().env == "production" or "fake" not in billing.configured(_settings()):
        raise NotFound()
    if not checkout_id.startswith("fake_cs_") or len(checkout_id) > 64:
        raise NotFound()
    row = db_session.scalar(
        select(PaymentRequest).where(
            PaymentRequest.provider == "fake", PaymentRequest.checkout_id == checkout_id
        )
    )
    if row is None:
        raise NotFound()
    return row


FAKE_PAGE = """<!doctype html><html><head><meta charset="utf-8"><title>Test checkout</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>body{{font-family:system-ui,sans-serif;max-width:30rem;margin:4rem auto;padding:0 1rem}}
.box{{border:1px solid #ccc;border-radius:12px;padding:1.5rem}}button{{font-size:1rem;
padding:.6rem 1.2rem;margin-right:.5rem;border-radius:8px;border:1px solid #888}}
.pay{{background:#1f6feb;color:#fff;border-color:#1f6feb}}</style></head><body>
<div class="box"><p><strong>Test checkout</strong>: no real money moves.</p>
<h1>{title}</h1><p>{amount}</p>
<form method="post" action="{pay}"><button class="pay">Pay (test)</button></form>
<form method="post" action="{decline}"><button>Card declined (test)</button></form>
</div></body></html>"""


@public_bp.get("/billing/fake/checkout/<checkout_id>")
def fake_checkout(checkout_id: str):
    row = _fake_request(checkout_id)
    base = f"/api/billing/fake/checkout/{checkout_id}"
    page = FAKE_PAGE.format(
        title=html.escape(row.title),
        amount=html.escape(service.describe_amount(row)),
        pay=f"{base}/pay",
        decline=f"{base}/decline",
    )
    db_session.rollback()
    return Response(page, mimetype="text/html", headers={"Cache-Control": "no-store"})


@public_bp.post("/billing/fake/checkout/<checkout_id>/<choice>")
def fake_checkout_answer(checkout_id: str, choice: str):
    if choice not in ("pay", "decline"):
        raise NotFound()
    ratelimit.hit("portal", ratelimit.client_ip(), _settings().rate_limit_portal, 60, "Slow down.")
    row = _fake_request(checkout_id)
    event = ProviderEvent(
        id=f"fake_evt_{uuid.uuid4().hex}",
        type=f"fake.checkout.{choice}",
        action=PAID if choice == "pay" else PAYMENT_FAILED,
        request_id=str(row.id),
        checkout_id=checkout_id,
        payment_id=f"fake_pay_{uuid.uuid4().hex}" if choice == "pay" else None,
        customer_id=f"fake_cus_{row.customer_id.hex[:12]}",
        subscription_id=f"fake_sub_{row.id.hex[:12]}" if row.kind == "recurring" else None,
        amount=row.amount,
        currency=row.currency,
        error="The test card was declined." if choice == "decline" else None,
    )
    service.apply_event(db_session, "fake", event, _settings())
    result = "paid" if choice == "pay" else "canceled"
    db_session.commit()
    return redirect(mail.absolute(_settings(), f"/portal/return?payment={row.id}&result={result}"))
