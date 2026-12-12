"""The customer portal's rules: links, the customer's view of a factory, and intake.

A customer is not a Ymer user. They reach their project with a private link whose
secret is a random 32-byte token; only its SHA-256 is stored, so a leaked database does
not give the links away, and the team can replace or turn off a link at any time.

What a customer sees is deliberately narrower than what a viewer of the factory sees:
the status in plain words, the brief's text, the questions, the conversation with the
team and the releases. Never the workspace's other pages, the architecture, the build
log or the code itself, other than through a release they are offered.
"""

import hashlib
import secrets
import uuid
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from ymer.content import outline
from ymer.factory.document import Block, bullets, document_state, heading, paragraph
from ymer.factory.releases import preview_fields, release_requests
from ymer.models import (
    CustomerEvent,
    CustomerEventKind,
    CustomerProject,
    CustomerStatus,
    DocumentContent,
    FactoryProject,
    FactoryQuestion,
    FactoryRelease,
    FactoryStage,
    Page,
    PageType,
    QuestionStatus,
    User,
    Workspace,
)

TOKEN_BYTES = 32
TOKEN_LENGTH = 43  # token_urlsafe(32)
FOLDER_TITLE = "Customer requests"
PLATFORMS = ("web", "android", "ios", "windows", "macos", "linux", "api", "cli", "other")
PLATFORM_NAMES = {
    "web": "Web app",
    "android": "Android",
    "ios": "iPhone and iPad",
    "windows": "Windows",
    "macos": "Mac",
    "linux": "Linux",
    "api": "API or backend service",
    "cli": "Command line tool",
    "other": "Something else",
}

# The customer's steps, in order. Each maps from the factory's stage (see ``stage_of``).
STEPS = (
    ("received", "Received"),
    ("brief", "Brief"),
    ("design", "Design"),
    ("build", "Build"),
    ("review", "Your review"),
    ("delivered", "Delivered"),
)


def new_token() -> str:
    return secrets.token_urlsafe(TOKEN_BYTES)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def looks_like_token(token: str) -> bool:
    return len(token) == TOKEN_LENGTH and all(c.isalnum() or c in "-_" for c in token)


def issue_link(customer: CustomerProject) -> str:
    """Give the project a new private link; the old one stops working. Returns the secret,
    which is never stored and so can only be shown now."""
    token = new_token()
    customer.access_hash = token_hash(token)
    customer.access_issued_at = datetime.now(UTC)
    return token


def portal_path(token: str) -> str:
    return f"/portal/{token}"


def find_customer(session: Session, token: str) -> CustomerProject | None:
    if not looks_like_token(token):
        return None
    return session.scalar(
        select(CustomerProject).where(CustomerProject.access_hash == token_hash(token))
    )


def customer_of(session: Session, factory_id: uuid.UUID) -> CustomerProject | None:
    return session.scalar(select(CustomerProject).where(CustomerProject.factory_id == factory_id))


def add_event(
    session: Session,
    customer: CustomerProject,
    kind: CustomerEventKind,
    *,
    author: str,
    user_id: uuid.UUID | None = None,
    body: str = "",
    release_number: int | None = None,
) -> CustomerEvent:
    event = CustomerEvent(
        project_id=customer.id,
        kind=kind.value,
        author=author,
        user_id=user_id,
        body=body,
        release_number=release_number,
        created_at=datetime.now(UTC),
    )
    session.add(event)
    session.flush()
    return event


def events_of(session: Session, customer: CustomerProject) -> list[CustomerEvent]:
    return list(
        session.scalars(
            select(CustomerEvent)
            .where(CustomerEvent.project_id == customer.id)
            .order_by(CustomerEvent.created_at, CustomerEvent.id)
        )
    )


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def event_json(session: Session, event: CustomerEvent, *, for_team: bool) -> dict:
    who = None
    if event.author == "team":
        user = session.get(User, event.user_id) if event.user_id else None
        # The customer sees the member's name, never their email or id.
        who = user.display_name if user else "The team"
    out = {
        "id": str(event.id),
        "kind": event.kind,
        "author": event.author,
        "name": who,
        "body": event.body,
        "release": event.release_number,
        "at": _iso(event.created_at),
    }
    if for_team and event.user_id:
        out["user_id"] = str(event.user_id)
    return out


# --- the customer's view ------------------------------------------------------------------


def brief_signed(customer: CustomerProject, project: FactoryProject) -> bool:
    return (
        customer.signed_brief_page_id is not None
        and customer.signed_brief_page_id == project.brief_page_id
    )


def release_decisions(session: Session, customer: CustomerProject) -> dict[int, str]:
    """Each release number's latest decision by the customer: accepted or changes."""
    out: dict[int, str] = {}
    for e in events_of(session, customer):
        if e.release_number is None:
            continue
        if e.kind == CustomerEventKind.RELEASE_ACCEPTED.value:
            out[e.release_number] = "accepted"
        elif e.kind == CustomerEventKind.CHANGES_REQUESTED.value:
            out[e.release_number] = "changes"
    return out


def releases_of(session: Session, project: FactoryProject) -> list[FactoryRelease]:
    return list(
        session.scalars(
            select(FactoryRelease)
            .where(FactoryRelease.factory_id == project.page_id)
            .order_by(FactoryRelease.number.desc())
        )
    )


def open_questions(session: Session, project: FactoryProject) -> int:
    return sum(
        q.status == QuestionStatus.OPEN.value
        for q in session.scalars(
            select(FactoryQuestion).where(FactoryQuestion.factory_id == project.page_id)
        )
    )


def stage_of(session: Session, customer: CustomerProject, project: FactoryProject) -> str:
    """Where the project is, in the customer's words (a key of ``STEPS``, or declined)."""
    if customer.status == CustomerStatus.DECLINED.value:
        return "declined"
    if customer.status == CustomerStatus.NEW.value:
        return "received"
    stage = project.stage
    if stage in (FactoryStage.SOURCES.value, FactoryStage.BRIEF.value):
        return "brief" if project.brief_page_id else "received"
    if stage in (FactoryStage.APPROVED.value, FactoryStage.ARCHITECTURE.value):
        return "design"
    if stage in (FactoryStage.PLANNED.value, FactoryStage.BUILT.value):
        # Planned again after a release: building the requested changes.
        return "build"
    releases = releases_of(session, project)
    if releases and release_decisions(session, customer).get(releases[0].number) == "accepted":
        return "delivered"
    return "review"


STATUS_TEXT = {
    "received": "We have your request and will get back to you soon.",
    "brief": "We wrote a brief of what we will build. Read it, answer any questions, "
    "and sign it off when it says what you want.",
    "design": "The brief is approved. We are designing how the app will be built.",
    "build": "Your app is being built and tested.",
    "review": "A release is ready. Try it and accept it, or tell us what to change.",
    "delivered": "You accepted the latest release. Ask for changes at any time.",
    "declined": "We are not able to take this request on.",
}


def brief_text(session: Session, project: FactoryProject) -> str | None:
    if project.brief_page_id is None:
        return None
    stored = session.get(DocumentContent, project.brief_page_id)
    text = outline(stored.state if stored else None, PageType.DOCUMENT)
    # The brief ends with links to the workspace pages it was written from; those are
    # the team's pages, not the customer's, so the section stays out of their view.
    lines = text.splitlines()
    if "## Sources" in lines:
        lines = lines[: lines.index("## Sources")]
    return "\n".join(lines).strip()


def spec_text(session: Session, customer: CustomerProject) -> str | None:
    if customer.spec_page_id is None:
        return None
    stored = session.get(DocumentContent, customer.spec_page_id)
    return outline(stored.state if stored else None, PageType.DOCUMENT)


def _question_json(q: FactoryQuestion) -> dict:
    return {
        "id": str(q.id),
        "question": q.question,
        "reason": q.reason,
        "status": q.status,
        "answer": q.answer if q.status == QuestionStatus.ANSWERED.value else None,
    }


def _live(session: Session, project: FactoryProject) -> dict | None:
    """The deployed app, as the customer sees it: where it is live, and which release; or
    a deploy going on (``ymer.factory.deploy``)."""
    from ymer.factory.deploy import in_progress, live_deployment

    live = live_deployment(session, project.page_id)
    going = in_progress(session, project.page_id)
    if live is None and going is None:
        return None

    def number(row) -> int | None:
        rel = session.get(FactoryRelease, row.release_id) if row else None
        return rel.number if rel else None

    return {
        "url": live.url if live else None,
        "release_number": number(live),
        "live_at": _iso(live.live_at) if live else None,
        # A demo server (no app containers) records deploys but runs nothing.
        "simulated": bool(live and live.simulated),
        "deploying_release": number(going),
    }


def _payments(session: Session, customer: CustomerProject, taken_on: bool) -> dict:
    """The customer's payment requests (``ymer.billing``), and whether delivery waits:
    for a payment, or (when no payment of theirs can open it) for the team alone."""
    from ymer.billing import service

    if not taken_on:
        return {
            "payments": [],
            "delivery_waits_for_payment": False,
            "delivery_waits_for_team": False,
        }
    hold = service.delivery_hold(session, customer.id)
    return {
        "payments": service.customer_payments(session, customer, for_team=False),
        "delivery_waits_for_payment": hold is not None,
        "delivery_waits_for_team": hold == "team",
    }


def customer_view(
    session: Session, customer: CustomerProject, page: Page, project: FactoryProject
) -> dict:
    """Everything the portal page shows the customer."""
    stage = stage_of(session, customer, project)
    taken_on = customer.status in (CustomerStatus.ACTIVE.value, CustomerStatus.CLOSED.value)
    brief_open = project.stage in (FactoryStage.SOURCES.value, FactoryStage.BRIEF.value)
    questions = (
        list(
            session.scalars(
                select(FactoryQuestion)
                .where(
                    FactoryQuestion.factory_id == project.page_id,
                    FactoryQuestion.status != QuestionStatus.DISMISSED.value,
                )
                .order_by(FactoryQuestion.position, FactoryQuestion.created_at)
            )
        )
        if taken_on
        else []
    )
    decisions = release_decisions(session, customer)
    releases = []
    if taken_on:
        for rel in releases_of(session, project):
            releases.append(
                {
                    "number": rel.number,
                    "notes": rel.notes,
                    "created_at": _iso(rel.created_at),
                    **preview_fields(rel),
                    "requests": [
                        {"number": c.number, "title": c.title}
                        for c in release_requests(session, rel)
                    ],
                    "decision": decisions.get(rel.number),
                }
            )
    has_brief = taken_on and project.brief_page_id is not None
    signed = brief_signed(customer, project)
    open_count = sum(q.status == QuestionStatus.OPEN.value for q in questions)
    workspace = session.get(Workspace, customer.workspace_id)
    return {
        "title": page.title,
        "team": workspace.name if workspace else "",
        "name": customer.name,
        "company": customer.company,
        "status": customer.status,
        "stage": stage,
        "stage_text": STATUS_TEXT[stage],
        "steps": [{"key": k, "label": label} for k, label in STEPS],
        "decline_reason": customer.decline_reason,
        "request": spec_text(session, customer),
        "brief": brief_text(session, project) if has_brief else None,
        "brief_signed": signed,
        "signed_at": _iso(customer.signed_at) if signed else None,
        "can_answer": has_brief and brief_open,
        "can_sign": has_brief and brief_open and not signed and open_count == 0,
        "questions": [_question_json(q) for q in questions],
        "releases": releases,
        "can_request_changes": taken_on and bool(releases),
        "live": _live(session, project) if taken_on else None,
        **_payments(session, customer, taken_on),
        "events": [event_json(session, e, for_team=False) for e in events_of(session, customer)],
        "submitted_at": _iso(customer.created_at),
    }


def team_json(session: Session, customer: CustomerProject, project: FactoryProject) -> dict:
    """The customer side of a factory, as its team sees it."""
    return {
        "id": str(customer.id),
        "name": customer.name,
        "email": customer.email,
        "company": customer.company,
        "status": customer.status,
        "stage": stage_of(session, customer, project),
        "decline_reason": customer.decline_reason,
        "require_signoff": customer.require_signoff,
        "brief_signed": brief_signed(customer, project),
        "signed_at": _iso(customer.signed_at),
        "link_active": customer.access_hash is not None,
        "link_issued_at": _iso(customer.access_issued_at),
        "last_seen_at": _iso(customer.last_seen_at),
        "submitted_at": _iso(customer.created_at),
        "events": [event_json(session, e, for_team=True) for e in events_of(session, customer)],
    }


# --- intake --------------------------------------------------------------------------------


def spec_blocks(
    *,
    name: str,
    company: str | None,
    idea: str,
    goals: str,
    audience: str,
    platforms: list[str],
    timeline: str,
    budget: str,
    when: datetime,
) -> list[Block]:
    """The spec page an idea becomes: the factory's source, in the customer's words."""

    def paragraphs(text: str) -> list[Block]:
        return [paragraph(p.strip()) for p in text.split("\n\n") if p.strip()]

    who = f"{name} ({company})" if company else name
    blocks: list[Block] = [
        paragraph(f"Sent in by {who} through the customer portal on {when:%Y-%m-%d}."),
        heading("The idea"),
        *paragraphs(idea),
    ]
    if goals.strip():
        blocks += [heading("What it should achieve"), *paragraphs(goals)]
    if audience.strip():
        blocks += [heading("Who will use it"), *paragraphs(audience)]
    if platforms:
        blocks += [heading("Where it should run"), bullets([PLATFORM_NAMES[p] for p in platforms])]
    if timeline.strip():
        blocks += [heading("Timeline"), *paragraphs(timeline)]
    if budget.strip():
        blocks += [heading("Budget"), *paragraphs(budget)]
    return blocks


def spec_state(**kwargs) -> bytes:
    return document_state(spec_blocks(**kwargs))
