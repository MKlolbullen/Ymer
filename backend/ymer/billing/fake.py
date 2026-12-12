"""A stand-in provider for development and tests: no keys, no network.

Its checkout is a small page on this server (``GET /api/billing/fake/checkout/<id>``)
with a Pay and a Decline button. Paying sends a made-up "paid" event through the same
path real webhooks take (``ymer.billing.service.apply_event``), so the rest of Ymer
cannot tell the difference. It is refused in production.
"""

import secrets
from datetime import UTC, datetime, timedelta
from typing import Any

from ymer import mail
from ymer.billing.base import Checkout, ProviderEvent, WebhookError
from ymer.config import Settings


class FakeProvider:
    name = "fake"
    label = "Test payments (fake)"
    test_mode = True

    def __init__(self, settings: Settings):
        self.settings = settings

    def create_checkout(
        self, request: Any, *, email: str, success_url: str, cancel_url: str, page_url: str
    ) -> Checkout:
        checkout_id = f"fake_cs_{secrets.token_hex(12)}"
        return Checkout(
            id=checkout_id,
            url=mail.absolute(self.settings, f"/api/billing/fake/checkout/{checkout_id}"),
        )

    def expire_checkout(self, checkout_id: str) -> None:
        return None

    def parse_webhook(self, body: bytes, headers: dict[str, str]) -> ProviderEvent:
        raise WebhookError("The fake provider sends no webhooks.")

    def manage_url(self, request: Any, *, return_url: str) -> str:
        return return_url

    def cancel_subscription(self, request: Any) -> tuple[datetime | None, bool]:
        return datetime.now(UTC), True

    def refund_aliases(self, event: ProviderEvent) -> list[str]:
        return []


def period_end(request: Any) -> datetime:
    days = 365 if request.interval == "year" else 30
    return datetime.now(UTC) + timedelta(days=days)
