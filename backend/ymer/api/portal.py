"""The customer portal: an intake form for outside customers, and their project page.

For the workspace (signed in):

- ``GET  /api/workspaces/<ws>/intake-portal``          the portal's settings (owners) and the
                                                         customer projects the caller can see
- ``PUT  /api/workspaces/<ws>/intake-portal``          {enabled?, title?, intro?} (owners)
- ``POST /api/workspaces/<ws>/intake-portal/rotate``   a new form link; the old one stops (owners)

For one factory that came in through the portal, under
``/api/workspaces/<ws>/factories/<factory page id>/customer``:

- ``GET    ``             the customer, their status and the conversation (viewer)
- ``PATCH  ``             {require_signoff}: whether approving the brief waits for them (editor)
- ``POST   /accept``      take the request on; the customer then follows the factory (editor)
- ``POST   /decline``     {reason}: turn it down, with a reason the customer reads (editor)
- ``POST   /close``       mark it finished; the customer can still read it (editor)
- ``POST   /messages``    {body}: write to the customer (commenter)
- ``POST   /link``        {email?}: a new private link for the customer, shown once and
                         emailed to them when email is on (editor)
- ``DELETE /link``        turn the customer's link off (editor)

Public, with no Ymer account (the link is the credential):

- ``GET  /api/intake/<form token>``                     the form's title and intro
- ``POST /api/intake/<form token>``                     send in an idea; answers the private link
- ``POST /api/portal/lost-link``                        {email}: email new links to the
                                                         projects sent in from that address
- ``GET  /api/portal/<secret>``                         the customer's project
- ``POST /api/portal/<secret>/messages``                {body}
- ``POST /api/portal/<secret>/questions/<id>``          {answer}
- ``POST /api/portal/<secret>/signoff``                 sign the current brief off
- ``POST /api/portal/<secret>/releases/<n>/accept``     {comment?}
- ``POST /api/portal/<secret>/releases/<n>/changes``    {title, detail?}: a change request
- ``POST /api/portal/<secret>/releases/<n>/preview``    a short-lived preview link (web apps)
- ``GET  /api/portal/<secret>/releases/<n>/download``   the release as a zip

The public routes send no cookies' worth of trust: a signed-in member's session is
ignored there, nothing is cached, and the secret never reaches logs through a referrer.
They are rate limited per address and per link.

When the server can send email (``ymer.mail``), customers and the team are told about
each step by email (``ymer.portal_mail``); without it, links are passed on by hand.
"""

import re
import uuid
from datetime import UTC, datetime

from flask import Blueprint, Response, current_app, jsonify
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from werkzeug.exceptions import BadRequest, Conflict, NotFound, UnprocessableEntity

from ymer import audit, mail, ratelimit
from ymer.ai.indexing import mark_dirty
from ymer.api.factory import _factory, ensure_project
from ymer.api.validation import parse_body
from ymer.api.workspaces import scope_for
from ymer.app import settings_for
from ymer.auth import current_user, login_required
from ymer.content import index_document
from ymer.db import db_session
from ymer.documents import save_state
from ymer.factory.changes import next_number
from ymer.factory.package import slug, zip_bytes
from ymer.models import (
    ChangeOrigin,
    ChangeStatus,
    CustomerEventKind,
    CustomerProject,
    CustomerStatus,
    FactoryChange,
    FactoryProject,
    FactoryQuestion,
    FactoryRelease,
    FactorySource,
    FactoryStage,
    IntakePortal,
    Page,
    PageType,
    QuestionStatus,
    Role,
    Workspace,
)
from ymer.permissions import WorkspaceScope
from ymer.portal import (
    FOLDER_TITLE,
    PLATFORMS,
    add_event,
    brief_signed,
    customer_of,
    customer_view,
    find_customer,
    issue_link,
    new_token,
    open_questions,
    portal_path,
    spec_state,
    team_json,
    token_hash,
)
from ymer.portal_mail import notify_customer, notify_team

portal_admin_bp = Blueprint("intake_portal", __name__, url_prefix="/workspaces/<uuid:workspace_id>")
customer_bp = Blueprint(
    "factory_customer",
    __name__,
    url_prefix="/workspaces/<uuid:workspace_id>/factories/<uuid:page_id>/customer",
)
public_bp = Blueprint("customer_portal", __name__)

MAX_OPEN_CUSTOMER_CHANGES = 10
EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _no_cache(body: dict, status: int = 200):
    response = jsonify(body)
    response.status_code = status
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Robots-Tag"] = "noindex, nofollow"
    return response


def _limits():
    return settings_for(current_app)


# --- the workspace's portal ---------------------------------------------------------------


def _portal(workspace_id: uuid.UUID) -> IntakePortal | None:
    return db_session.scalar(select(IntakePortal).where(IntakePortal.workspace_id == workspace_id))


def portal_json(portal: IntakePortal | None) -> dict | None:
    if portal is None:
        return None
    return {
        "enabled": portal.enabled,
        "title": portal.title,
        "intro": portal.intro,
        "email_customers": portal.email_customers,
        "email_team": portal.email_team,
        "team_email": portal.team_email,
        "path": f"/intake/{portal.token}",
        "folder_page_id": str(portal.folder_page_id) if portal.folder_page_id else None,
    }


def _projects_json(scope: WorkspaceScope) -> list[dict]:
    rows = db_session.execute(
        select(CustomerProject, Page, FactoryProject)
        .join(Page, Page.id == CustomerProject.factory_id)
        .join(FactoryProject, FactoryProject.page_id == CustomerProject.factory_id)
        .where(CustomerProject.workspace_id == scope.workspace.id)
        .order_by(CustomerProject.created_at.desc())
    ).all()
    out = []
    for customer, page, project in rows:
        if scope.page_role(page) is None:
            continue
        data = team_json(db_session, customer, project)
        data.pop("events")
        data["page_id"] = str(page.id)
        data["title"] = page.title
        out.append(data)
    return out


@portal_admin_bp.get("/intake-portal")
@login_required
def get_portal(workspace_id: uuid.UUID):
    scope = scope_for(workspace_id)
    scope.require_workspace_role(Role.VIEWER)
    portal = _portal(workspace_id) if scope.is_owner else None
    return _no_cache(
        {
            "portal": portal_json(portal),
            "can_edit": scope.is_owner,
            # Whether this server sends email at all (YMER_SMTP_HOST and YMER_SMTP_FROM).
            "email": mail.enabled(_limits()),
            "projects": _projects_json(scope),
        }
    )


class PortalBody(BaseModel):
    enabled: bool | None = None
    title: str | None = Field(default=None, min_length=1, max_length=200)
    intro: str | None = Field(default=None, max_length=4000)
    email_customers: bool | None = None
    email_team: bool | None = None
    # "" clears it: notices then go to the workspace's owners.
    team_email: str | None = Field(default=None, max_length=320)

    @field_validator("team_email")
    @classmethod
    def _team_email(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip().lower()
        if value and not EMAIL.match(value):
            raise ValueError("Enter a valid email address.")
        return value


@portal_admin_bp.put("/intake-portal")
@login_required
def update_portal(workspace_id: uuid.UUID):
    scope = scope_for(workspace_id)
    scope.require_workspace_role(Role.OWNER)
    body = parse_body(PortalBody)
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
    if body.title is not None:
        title = " ".join(body.title.split())
        if not title:
            raise BadRequest("Give the form a title.")
        portal.title = title
    if body.intro is not None:
        portal.intro = body.intro.strip()
    if body.email_customers is not None:
        portal.email_customers = body.email_customers
    if body.email_team is not None:
        portal.email_team = body.email_team
    if body.team_email is not None:
        portal.team_email = body.team_email or None
    if body.enabled is not None and body.enabled != portal.enabled:
        portal.enabled = body.enabled
        # Pages and builds for new requests are attributed to whoever last turned it on.
        if body.enabled:
            portal.created_by_id = current_user().id
        audit.record(
            "portal.enable" if body.enabled else "portal.disable",
            actor=current_user(),
            workspace_id=workspace_id,
        )
    db_session.flush()
    data = portal_json(portal)
    db_session.commit()
    return _no_cache({"portal": data})


@portal_admin_bp.post("/intake-portal/rotate")
@login_required
def rotate_portal(workspace_id: uuid.UUID):
    scope = scope_for(workspace_id)
    scope.require_workspace_role(Role.OWNER)
    portal = _portal(workspace_id)
    if portal is None:
        raise NotFound("Set up the portal first.")
    portal.token = new_token()
    audit.record("portal.rotate", actor=current_user(), workspace_id=workspace_id)
    data = portal_json(portal)
    db_session.commit()
    return _no_cache({"portal": data})


# --- one customer project, for the team ---------------------------------------------------


def _customer(workspace_id: uuid.UUID, page_id: uuid.UUID, minimum: Role):
    scope = scope_for(workspace_id)
    page, project = _factory(scope, page_id, minimum)
    customer = customer_of(db_session, project.page_id)
    if customer is None:
        raise NotFound("This factory did not come in through the customer portal.")
    return scope, page, project, customer


def _team_answer(customer: CustomerProject, project: FactoryProject, **extra):
    data = team_json(db_session, customer, project)
    db_session.commit()
    return _no_cache({"customer": data, **extra})


@customer_bp.get("")
@login_required
def get_customer(workspace_id: uuid.UUID, page_id: uuid.UUID):
    _scope, _page, project, customer = _customer(workspace_id, page_id, Role.VIEWER)
    return _team_answer(customer, project)


class CustomerSettingsBody(BaseModel):
    require_signoff: bool


@customer_bp.patch("")
@login_required
def update_customer(workspace_id: uuid.UUID, page_id: uuid.UUID):
    _scope, _page, project, customer = _customer(workspace_id, page_id, Role.EDITOR)
    customer.require_signoff = parse_body(CustomerSettingsBody).require_signoff
    return _team_answer(customer, project)


def _set_status(
    workspace_id: uuid.UUID,
    page_id: uuid.UUID,
    status: CustomerStatus,
    kind: CustomerEventKind | None,
    body: str = "",
):
    _scope, page, project, customer = _customer(workspace_id, page_id, Role.EDITOR)
    if customer.status == status.value:
        raise Conflict(f"This request is already {status.value}.")
    customer.status = status.value
    customer.decline_reason = body if status is CustomerStatus.DECLINED else None
    if kind is not None:
        add_event(db_session, customer, kind, author="team", user_id=current_user().id, body=body)
        notify_customer(db_session, customer, kind.value, body=body)
    audit.record(
        f"customer.{status.value}",
        actor=current_user(),
        workspace_id=workspace_id,
        target=("page", page.id),
    )
    return _team_answer(customer, project)


@customer_bp.post("/accept")
@login_required
def accept(workspace_id: uuid.UUID, page_id: uuid.UUID):
    return _set_status(workspace_id, page_id, CustomerStatus.ACTIVE, CustomerEventKind.ACCEPTED)


class DeclineBody(BaseModel):
    reason: str = Field(min_length=1, max_length=4000)


@customer_bp.post("/decline")
@login_required
def decline(workspace_id: uuid.UUID, page_id: uuid.UUID):
    reason = parse_body(DeclineBody).reason.strip()
    if not reason:
        raise BadRequest("Tell the customer why.")
    return _set_status(
        workspace_id, page_id, CustomerStatus.DECLINED, CustomerEventKind.DECLINED, reason
    )


@customer_bp.post("/close")
@login_required
def close(workspace_id: uuid.UUID, page_id: uuid.UUID):
    return _set_status(workspace_id, page_id, CustomerStatus.CLOSED, None)


class MessageBody(BaseModel):
    body: str = Field(min_length=1, max_length=4000)


@customer_bp.post("/messages")
@login_required
def team_message(workspace_id: uuid.UUID, page_id: uuid.UUID):
    _scope, _page, project, customer = _customer(workspace_id, page_id, Role.COMMENTER)
    text = parse_body(MessageBody).body.strip()
    if not text:
        raise BadRequest("Write a message first.")
    add_event(
        db_session,
        customer,
        CustomerEventKind.MESSAGE,
        author="team",
        user_id=current_user().id,
        body=text,
    )
    notify_customer(db_session, customer, "message", body=text)
    return _team_answer(customer, project)


class LinkBody(BaseModel):
    # Email the new link to the customer (when the server sends email).
    email: bool = True


@customer_bp.post("/link")
@login_required
def new_link(workspace_id: uuid.UUID, page_id: uuid.UUID):
    _scope, page, project, customer = _customer(workspace_id, page_id, Role.EDITOR)
    send = parse_body(LinkBody).email
    token = issue_link(customer)
    emailed = send and notify_customer(db_session, customer, "link", secret=token)
    audit.record(
        "customer.link",
        actor=current_user(),
        workspace_id=workspace_id,
        target=("page", page.id),
        details={"emailed": emailed},
    )
    return _team_answer(customer, project, path=portal_path(token), emailed=emailed)


@customer_bp.delete("/link")
@login_required
def revoke_link(workspace_id: uuid.UUID, page_id: uuid.UUID):
    _scope, page, project, customer = _customer(workspace_id, page_id, Role.EDITOR)
    customer.access_hash = None
    audit.record(
        "customer.unlink",
        actor=current_user(),
        workspace_id=workspace_id,
        target=("page", page.id),
    )
    return _team_answer(customer, project)


def require_signoff(project: FactoryProject) -> None:
    """Approving the brief waits for the customer, when they must sign it off first."""
    customer = customer_of(db_session, project.page_id)
    if customer is None or not customer.require_signoff:
        return
    if customer.status != CustomerStatus.ACTIVE.value:
        raise Conflict("Accept the customer's request before approving its brief.")
    if not brief_signed(customer, project):
        raise Conflict(
            "The customer has not signed off this brief yet. Wait for them, or turn off "
            "“Wait for the customer's sign-off” in the Customer section."
        )


def require_payment(project: FactoryProject) -> None:
    """Approving the brief waits for payments the team said it waits for (a deposit)."""
    from ymer.billing.service import gate_problem

    customer = customer_of(db_session, project.page_id)
    if customer is None:
        return
    problem = gate_problem(db_session, customer.id, "approve")
    if problem:
        raise Conflict(problem)


# --- the public intake form -----------------------------------------------------------------


def _open_portal(token: str) -> IntakePortal:
    if not (20 <= len(token) <= 64):
        raise NotFound("This form is not available.")
    portal = db_session.scalar(select(IntakePortal).where(IntakePortal.token == token))
    if portal is None or not portal.enabled:
        raise NotFound("This form is not available.")
    return portal


@public_bp.get("/intake/<token>")
def intake_form(token: str):
    portal = _open_portal(token)
    workspace = db_session.get(Workspace, portal.workspace_id)
    return _no_cache(
        {
            "title": portal.title,
            "intro": portal.intro,
            "team": workspace.name if workspace else "",
            "platforms": list(PLATFORMS),
            # Whether the customer's private link will also arrive by email.
            "emails": mail.enabled(_limits()) and portal.email_customers,
        }
    )


class IntakeBody(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    email: str = Field(min_length=3, max_length=320)
    company: str = Field(default="", max_length=200)
    title: str = Field(min_length=1, max_length=200)
    idea: str = Field(min_length=20, max_length=20_000)
    goals: str = Field(default="", max_length=4000)
    audience: str = Field(default="", max_length=4000)
    platforms: list[str] = Field(default_factory=list, max_length=len(PLATFORMS))
    timeline: str = Field(default="", max_length=500)
    budget: str = Field(default="", max_length=500)
    # A field people never see; bots that fill every field give themselves away.
    website: str = Field(default="", max_length=500)

    @field_validator("email")
    @classmethod
    def _email(cls, value: str) -> str:
        value = value.strip().lower()
        if not EMAIL.match(value):
            raise ValueError("Enter a valid email address.")
        return value

    @field_validator("platforms")
    @classmethod
    def _platforms(cls, value: list[str]) -> list[str]:
        unknown = [p for p in value if p not in PLATFORMS]
        if unknown:
            raise ValueError(f"Unknown platform: {unknown[0]}")
        return list(dict.fromkeys(value))


def _folder(portal: IntakePortal) -> Page:
    folder = db_session.get(Page, portal.folder_page_id) if portal.folder_page_id else None
    if folder is None or folder.workspace_id != portal.workspace_id:
        folder = Page(
            workspace_id=portal.workspace_id,
            type=PageType.DOCUMENT,
            title=FOLDER_TITLE,
            created_by_id=portal.created_by_id,
        )
        db_session.add(folder)
        db_session.flush()
        portal.folder_page_id = folder.id
    return folder


@public_bp.post("/intake/<token>")
def submit(token: str):
    limits = _limits()
    ratelimit.hit(
        "intake",
        ratelimit.client_ip(),
        limits.rate_limit_intake,
        3600,
        "Too many requests from here. Try again in an hour.",
    )
    portal = _open_portal(token)
    ratelimit.hit(
        "intake-portal",
        str(portal.id),
        limits.rate_limit_intake_daily,
        86400,
        "This form has had too many requests today. Try again tomorrow.",
    )
    body = parse_body(IntakeBody)
    name, title = " ".join(body.name.split()), " ".join(body.title.split())
    company = " ".join(body.company.split()) or None
    if not name or not title or len(body.idea.strip()) < 20:
        raise UnprocessableEntity("Fill in your name, a title and a few sentences about the idea.")
    if body.website.strip():
        # Answer like a success so the bot learns nothing, but keep nothing.
        return _no_cache({"path": None}, 201)

    now = datetime.now(UTC)
    owner = portal.created_by_id
    folder = _folder(portal)
    position = len(db_session.scalars(select(Page.id).where(Page.parent_id == folder.id)).all())
    factory = Page(
        workspace_id=portal.workspace_id,
        parent_id=folder.id,
        type=PageType.FACTORY,
        title=title,
        position=position,
        created_by_id=owner,
    )
    db_session.add(factory)
    db_session.flush()
    project = ensure_project(factory)
    spec = Page(
        workspace_id=portal.workspace_id,
        parent_id=factory.id,
        type=PageType.DOCUMENT,
        title=f"Request from {name}"[:500],
        position=0,
        created_by_id=owner,
    )
    db_session.add(spec)
    db_session.flush()
    state = spec_state(
        name=name,
        company=company,
        idea=body.idea.strip(),
        goals=body.goals,
        audience=body.audience,
        platforms=body.platforms,
        timeline=body.timeline,
        budget=body.budget,
        when=now,
    )
    save_state(db_session, spec.id, state, user_id=owner, version_interval=limits.version_interval)
    index_document(db_session, spec, state)
    db_session.add(FactorySource(factory_id=project.page_id, page_id=spec.id, added_by_id=owner))
    mark_dirty(db_session, [folder.id, factory.id, spec.id])

    customer = CustomerProject(
        workspace_id=portal.workspace_id,
        factory_id=project.page_id,
        spec_page_id=spec.id,
        name=name,
        email=body.email,
        company=company,
        status=CustomerStatus.NEW.value,
    )
    db_session.add(customer)
    db_session.flush()
    secret = issue_link(customer)
    add_event(db_session, customer, CustomerEventKind.SUBMITTED, author="customer")
    notify_customer(db_session, customer, "submitted", secret=secret)
    notify_team(db_session, customer, "submitted", body=body.idea)
    audit.record(
        "customer.submit",
        workspace_id=portal.workspace_id,
        target=("page", factory.id),
        details={"title": title},
    )
    db_session.commit()
    return _no_cache({"path": portal_path(secret)}, 201)


# --- a lost link ----------------------------------------------------------------------------


class LostLinkBody(BaseModel):
    email: str = Field(min_length=3, max_length=320)

    @field_validator("email")
    @classmethod
    def _email(cls, value: str) -> str:
        value = value.strip().lower()
        if not EMAIL.match(value):
            raise ValueError("Enter a valid email address.")
        return value


MAX_LOST_LINKS = 10


@public_bp.post("/portal/lost-link")
def lost_link():
    """Email new private links to the projects sent in from an address. The answer is the
    same whether or not there are any, so it does not tell who is a customer; only the
    owner of the address gets the links. Each one replaces the project's old link."""
    limits = _limits()
    if not mail.enabled(limits):
        raise NotFound("This server does not send email. Ask the team for a new link.")
    ratelimit.hit(
        "lost-link",
        ratelimit.client_ip(),
        limits.rate_limit_intake,
        3600,
        "Too many requests from here. Try again in an hour.",
    )
    address = parse_body(LostLinkBody).email
    ratelimit.hit(
        "lost-link-address",
        token_hash(address),
        3,
        3600,
        "We already sent links to this address. Check your inbox, or try again in an hour.",
    )
    customers = db_session.scalars(
        select(CustomerProject)
        .where(
            CustomerProject.email == address,
            # A link the team turned off stays off: they decide when it comes back.
            CustomerProject.access_hash.is_not(None),
        )
        .order_by(CustomerProject.created_at.desc())
        .limit(MAX_LOST_LINKS)
    ).all()
    for customer in customers:
        secret = issue_link(customer)
        notify_customer(db_session, customer, "link", secret=secret)
        audit.record(
            "customer.lost_link",
            workspace_id=customer.workspace_id,
            target=("page", customer.factory_id),
        )
    db_session.commit()
    return _no_cache({"sent": True}, 202)


# --- the customer's project ---------------------------------------------------------------


def _project(secret: str, *, write: bool = False):
    if write:
        ratelimit.hit(
            "portal",
            ratelimit.client_ip(),
            _limits().rate_limit_portal,
            60,
            "Too many changes at once. Wait a minute and try again.",
        )
    customer = find_customer(db_session, secret)
    page = db_session.get(Page, customer.factory_id) if customer else None
    project = db_session.get(FactoryProject, customer.factory_id) if customer else None
    if customer is None or page is None or project is None:
        raise NotFound("This link is not valid. Ask the team for a new one.")
    return customer, page, project


def _taken_on(customer: CustomerProject) -> None:
    if customer.status not in (CustomerStatus.ACTIVE.value, CustomerStatus.CLOSED.value):
        raise Conflict("The team has not taken this request on yet.")


def _view(customer: CustomerProject, page: Page, project: FactoryProject, status: int = 200):
    customer.last_seen_at = datetime.now(UTC)
    data = customer_view(db_session, customer, page, project)
    db_session.commit()
    return _no_cache({"project": data}, status)


@public_bp.get("/portal/<secret>")
def portal_project(secret: str):
    return _view(*_project(secret))


@public_bp.post("/portal/<secret>/messages")
def customer_message(secret: str):
    customer, page, project = _project(secret, write=True)
    if customer.status == CustomerStatus.DECLINED.value:
        raise Conflict("This request was declined.")
    text = parse_body(MessageBody).body.strip()
    if not text:
        raise BadRequest("Write a message first.")
    add_event(db_session, customer, CustomerEventKind.MESSAGE, author="customer", body=text)
    notify_team(db_session, customer, "message", body=text)
    return _view(customer, page, project, 201)


class AnswerBody(BaseModel):
    answer: str = Field(min_length=1, max_length=4000)


@public_bp.post("/portal/<secret>/questions/<uuid:question_id>")
def customer_answer(secret: str, question_id: uuid.UUID):
    customer, page, project = _project(secret, write=True)
    _taken_on(customer)
    if project.stage not in (FactoryStage.SOURCES.value, FactoryStage.BRIEF.value):
        raise Conflict(
            "The brief is approved, so its questions are closed. Send a message instead."
        )
    question = db_session.get(FactoryQuestion, question_id)
    if question is None or question.factory_id != project.page_id:
        raise NotFound("No such question.")
    if question.status == QuestionStatus.DISMISSED.value:
        raise Conflict("The team closed this question.")
    answer = parse_body(AnswerBody).answer.strip()
    if not answer:
        raise BadRequest("Write an answer first.")
    question.answer = answer
    question.status = QuestionStatus.ANSWERED.value
    question.answered_by_id = None
    question.answered_at = datetime.now(UTC)
    add_event(
        db_session,
        customer,
        CustomerEventKind.ANSWER,
        author="customer",
        body=f"{question.question}\n\n{answer}",
    )
    notify_team(db_session, customer, "answer", body=f"{question.question}\n\n{answer}")
    return _view(customer, page, project)


@public_bp.post("/portal/<secret>/signoff")
def customer_signoff(secret: str):
    customer, page, project = _project(secret, write=True)
    _taken_on(customer)
    if project.brief_page_id is None:
        raise Conflict("There is no brief to sign off yet.")
    if project.stage not in (FactoryStage.SOURCES.value, FactoryStage.BRIEF.value):
        raise Conflict("The brief is already approved.")
    if brief_signed(customer, project):
        raise Conflict("You already signed off this brief.")
    count = open_questions(db_session, project)
    if count:
        raise Conflict(
            f"{count} question{'s are' if count != 1 else ' is'} still open. Answer them first."
        )
    customer.signed_brief_page_id = project.brief_page_id
    customer.signed_at = datetime.now(UTC)
    add_event(db_session, customer, CustomerEventKind.SIGNOFF, author="customer")
    notify_team(db_session, customer, "signoff")
    audit.record("customer.signoff", workspace_id=customer.workspace_id, target=("page", page.id))
    return _view(customer, page, project)


def _customer_release(customer: CustomerProject, project: FactoryProject, number: int):
    _taken_on(customer)
    release = db_session.scalar(
        select(FactoryRelease).where(
            FactoryRelease.factory_id == project.page_id, FactoryRelease.number == number
        )
    )
    if release is None:
        raise NotFound("No such release.")
    return release


class AcceptBody(BaseModel):
    comment: str = Field(default="", max_length=4000)


@public_bp.post("/portal/<secret>/releases/<int:number>/accept")
def accept_release(secret: str, number: int):
    customer, page, project = _project(secret, write=True)
    release = _customer_release(customer, project, number)
    comment = parse_body(AcceptBody).comment.strip()
    add_event(
        db_session,
        customer,
        CustomerEventKind.RELEASE_ACCEPTED,
        author="customer",
        body=comment,
        release_number=release.number,
    )
    notify_team(db_session, customer, "release_accepted", body=comment, number=release.number)
    audit.record(
        "customer.accept_release",
        workspace_id=customer.workspace_id,
        target=("page", page.id),
        details={"release": release.number},
    )
    deployment_id = _deploy_on_accept(customer, page, release)
    response = _view(customer, page, project)
    if deployment_id is not None:
        from ymer.api.factory_deploy import start_deploy

        start_deploy(deployment_id)
    return response


def _deploy_on_accept(
    customer: CustomerProject, page: Page, release: FactoryRelease
) -> uuid.UUID | None:
    """Deploy an accepted release by itself, when the team turned that on and it is newer
    than the one live. A deploy that cannot start is noted for the team, not the customer."""
    from ymer.factory import deploy

    target = deploy.target_for(db_session, release.factory_id)
    if target is None or not target.auto_on_accept:
        return None
    try:
        # only_if_newer compares with the live and in-progress releases under the
        # target's lock, so a newer deploy finishing meanwhile is seen.
        row, queued = deploy.request_deploy(
            db_session,
            release,
            target,
            settings_for(current_app),
            customer_id=customer.id,
            only_if_newer=True,
        )
    except deploy.DeployError as exc:
        audit.record(
            "factory.deploy_skipped",
            workspace_id=customer.workspace_id,
            target=("page", page.id),
            details={"release": release.number, "reason": str(exc)[:300]},
        )
        return None
    if not queued or row is None:
        return None
    audit.record(
        "factory.deploy",
        workspace_id=customer.workspace_id,
        target=("page", page.id),
        details={"release": release.number, "kind": row.kind, "by": "customer acceptance"},
    )
    return row.id


class ChangesBody(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    detail: str = Field(default="", max_length=4000)


@public_bp.post("/portal/<secret>/releases/<int:number>/changes")
def request_changes(secret: str, number: int):
    customer, page, project = _project(secret, write=True)
    release = _customer_release(customer, project, number)
    body = parse_body(ChangesBody)
    title = " ".join(body.title.split())
    if not title:
        raise BadRequest("Say what should change.")
    open_count = len(
        db_session.scalars(
            select(FactoryChange.id).where(
                FactoryChange.factory_id == project.page_id,
                FactoryChange.origin == ChangeOrigin.CUSTOMER.value,
                FactoryChange.status == ChangeStatus.OPEN.value,
            )
        ).all()
    )
    if open_count >= MAX_OPEN_CUSTOMER_CHANGES:
        raise Conflict("You have many requests waiting already. The team will plan them first.")
    detail = body.detail.strip()
    db_session.add(
        FactoryChange(
            factory_id=project.page_id,
            number=next_number(db_session, project.page_id),
            title=title,
            detail=f"Asked for by the customer after release {release.number}.\n\n{detail}".strip(),
            origin=ChangeOrigin.CUSTOMER.value,
            status=ChangeStatus.OPEN.value,
            tasks=[],
            created_by_id=None,
        )
    )
    add_event(
        db_session,
        customer,
        CustomerEventKind.CHANGES_REQUESTED,
        author="customer",
        body=f"{title}\n\n{detail}".strip(),
        release_number=release.number,
    )
    notify_team(
        db_session,
        customer,
        "changes_requested",
        body=f"{title}\n\n{detail}".strip(),
        number=release.number,
    )
    return _view(customer, page, project, 201)


@public_bp.post("/portal/<secret>/releases/<int:number>/preview")
def customer_preview(secret: str, number: int):
    """Open a release: a short-lived link for a static web app (``kind: static``), or a
    live preview of a server app, started when it is not running (``kind: live``; then
    poll ``GET /portal/<secret>/preview``)."""
    from ymer.api.factory_deliver import _start_preview, customer_preview_link
    from ymer.factory.previews import preview_kind, request_preview

    customer, _page, project = _project(secret, write=True)
    release = _customer_release(customer, project, number)
    settings = settings_for(current_app)
    if preview_kind(release, settings) == "live":
        preview, queued = request_preview(db_session, release, settings, customer_id=customer.id)
        if queued:
            ratelimit.hit(
                "portal-preview",
                str(customer.id),
                10,
                3600,
                "Many previews were started in the last hour. Try again later.",
            )
        db_session.commit()
        if queued:
            _start_preview(preview.id)
        return _no_cache({"kind": "live", "preview": _customer_preview_json(customer, preview)})
    url, seconds = customer_preview_link(release, customer)
    db_session.rollback()
    return _no_cache({"kind": "static", "url": url, "expires_in": seconds})


def _customer_preview_json(customer: CustomerProject, preview) -> dict:
    from ymer.api.factory_deliver import _preview_path
    from ymer.api.live_preview import customer_token, entry_url
    from ymer.factory.previews import preview_json

    settings = settings_for(current_app)
    url = None
    if preview.status == "running":
        token = customer_token(settings, preview.factory_id, customer)
        url = entry_url(settings, preview.factory_id, token, _preview_path(preview))
    data = preview_json(db_session, preview, url, with_log=False)
    # The customer sees what happened, not the build log or the server's set-up.
    data.pop("host", None)
    if data.get("error"):
        data["error"] = "The preview could not start. Ask the team to look at it."
    return data


@public_bp.get("/portal/<secret>/preview")
def customer_live_preview(secret: str):
    from ymer.api.factory_deliver import _reap
    from ymer.factory.previews import latest_preview

    customer, _page, project = _project(secret)
    _taken_on(customer)
    _reap()
    preview = latest_preview(db_session, project.page_id)
    data = _customer_preview_json(customer, preview) if preview else None
    db_session.rollback()
    return _no_cache({"preview": data})


@public_bp.get("/portal/<secret>/releases/<int:number>/download")
def customer_download(secret: str, number: int):
    from ymer.api.factory_deliver import _delivered_files
    from ymer.billing.service import delivery_hold

    customer, page, project = _project(secret, write=True)
    release = _customer_release(customer, project, number)
    hold = delivery_hold(db_session, customer.id)
    if hold == "team":
        # Held by a payment that was refunded or ended: nothing the customer pays opens it.
        raise Conflict("The download is on hold for now. The team can open it for you.")
    if hold:
        raise Conflict("The download opens once the payment the team asked for is made.")
    folder = f"{slug(page.title)}-release-{release.number}"
    data = zip_bytes(_delivered_files(page, release), folder)
    db_session.rollback()
    return Response(
        data,
        mimetype="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="{folder}.zip"',
            "Cache-Control": "no-store",
            "Referrer-Policy": "no-referrer",
        },
    )
