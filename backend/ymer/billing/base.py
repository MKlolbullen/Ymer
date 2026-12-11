"""What every payment provider gives Ymer, and the small helpers they share.

A provider (``ymer.billing.stripe``, ``ymer.billing.paddle``, ``ymer.billing.fake``)
does five things: opens a hosted checkout for one payment request, reads and verifies
its webhooks into a ``ProviderEvent``, gives a paying customer a link to manage a
subscription (card, invoices, cancel), stops a subscription at the end of its
period, and says which payment a refund is of when the refund names it by an id Ymer
never saw. Everything else (which request an event belongs to, what it changes, who is
told) is the same for all of them and lives in ``ymer.billing.service``.
"""

import hmac
import json
import logging
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Context, Decimal, InvalidOperation
from typing import Any, Protocol

log = logging.getLogger(__name__)


class BillingError(Exception):
    """A provider refused or could not be reached. The message is safe to show."""


class WebhookError(Exception):
    """A webhook that is not from the provider (bad or old signature, unreadable body)."""


@dataclass
class Checkout:
    id: str
    url: str


# What an event means for Ymer, whatever the provider called it.
PAID = "paid"  # money arrived (a first payment or a renewal)
PAYMENT_FAILED = "payment_failed"  # a card was declined (checkout or renewal)
CHECKOUT_EXPIRED = "checkout_expired"  # the customer never finished a checkout
SUBSCRIPTION = "subscription"  # a subscription's status or period changed
REFUND = "refund"  # money went back
IGNORE = "ignore"


@dataclass
class ProviderEvent:
    id: str
    type: str
    action: str = IGNORE
    # Ymer's payment request id, when the provider carries it back (metadata).
    request_id: str | None = None
    checkout_id: str | None = None
    # The payment's id at the provider; payments are recorded once per id.
    payment_id: str | None = None
    # Other ids a refund may name the payment by.
    payment_aliases: list[str] = field(default_factory=list)
    customer_id: str | None = None
    subscription_id: str | None = None
    amount: int | None = None
    currency: str | None = None
    # SUBSCRIPTION: active, past_due or canceled (None: nothing to change).
    status: str | None = None
    period_end: datetime | None = None
    cancel_at_period_end: bool | None = None
    # REFUND: the total refunded so far (Stripe), or this refund alone (Paddle).
    refunded_total: int | None = None
    refunded_delta: int | None = None
    error: str | None = None


class PaymentProvider(Protocol):
    name: str
    label: str

    def create_checkout(
        self,
        request: Any,
        *,
        email: str,
        success_url: str,
        cancel_url: str,
        page_url: str,
    ) -> Checkout: ...

    def expire_checkout(self, checkout_id: str) -> None:
        """Close a checkout so it can no longer be paid. Returns quietly when it is
        already closed; raises BillingError when it may still be payable, or was paid."""
        ...

    def parse_webhook(self, body: bytes, headers: dict[str, str]) -> ProviderEvent: ...

    def manage_url(self, request: Any, *, return_url: str) -> str: ...

    def cancel_subscription(self, request: Any) -> tuple[datetime | None, bool]:
        """Stop the subscription. Answers (when it ends, whether it ended right away)."""
        ...

    def refund_aliases(self, event: ProviderEvent) -> list[str]:
        """Other ids the payment a refund names may be recorded under, asked of the
        provider when the event itself names none Ymer knows. Raises BillingError when
        the provider cannot be asked."""
        ...


# --- money ---------------------------------------------------------------------------------

# Currencies whose smallest unit is the whole unit (Stripe's list; Paddle agrees on the
# ones it supports). Three-decimal currencies are not offered. Stripe names UGX both
# here and, like ISK, among its special cases (amounts in hundredths); it stays as this
# list has it until a test-mode charge settles which one holds.
ZERO_DECIMAL = frozenset(
    [
        "bif",
        "clp",
        "djf",
        "gnf",
        "jpy",
        "kmf",
        "krw",
        "mga",
        "pyg",
        "rwf",
        "ugx",
        "vnd",
        "vuv",
        "xaf",
        "xof",
        "xpf",
    ]
)
THREE_DECIMAL = frozenset(["bhd", "jod", "kwd", "omr", "tnd"])
# Counted in hundredths like most currencies, but charged in whole units only (Stripe:
# "represent it as a two-decimal value, where the decimal amount is always 00"). Paddle
# does not offer it.
WHOLE_ONLY = frozenset(["isk"])
# Stripe's ceiling for one charge, in the smallest unit.
MAX_AMOUNT = 99_999_999


def decimals(currency: str) -> int:
    return 0 if currency.lower() in ZERO_DECIMAL else 2


def check_currency(currency: str) -> str:
    """A currency code payments can be asked for in, lower case; ValueError if not."""
    code = currency.strip().lower()
    if len(code) != 3 or not code.isascii() or not code.isalpha():
        raise ValueError("Use a 3-letter currency code, e.g. USD or EUR.")
    if code in THREE_DECIMAL:
        raise ValueError("Payments in this currency are not supported.")
    return code


def parse_amount(text: str, currency: str) -> int:
    """'1 250,50' or '1250.50' in ``currency`` as an integer of its smallest unit."""
    currency = check_currency(currency)
    cleaned = text.strip().replace(" ", "").replace("\u00a0", "")
    if cleaned.count(",") == 1 and "." not in cleaned:
        cleaned = cleaned.replace(",", ".")
    cleaned = cleaned.replace(",", "")
    try:
        value = Decimal(cleaned)
    except InvalidOperation as exc:
        raise ValueError("Enter the amount as a number, e.g. 1250.00.") from exc
    if not value.is_finite():
        raise ValueError("Enter the amount as a number, e.g. 1250.00.")
    places = decimals(currency)
    # Bounds first, on the exact value: a huge exponent never becomes a huge integer.
    if value <= 0:
        raise ValueError("The amount must be more than zero.")
    if value > Decimal(MAX_AMOUNT).scaleb(-places):
        raise ValueError("The amount is too large for one payment.")
    # The fraction check on the exact digits, so no rounding hides a fractional cent.
    fraction = 0 if currency in WHOLE_ONLY else places
    _sign, digits, exponent = value.as_tuple()
    trailing = len(digits) - len("".join(map(str, digits)).rstrip("0"))
    if isinstance(exponent, int) and exponent + min(trailing, -exponent) + fraction < 0:
        raise ValueError(
            "This currency has no fractions." if fraction == 0 else "Use at most 2 decimals."
        )
    minor_int = int(value.scaleb(places, context=Context(prec=40)))
    if minor_int <= 0:
        raise ValueError("The amount must be more than zero.")
    return minor_int


def format_amount(amount: int, currency: str) -> str:
    """For emails: '1,250.00 USD'."""
    places = decimals(currency)
    value = Decimal(amount) / (10**places)
    return f"{value:,.{places}f} {currency.upper()}"


# --- webhooks ------------------------------------------------------------------------------


def check_age(timestamp: str, tolerance: int) -> None:
    try:
        sent = int(timestamp)
    except ValueError as exc:
        raise WebhookError("Unreadable signature timestamp.") from exc
    if abs(time.time() - sent) > tolerance:
        raise WebhookError("The webhook is too old (or the server clock is off).")


def matches(expected: str, candidates: list[str]) -> bool:
    return any(hmac.compare_digest(expected, c) for c in candidates)


def from_timestamp(value: Any) -> datetime | None:
    """A Unix time (Stripe) or an ISO 8601 string (Paddle)."""
    if value in (None, ""):
        return None
    if isinstance(value, int | float):
        return datetime.fromtimestamp(value, UTC)
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def dig(data: Any, *path: str) -> Any:
    for key in path:
        if not isinstance(data, dict):
            return None
        data = data.get(key)
    return data


def read_json(body: bytes) -> dict:
    try:
        data = json.loads(body)
    except (ValueError, UnicodeDecodeError) as exc:
        raise WebhookError("The webhook body is not JSON.") from exc
    if not isinstance(data, dict):
        raise WebhookError("The webhook body is not a JSON object.")
    return data


# --- HTTP ------------------------------------------------------------------------------------


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """An API key is never sent on to another address."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


RETRY_STATUS = frozenset({429, 500, 502, 503, 504})


def call(
    provider: str,
    method: str,
    url: str,
    *,
    headers: dict[str, str],
    data: bytes | None,
    timeout: float,
    message: Any,
    retries: int = 1,
) -> dict:
    """One API request. ``message`` turns an error answer's JSON into a safe sentence.

    A request is repeated after a timeout or a 5xx only when that is safe: Stripe's
    writes carry an idempotency key. Paddle has none, so its creates pass retries=0."""
    opener = urllib.request.build_opener(_NoRedirect)
    for attempt in range(retries + 1):
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with opener.open(req, timeout=timeout) as response:
                raw = response.read()
                answer = json.loads(raw) if raw else {}
                if not isinstance(answer, dict):
                    # Both providers answer with an object. A list, a string or null (from
                    # a proxy in between, say) is no more an answer than broken JSON.
                    raise ValueError("not a JSON object")
                return answer
        except urllib.error.HTTPError as exc:
            try:
                detail = json.loads(exc.read() or b"{}")
            except ValueError:
                detail = {}
            log.warning("%s API %s %s answered %s", provider, method, url, exc.code)
            if exc.code in RETRY_STATUS and attempt < retries:
                time.sleep(min(2**attempt, 4))
                continue
            if exc.code in (401, 403):
                raise BillingError(f"{provider} rejected the API key.") from exc
            raise BillingError(message(detail) or f"{provider} answered {exc.code}.") from exc
        except (urllib.error.URLError, TimeoutError) as exc:
            if attempt < retries:
                time.sleep(min(2**attempt, 4))
                continue
            raise BillingError(f"Could not reach {provider}. Try again shortly.") from exc
        except ValueError as exc:
            raise BillingError(f"{provider} sent an answer Ymer could not read.") from exc
    raise AssertionError("unreachable")
