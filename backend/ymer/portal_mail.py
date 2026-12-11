"""The customer portal's emails: what customers and the team hear, and when.

Customers hear when their request arrives (with their private link), when the team
takes it on or turns it down, when the team writes, when a brief is ready to sign off,
when a release is ready to try, when their app goes live, when the team asks for a
payment and when a payment arrives. Only the first email and
a link the team or the customer asks for again carry the private link: it is never
stored, so later emails point to the link they already have, or to the page that sends
a new one.

The team hears when a request comes in and whenever the customer writes, answers a
question, signs a brief off, accepts a release or asks for changes. Notices go to the
portal's team address when it has one, otherwise to the workspace's owners.

Everything here only queues mail (``ymer.mail``); with email off it does nothing.
"""

import logging
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from ymer import mail
from ymer.config import Settings
from ymer.models import (
    CustomerProject,
    CustomerStatus,
    IntakePortal,
    Page,
    Role,
    User,
    Workspace,
    WorkspaceMember,
)

log = logging.getLogger(__name__)

LOST_LINK_PATH = "/portal"


def _portal(session: Session, workspace_id: uuid.UUID) -> IntakePortal | None:
    return session.scalar(select(IntakePortal).where(IntakePortal.workspace_id == workspace_id))


def _names(session: Session, customer: CustomerProject) -> tuple[str, str]:
    """The project's title and the team's (workspace's) name."""
    page = session.get(Page, customer.factory_id)
    workspace = session.get(Workspace, customer.workspace_id)
    return (page.title if page else "your project"), (workspace.name if workspace else "The team")


def _clip(text: str, limit: int = 3000) -> str:
    text = text.strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


# --- to the customer -------------------------------------------------------------------


def _customer_body(
    settings: Settings, customer: CustomerProject, team: str, lines: list[str], link: str | None
) -> str:
    parts = [f"Hi {customer.name},", "", *lines, ""]
    if link:
        parts += [
            "Your project page:",
            link,
            "",
            "This link is private: anyone who has it can see your project and act on it, "
            "so keep it to yourself.",
        ]
    else:
        parts += [
            "Open your project page with the private link from our first email.",
            f"Lost it? Get a new one here: {mail.absolute(settings, LOST_LINK_PATH)}",
        ]
    parts += ["", f"{team}", "", f"You get these emails because you sent a request to {team}."]
    return "\n".join(parts) + "\n"


def notify_customer(
    session: Session,
    customer: CustomerProject,
    kind: str,
    *,
    secret: str | None = None,
    body: str = "",
    number: int | None = None,
    count: int = 0,
    url: str | None = None,
    settings: Settings | None = None,
) -> bool:
    """Queue the customer's email about ``kind``. Answers whether one was queued.

    ``secret`` is the private link's secret, for the emails that carry it (submitted,
    link); the others never have it."""
    settings = settings or mail.current_settings()
    if not mail.enabled(settings):
        return False
    portal = _portal(session, customer.workspace_id)
    if portal is not None and not portal.email_customers and kind != "link":
        # A link the team or the customer asked for is always sent: it is the only way
        # to get it, short of the team copying it by hand.
        return False
    title, team = _names(session, customer)
    link = mail.absolute(settings, f"/portal/{secret}") if secret else None
    if kind == "submitted":
        subject = f"We received your request: {title}"
        lines = [
            f"Thanks for sending “{title}” to {team}. We will read it and get back to you.",
            "",
            "On your project page you can follow the work, answer our questions, sign off "
            "the brief and try each release.",
        ]
    elif kind == "link":
        subject = f"Your link to {title}"
        lines = [
            f"Here is a new private link to your project “{title}” with {team}. "
            "Any earlier link no longer works."
        ]
    elif kind == "accepted":
        subject = f"{team} is taking on {title}"
        lines = [
            f"Good news: {team} is taking on “{title}”.",
            "",
            "Next we write a brief of what we will build. We will email you when it is "
            "ready for you to read and sign off.",
        ]
    elif kind == "declined":
        subject = f"About your request: {title}"
        lines = [f"Thank you for sending “{title}”. We are not able to take it on."]
        if body.strip():
            lines += ["", _clip(body)]
    elif kind == "message":
        subject = f"New message about {title}"
        lines = [
            f"{team} wrote about “{title}”:",
            "",
            _clip(body),
            "",
            "Reply on your project page.",
        ]
    elif kind == "brief":
        subject = f"Your brief is ready: {title}"
        lines = [f"We wrote a brief of what we will build for “{title}”."]
        if count:
            plural = "questions" if count != 1 else "question"
            lines += ["", f"We have {count} {plural} for you. Answer them on your project page."]
        lines += ["", "Read the brief and sign it off when it says what you want."]
    elif kind == "release":
        subject = f"Release {number} of {title} is ready to try"
        lines = [f"Release {number} of “{title}” is ready."]
        if body.strip():
            lines += ["", _clip(body, 2000)]
        lines += ["", "Try it, then accept it or tell us what to change."]
    elif kind == "payment_request":
        subject = f"Payment requested for {title}"
        lines = [
            f"{team} asks for a payment for “{title}”:",
            "",
            _clip(body, 500),
            "",
            "Pay securely online from your project page.",
        ]
    elif kind == "payment_received":
        subject = f"Payment received for {title}"
        lines = [
            f"Thank you. We received your payment for “{title}”:",
            "",
            _clip(body, 500),
            "",
            "Your project page shows this payment.",
        ]
    elif kind == "live":
        subject = f"{title} is live"
        lines = [f"“{title}” is live:", url or "", "", "Ask for changes at any time."]
    else:
        raise ValueError(f"Unknown customer email: {kind}")
    queued = mail.queue(
        session,
        to=customer.email,
        subject=subject,
        body=_customer_body(settings, customer, team, lines, link),
        kind=f"customer.{kind}",
        workspace_id=customer.workspace_id,
        reply_to=portal.team_email if portal else None,
        settings=settings,
    )
    return queued is not None


def notify_customer_safely(session: Session, customer: CustomerProject | None, kind: str, **kw):
    """For hooks outside the portal (briefs, releases, deploys): an email that cannot be
    queued never stops the work it is about."""
    if customer is None:
        return
    if customer.status not in (CustomerStatus.ACTIVE.value, CustomerStatus.CLOSED.value):
        return  # the customer does not see the factory's work until it is taken on
    try:
        with session.begin_nested():
            notify_customer(session, customer, kind, **kw)
    except Exception:  # noqa: BLE001
        log.exception("Could not queue the customer's %s email", kind)


# --- to the team -----------------------------------------------------------------------


def team_addresses(session: Session, workspace_id: uuid.UUID) -> list[str]:
    portal = _portal(session, workspace_id)
    if portal is not None and portal.team_email:
        return [portal.team_email]
    return list(
        session.scalars(
            select(User.email)
            .join(WorkspaceMember, WorkspaceMember.user_id == User.id)
            .where(WorkspaceMember.workspace_id == workspace_id, WorkspaceMember.role == Role.OWNER)
            .order_by(User.email)
        )
    )


def notify_team(
    session: Session,
    customer: CustomerProject,
    kind: str,
    *,
    body: str = "",
    number: int | None = None,
    settings: Settings | None = None,
) -> int:
    """Queue the team's notice that the customer did ``kind``. Answers how many."""
    settings = settings or mail.current_settings()
    if not mail.enabled(settings):
        return 0
    portal = _portal(session, customer.workspace_id)
    if portal is not None and not portal.email_team:
        return 0
    title, _team = _names(session, customer)
    who = f"{customer.name} ({customer.company})" if customer.company else customer.name
    if kind == "submitted":
        subject = f"New customer request: {title}"
        lines = [f"{who}, {customer.email}, sent in “{title}” through the customer portal."]
        if body.strip():
            lines += ["", _clip(body, 1500)]
        lines += ["", "Accept it to start, or decline it with a reason the customer reads."]
    elif kind == "message":
        subject = f"{customer.name} wrote about {title}"
        lines = [f"{who} wrote:", "", _clip(body)]
    elif kind == "answer":
        subject = f"{customer.name} answered a question on {title}"
        lines = [_clip(body)]
    elif kind == "signoff":
        subject = f"{customer.name} signed off the brief for {title}"
        lines = [f"{who} signed off the brief. You can approve it now."]
    elif kind == "release_accepted":
        subject = f"{customer.name} accepted release {number} of {title}"
        lines = [f"{who} accepted release {number}."]
        if body.strip():
            lines += ["", _clip(body)]
    elif kind == "changes_requested":
        subject = f"{customer.name} asked for changes to {title}"
        lines = [f"{who} asked for a change after release {number}:", "", _clip(body)]
    elif kind == "paid":
        subject = f"{customer.name} paid for {title}"
        lines = [f"{who} paid:", "", _clip(body, 500)]
    elif kind == "payment_failed":
        subject = f"A payment from {customer.name} failed"
        lines = [
            f"A subscription payment from {who} for “{title}” did not go through:",
            "",
            _clip(body, 500),
            "",
            "Whether the payment provider tries again, and whether it asks the customer for "
            "another card, depends on the provider account's settings. A declined card may "
            "need the customer to add a new one: check the payment in the provider's "
            "dashboard.",
        ]
    elif kind == "subscription_ended":
        subject = f"{customer.name}'s subscription ended"
        lines = [f"The subscription “{_clip(body, 200)}” of {who} for “{title}” has ended."]
    else:
        raise ValueError(f"Unknown team email: {kind}")
    page_link = mail.absolute(settings, f"/w/{customer.workspace_id}/p/{customer.factory_id}")
    text = "\n".join([*lines, "", f"Open the project: {page_link}", ""])
    count = 0
    for address in team_addresses(session, customer.workspace_id):
        if mail.queue(
            session,
            to=address,
            subject=subject,
            body=text,
            kind=f"team.{kind}",
            workspace_id=customer.workspace_id,
            settings=settings,
        ):
            count += 1
    return count
