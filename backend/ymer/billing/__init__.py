"""Billing: the team asks customers of the portal for money, and they pay online.

Two real payment providers sit behind one interface (``ymer.billing.base``):

- **Stripe** (``ymer.billing.stripe``): Stripe Checkout, the Stripe customer portal.
  The team's own Stripe account is the seller; tax is the team's business (or Stripe Tax).
- **Paddle** (``ymer.billing.paddle``): Paddle Billing as merchant of record, so Paddle
  works out, collects and pays sales tax and VAT, and invoices in its own name.

Both can be set up at once. A provider is *configured* when its keys are in the
environment; ``YMER_BILLING_PROVIDER`` picks the server's default, and a workspace owner
may pick another configured one for that workspace's new payment requests. Every
payment request remembers the provider that collects it, so switching later never
strands a running subscription.
"""

from ymer.billing.base import BillingError, PaymentProvider, WebhookError
from ymer.config import Settings

PROVIDER_NAMES = ("stripe", "paddle", "fake")
LABELS = {"stripe": "Stripe", "paddle": "Paddle", "fake": "Test payments (fake)"}


def _has_keys(name: str, settings: Settings) -> bool:
    if name == "stripe":
        return bool(settings.stripe_secret_key and settings.stripe_webhook_secret)
    if name == "paddle":
        return bool(
            settings.paddle_api_key
            and settings.paddle_webhook_secret
            and settings.paddle_client_token
        )
    if name == "fake":
        return settings.billing_provider == "fake" and settings.env != "production"
    return False


def available(settings: Settings) -> list[str]:
    """Providers whose keys are set. Payments already asked for keep working through
    them (webhooks, checkout, managing and stopping subscriptions) even with
    ``YMER_BILLING_PROVIDER=off``, which only stops new payment requests."""
    return [name for name in PROVIDER_NAMES if _has_keys(name, settings)]


def configured(settings: Settings) -> list[str]:
    """Providers new payment requests may use, in order of preference."""
    if settings.billing_provider == "off":
        return []
    return available(settings)


def default_provider(settings: Settings) -> str | None:
    names = configured(settings)
    if settings.billing_provider in ("stripe", "paddle", "fake"):
        return settings.billing_provider if settings.billing_provider in names else None
    return names[0] if names else None


def get_provider(name: str, settings: Settings) -> PaymentProvider:
    """The provider called ``name``; BillingError when it is not set up here."""
    if name not in available(settings):
        raise BillingError(f"{LABELS.get(name, name)} is not set up on this server.")
    if name == "stripe":
        from ymer.billing.stripe import StripeProvider

        return StripeProvider(settings)
    if name == "paddle":
        from ymer.billing.paddle import PaddleProvider

        return PaddleProvider(settings)
    from ymer.billing.fake import FakeProvider

    return FakeProvider(settings)


def describe(settings: Settings) -> list[dict]:
    """The configured providers, for settings pages (never a key)."""
    out = []
    for name in configured(settings):
        if name == "stripe":
            test = (settings.stripe_secret_key or "").startswith(("sk_test_", "rk_test_"))
        elif name == "paddle":
            test = settings.paddle_environment == "sandbox"
        else:
            test = True
        out.append({"name": name, "label": LABELS[name], "test_mode": test})
    return out


def problem(settings: Settings) -> str | None:
    """Why the configured default provider is missing, for `flask billing-check`."""
    wanted = settings.billing_provider
    if wanted in ("stripe", "paddle", "fake") and wanted not in configured(settings):
        if wanted == "fake":
            return "YMER_BILLING_PROVIDER=fake is refused in production."
        if wanted == "stripe":
            return (
                "YMER_BILLING_PROVIDER=stripe needs YMER_STRIPE_SECRET_KEY and "
                "YMER_STRIPE_WEBHOOK_SECRET."
            )
        return (
            "YMER_BILLING_PROVIDER=paddle needs YMER_PADDLE_API_KEY, "
            "YMER_PADDLE_WEBHOOK_SECRET and YMER_PADDLE_CLIENT_TOKEN."
        )
    return None


__all__ = [
    "BillingError",
    "LABELS",
    "PaymentProvider",
    "WebhookError",
    "available",
    "configured",
    "default_provider",
    "describe",
    "get_provider",
    "problem",
]
