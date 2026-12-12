"""The Factory: F1 (the brief), F2 (the architecture) and F3 (the build).

Routes, under ``/api/workspaces/<ws>/factories/<factory page id>``:

- ``GET    ``                     the factory's state: stage, sources, questions, brief
- ``PUT    /sources``              {page_ids}: the pages it works from, in order
- ``POST   /brief``                write (or rewrite) the brief from the sources
- ``PATCH  /questions/<id>``       {answer?, status?}: answer, dismiss or reopen a question
- ``POST   /approve``              approve the brief (no open questions left)
- ``POST   /architecture``         {stack?}: design the architecture from the approved brief
- ``POST   /approve-plan``         approve the architecture and its tasks
- ``POST   /reopen``               step back one approval (the plan, else the brief)
- ``POST   /runs``                 start a build of the approved plan
- ``GET    /runs``                 recent builds
- ``GET    /runs/<id>?after=<seq>`` one build and its log (events after ``seq``)
- ``POST   /runs/<id>/stop``       stop a build: a waiting one at once, a running one as
                                  soon as the worker sees it (its sandbox command is killed)
- ``GET    /side-effects``         outside changes builds asked connectors to make
- ``POST   /side-effects/<id>``    {made}: a person checked an unanswered change by hand
- ``GET    /files``                the files the builds wrote
- ``GET    /files/content?path=``  one file's text

Delivery (F4) lives in ``factory_deliver.py``, iterating (F5: change requests, spec
changes, change plans and the workspace budget) in ``factory_changes.py``, and the checks
(CI) in ``factory_ci.py``.

Reading the factory needs viewer access; everything else needs editor. Sources are read
with the caller's own access, so a source they cannot open is left out of the brief they
write, and shows as hidden in the list.
"""

import json
import uuid
from datetime import UTC, datetime
from typing import Literal

from flask import Blueprint, current_app, jsonify, request
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select
from werkzeug.exceptions import (
    BadRequest,
    Conflict,
    NotFound,
    ServiceUnavailable,
    UnprocessableEntity,
)

from ymer import audit
from ymer.ai import AiError, ChatRequest
from ymer.ai.generate import create_database, mindmap_state
from ymer.ai.indexing import mark_dirty
from ymer.api.ai import ai_endpoint, page_text
from ymer.api.documents import _person
from ymer.api.pages import page_json
from ymer.api.validation import parse_body
from ymer.api.workspaces import scope_for
from ymer.app import settings_for
from ymer.auth import current_user, login_required
from ymer.content import index_document
from ymer.db import db_session
from ymer.documents import save_state
from ymer.factory.agent import can_build
from ymer.factory.agent_tools import clean as clean_agent_tools
from ymer.factory.agent_tools import for_run as agent_tools_for_run
from ymer.factory.agent_tools import tools_json
from ymer.factory.ai_choice import ai_json, chosen, clean_choice, factory_ai
from ymer.factory.architecture import (
    ARCHITECTURE_SYSTEM,
    architecture_blocks,
    architecture_messages,
    architecture_schema,
    clean_architecture,
    system_map_spec,
    tasks_database_spec,
)
from ymer.factory.brief import (
    BRIEF_SCHEMA,
    BRIEF_SYSTEM,
    brief_blocks,
    brief_messages,
    clean_brief,
    fit_sources,
)
from ymer.factory.budget import budget_json, remaining
from ymer.factory.build import IN_PROGRESS, TO_DO, queue_run, read_tasks, set_task_status
from ymer.factory.changes import MAX_SEEN_CHARS, change_json, changes_of, text_hash
from ymer.factory.ci import checks_json
from ymer.factory.document import document_state
from ymer.factory.events import add_event
from ymer.factory.lease import give_up_lease
from ymer.factory.packs import PackError, get_pack
from ymer.factory.plan import PlanError, run_view
from ymer.factory.releases import delivery_json
from ymer.factory.runner import recover, sandbox_for, start_inline
from ymer.factory.side_effects import UNRESOLVED_STATUSES, effect_json, unresolved
from ymer.factory.side_effects import resolve as resolve_effect
from ymer.factory.stacks import STACKS, stacks_json
from ymer.factory.states import EndReason, move
from ymer.factory.usage import usage_json
from ymer.models import (
    ACTIVE_RUN_STATUSES,
    DatabaseProperty,
    DatabaseRow,
    DatabaseView,
    DocumentContent,
    DocumentVersion,
    FactoryFile,
    FactoryProject,
    FactoryQuestion,
    FactoryRun,
    FactoryRunEvent,
    FactorySideEffect,
    FactorySource,
    FactoryStage,
    Page,
    PageType,
    QuestionStatus,
    Role,
    RunStatus,
    User,
    ViewType,
)
from ymer.permissions import WorkspaceScope
from ymer.portal import brief_signed, customer_of

factory_bp = Blueprint(
    "factory", __name__, url_prefix="/workspaces/<uuid:workspace_id>/factories/<uuid:page_id>"
)

MAX_SOURCES = 20
BRIEF_TITLE = "Brief"


def ensure_project(page: Page) -> FactoryProject:
    project = db_session.get(FactoryProject, page.id)
    if project is None:
        project = FactoryProject(page_id=page.id, stage=FactoryStage.SOURCES.value)
        db_session.add(project)
        db_session.flush()
    return project


def _factory(
    scope: WorkspaceScope, page_id: uuid.UUID, minimum: Role, *, recover_runs: bool = True
) -> tuple[Page, FactoryProject]:
    page = scope.get_page(page_id, minimum)
    if page.type is not PageType.FACTORY:
        raise NotFound()
    # A build or check whose worker crashed is given up (and queued again) here, so the
    # page never shows it running forever and a new build is never blocked by it.
    if recover_runs:
        recover(current_app._get_current_object(), page.id)
    return page, ensure_project(page)


def _sources(project: FactoryProject) -> list[FactorySource]:
    return list(
        db_session.scalars(
            select(FactorySource)
            .where(FactorySource.factory_id == project.page_id)
            .order_by(FactorySource.position, FactorySource.created_at)
        )
    )


def _questions(project: FactoryProject) -> list[FactoryQuestion]:
    return list(
        db_session.scalars(
            select(FactoryQuestion)
            .where(FactoryQuestion.factory_id == project.page_id)
            .order_by(FactoryQuestion.position, FactoryQuestion.created_at)
        )
    )


def _visible(scope: WorkspaceScope, page_id: uuid.UUID) -> tuple[Page, Role] | None:
    page = db_session.get(Page, page_id)
    if page is None or page.workspace_id != scope.workspace.id:
        return None
    role = scope.page_role(page)
    return (page, role) if role is not None else None


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


BRIEF_OPEN = {FactoryStage.SOURCES.value, FactoryStage.BRIEF.value}


def _require_open(project: FactoryProject) -> None:
    if project.stage not in BRIEF_OPEN:
        raise Conflict("The brief is approved. Reopen it to change it.")


def question_json(q: FactoryQuestion) -> dict:
    return {
        "id": str(q.id),
        "question": q.question,
        "reason": q.reason,
        "status": q.status,
        "answer": q.answer,
        "answered_by": _person(
            db_session.get(User, q.answered_by_id) if q.answered_by_id else None
        ),
        "answered_at": _iso(q.answered_at),
    }


def factory_json(scope: WorkspaceScope, page: Page, project: FactoryProject) -> dict:
    sources = []
    for source in _sources(project):
        seen = _visible(scope, source.page_id)
        if seen is None:
            sources.append({"page_id": None, "title": None, "type": None, "visible": False})
        else:
            src, _role = seen
            sources.append(
                {
                    "page_id": str(src.id),
                    "title": src.title,
                    "type": src.type.value,
                    "visible": True,
                }
            )

    def linked(page_id: uuid.UUID | None) -> dict | None:
        seen = _visible(scope, page_id) if page_id else None
        return page_json(*seen) if seen else None

    def person(user_id: uuid.UUID | None) -> dict | None:
        return _person(db_session.get(User, user_id) if user_id else None)

    tasks = linked(project.tasks_page_id)
    if tasks is not None:
        tasks["count"] = db_session.scalar(
            select(func.count()).where(DatabaseRow.database_id == project.tasks_page_id)
        )
    role = scope.page_role(page)
    return {
        "page_id": str(page.id),
        "stage": project.stage,
        "can_edit": role is not None and role.at_least(Role.EDITOR),
        "sources": sources,
        "questions": [question_json(q) for q in _questions(project)],
        "brief": linked(project.brief_page_id),
        "brief_generated_at": _iso(project.brief_generated_at),
        "approved_at": _iso(project.approved_at),
        "approved_by": person(project.approved_by_id),
        "stack": project.stack,
        "stack_pack": project.stack_pack,
        "stacks": stacks_json(),
        "architecture": linked(project.architecture_page_id),
        "system_map": linked(project.map_page_id),
        "tasks": tasks,
        "architecture_generated_at": _iso(project.architecture_generated_at),
        "plan_approved_at": _iso(project.plan_approved_at),
        "plan_approved_by": person(project.plan_approved_by_id),
        "build": build_json(project),
        "delivery": delivery_json(db_session, project, git_hosts(settings_for(current_app))),
        "changes": [change_json(db_session, c) for c in changes_of(db_session, project.page_id)],
        "spec_changes": [
            {"page_id": str(p.id), "title": p.title, "seen_at": _iso(s.seen_at)}
            for s, p, _text in changed_sources(scope, project)
        ],
        "budget": budget_json(
            db_session, scope.workspace, settings_for(current_app), can_edit=scope.is_owner
        ),
        "checks": checks_json(db_session, project, settings_for(current_app)),
        "customer": _customer_summary(project),
        "ai": ai_json(project),
        "agent_tools": tools_json(project, settings_for(current_app)),
    }


def _customer_summary(project: FactoryProject) -> dict | None:
    """Whether the factory came from the customer portal, and where the customer is.
    The conversation itself is at ``/customer``."""
    customer = customer_of(db_session, project.page_id)
    if customer is None:
        return None
    return {
        "name": customer.name,
        "company": customer.company,
        "status": customer.status,
        "require_signoff": customer.require_signoff,
        "brief_signed": brief_signed(customer, project),
    }


@factory_bp.get("")
@login_required
def get_factory(workspace_id: uuid.UUID, page_id: uuid.UUID):
    scope = scope_for(workspace_id)
    page, project = _factory(scope, page_id, Role.VIEWER)
    data = factory_json(scope, page, project)
    db_session.commit()  # ensure_project may have created the row
    return jsonify(factory=data)


# --- AI models --------------------------------------------------------------------------


@factory_bp.put("/ai-models")
@login_required
def set_ai_models(workspace_id: uuid.UUID, page_id: uuid.UUID):
    """Pick the models this factory plans and builds with (``{"plan": id, "build": id}``,
    null for the person's own model or the server default)."""
    scope = scope_for(workspace_id)
    page, project = _factory(scope, page_id, Role.EDITOR)
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        raise BadRequest("Send the models as a JSON object.")
    choice = clean_choice(body)
    project.ai_models = choice or None
    audit.record(
        "factory.ai_models",
        actor=current_user(),
        workspace_id=workspace_id,
        target=("page", page.id),
        details=choice,
    )
    db_session.flush()
    data = factory_json(scope, page, project)
    db_session.commit()
    return jsonify(factory=data)


# --- agent tools: skills and connectors -------------------------------------------------


@factory_bp.put("/agent-tools")
@login_required
def set_agent_tools(workspace_id: uuid.UUID, page_id: uuid.UUID):
    """Pick the skills and MCP connectors this factory's builds may use
    (``{"skills": [names] | null, "connectors": [ids]}``; null skills: the defaults,
    no ``skills`` field: keep the current choice, as when skills are turned off)."""
    scope = scope_for(workspace_id)
    page, project = _factory(scope, page_id, Role.EDITOR)
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        raise BadRequest("Send the skills and connectors as a JSON object.")
    choice = clean_agent_tools(body, settings_for(current_app))
    kept = (
        (project.agent_tools or {}).get("skills") if isinstance(project.agent_tools, dict) else None
    )
    if "skills" not in body and isinstance(kept, list):
        choice = {"skills": kept, **choice}
    project.agent_tools = choice or None
    audit.record(
        "factory.agent_tools",
        actor=current_user(),
        workspace_id=workspace_id,
        target=("page", page.id),
        details=choice,
    )
    db_session.flush()
    data = factory_json(scope, page, project)
    db_session.commit()
    return jsonify(factory=data)


# --- sources --------------------------------------------------------------------------


class SourcesBody(BaseModel):
    page_ids: list[uuid.UUID] = Field(max_length=MAX_SOURCES)


@factory_bp.put("/sources")
@login_required
def set_sources(workspace_id: uuid.UUID, page_id: uuid.UUID):
    scope = scope_for(workspace_id)
    page, project = _factory(scope, page_id, Role.EDITOR)
    _require_open(project)
    body = parse_body(SourcesBody)
    existing = {s.page_id: s for s in _sources(project)}
    wanted = list(dict.fromkeys(body.page_ids))
    # Sources the caller cannot open stay where they are: they cannot see them to keep them.
    wanted += [pid for pid in existing if pid not in wanted and _visible(scope, pid) is None]
    for source_id in wanted:
        if source_id in (page.id, project.brief_page_id):
            raise BadRequest("A factory cannot use itself or its own brief as a source.")
        if source_id not in existing:
            # Adding a source needs access to it; keeping one someone else added does not.
            source = scope.get_page(source_id, Role.VIEWER)
            if source.type in (PageType.FOLDER, PageType.FACTORY):
                raise BadRequest("Folders and factories cannot be sources.")
    db_session.execute(
        delete(FactorySource).where(
            FactorySource.factory_id == project.page_id, FactorySource.page_id.not_in(wanted)
        )
    )
    user = current_user()
    for position, source_id in enumerate(wanted):
        if source_id in existing:
            existing[source_id].position = position
        else:
            db_session.add(
                FactorySource(
                    factory_id=project.page_id,
                    page_id=source_id,
                    position=position,
                    added_by_id=user.id,
                )
            )
    db_session.flush()
    data = factory_json(scope, page, project)
    db_session.commit()
    return jsonify(factory=data)


# --- brief ----------------------------------------------------------------------------


def _source_texts(scope: WorkspaceScope, project: FactoryProject) -> list[tuple[Page, str]]:
    out = []
    for source in _sources(project):
        seen = _visible(scope, source.page_id)
        if seen is None:
            continue
        text = page_text(seen[0]).strip()
        if text:
            out.append((seen[0], text))
    return out


# Stages where the app exists (or is planned) and the spec is tracked for changes.
ITERABLE = {FactoryStage.PLANNED.value, FactoryStage.BUILT.value, FactoryStage.RELEASED.value}


def _current_text(page: Page) -> str:
    return page_text(page).strip()[:MAX_SEEN_CHARS]


def remember_sources(scope: WorkspaceScope, project: FactoryProject) -> None:
    """Keep each source's text as the factory takes it in, to spot later edits."""
    now = datetime.now(UTC)
    for source in _sources(project):
        seen = _visible(scope, source.page_id)
        if seen is None:
            continue
        text = _current_text(seen[0])
        source.seen_text, source.seen_hash, source.seen_at = text, text_hash(text), now


def changed_sources(
    scope: WorkspaceScope, project: FactoryProject
) -> list[tuple[FactorySource, Page, str]]:
    """Sources the caller can open whose text changed since the factory last took it in."""
    if project.stage not in ITERABLE:
        return []
    out = []
    for source in _sources(project):
        if source.seen_hash is None:
            continue
        seen = _visible(scope, source.page_id)
        if seen is None:
            continue
        text = _current_text(seen[0])
        if text_hash(text) != source.seen_hash:
            out.append((source, seen[0], text))
    return out


def _new_child(
    page: Page, previous_id: uuid.UUID | None, title: str, type: PageType, position: int
) -> Page:
    """A new page under the factory. The page it replaces stays, renamed, so nothing a
    person wrote in it is lost (it may be open in someone's editor right now)."""
    old = db_session.get(Page, previous_id) if previous_id else None
    if old is not None and not old.title.endswith("(earlier draft)"):
        old.title = f"{old.title} (earlier draft)"[:500]
        mark_dirty(db_session, [old.id])
    child = Page(
        workspace_id=page.workspace_id,
        parent_id=page.id,
        type=type,
        title=title[:500],
        position=position,
        created_by_id=current_user().id,
    )
    db_session.add(child)
    db_session.flush()
    return child


def _store(child: Page, state: bytes) -> None:
    save_state(
        db_session,
        child.id,
        state,
        user_id=current_user().id,
        version_interval=settings_for(current_app).version_interval,
    )
    index_document(db_session, child, state)
    mark_dirty(db_session, [child.id])


def _write_brief_page(page: Page, project: FactoryProject, title: str, state: bytes) -> Page:
    brief = _new_child(page, project.brief_page_id, title, PageType.DOCUMENT, 0)
    _store(brief, state)
    return brief


@factory_bp.post("/brief")
@ai_endpoint
def write_brief(workspace_id: uuid.UUID, page_id: uuid.UUID):
    scope = scope_for(workspace_id)
    page, project = _factory(scope, page_id, Role.EDITOR)
    _require_open(project)
    ai = factory_ai(project, "plan")
    chat = ai.require_chat()

    sources = _source_texts(scope, project)
    if not sources:
        raise UnprocessableEntity(
            "Add at least one page with some notes in it, then write the brief."
        )
    fitted = fit_sources([(p.title, text) for p, text in sources])
    questions = _questions(project)
    decisions = [
        (q.question, q.answer or "") for q in questions if q.status == QuestionStatus.ANSWERED.value
    ]
    dismissed = [q.question for q in questions if q.status == QuestionStatus.DISMISSED.value]

    raw = chat.complete(
        ChatRequest(
            task="factory.brief",
            system=BRIEF_SYSTEM,
            messages=brief_messages(page.title, fitted, decisions, dismissed),
            payload={
                "title": page.title,
                "sources": [{"title": t, "text": x} for t, x in fitted],
                "decisions": [{"question": q, "answer": a} for q, a in decisions],
                "dismissed": dismissed,
            },
            schema=BRIEF_SCHEMA,
            max_tokens=16000,
        )
    )
    try:
        brief = clean_brief(json.loads(raw))
    except ValueError as exc:
        raise AiError("The model's answer was not in the expected format. Try again.") from exc

    state = document_state(brief_blocks(brief, decisions, [(p.id, p.title) for p, _ in sources]))
    brief_page = _write_brief_page(page, project, BRIEF_TITLE, state)

    # Open questions are replaced by the new ones; answered and dismissed ones stay.
    closed = {q.question.casefold() for q in questions if q.status != QuestionStatus.OPEN.value}
    db_session.execute(
        delete(FactoryQuestion).where(
            FactoryQuestion.factory_id == project.page_id,
            FactoryQuestion.status == QuestionStatus.OPEN.value,
        )
    )
    start = len(questions)
    for i, q in enumerate(brief["questions"]):
        if q["question"].casefold() in closed:
            continue
        db_session.add(
            FactoryQuestion(
                factory_id=project.page_id,
                position=start + i,
                question=q["question"],
                reason=q["why"],
            )
        )
    remember_sources(scope, project)
    project.brief_page_id = brief_page.id
    project.brief_generated_at = datetime.now(UTC)
    project.stage = FactoryStage.BRIEF.value
    db_session.flush()
    _tell_customer_brief(project)
    data = factory_json(scope, page, project)
    db_session.commit()
    return jsonify(factory=data, demo=ai.demo), 201


def _tell_customer_brief(project: FactoryProject) -> None:
    """A customer who follows this factory (``ymer.portal``) hears the brief is ready."""
    from ymer.portal import customer_of, open_questions
    from ymer.portal_mail import notify_customer_safely

    customer = customer_of(db_session, project.page_id)
    if customer is not None:
        count = open_questions(db_session, project)
        notify_customer_safely(db_session, customer, "brief", count=count)


# --- questions ------------------------------------------------------------------------


class QuestionBody(BaseModel):
    answer: str | None = Field(default=None, max_length=4000)
    status: Literal["open", "dismissed"] | None = None


@factory_bp.patch("/questions/<uuid:question_id>")
@login_required
def update_question(workspace_id: uuid.UUID, page_id: uuid.UUID, question_id: uuid.UUID):
    scope = scope_for(workspace_id)
    page, project = _factory(scope, page_id, Role.EDITOR)
    _require_open(project)
    question = db_session.get(FactoryQuestion, question_id)
    if question is None or question.factory_id != project.page_id:
        raise NotFound()
    body = parse_body(QuestionBody)
    answer = (body.answer or "").strip()
    if body.answer is not None and answer:
        question.answer = answer
        question.status = QuestionStatus.ANSWERED.value
        question.answered_by_id = current_user().id
        question.answered_at = datetime.now(UTC)
    elif body.status is not None or body.answer is not None:
        # A blank answer reopens the question, like an explicit "open".
        question.status = body.status or QuestionStatus.OPEN.value
        question.answer = None
        question.answered_by_id = None
        question.answered_at = None
    db_session.flush()
    data = factory_json(scope, page, project)
    db_session.commit()
    return jsonify(factory=data)


# --- approval -------------------------------------------------------------------------


@factory_bp.post("/approve")
@login_required
def approve(workspace_id: uuid.UUID, page_id: uuid.UUID):
    scope = scope_for(workspace_id)
    page, project = _factory(scope, page_id, Role.EDITOR)
    _require_open(project)
    if project.brief_page_id is None or db_session.get(Page, project.brief_page_id) is None:
        raise Conflict("Write the brief first.")
    open_count = sum(q.status == QuestionStatus.OPEN.value for q in _questions(project))
    if open_count:
        raise Conflict(
            f"{open_count} question{'s are' if open_count != 1 else ' is'} still open. "
            "Answer or dismiss them first, then rewrite the brief if the answers change it."
        )
    from ymer.api.portal import require_payment, require_signoff

    require_signoff(project)
    require_payment(project)
    user = current_user()
    content = db_session.get(DocumentContent, project.brief_page_id)
    if content is not None:
        # A named version marks exactly what was approved in the brief's history.
        db_session.add(
            DocumentVersion(
                page_id=project.brief_page_id,
                state=content.state,
                label="Approved brief",
                created_by_id=user.id,
            )
        )
    project.stage = FactoryStage.APPROVED.value
    project.approved_at = datetime.now(UTC)
    project.approved_by_id = user.id
    db_session.flush()
    data = factory_json(scope, page, project)
    db_session.commit()
    return jsonify(factory=data)


@factory_bp.post("/reopen")
@login_required
def reopen(workspace_id: uuid.UUID, page_id: uuid.UUID):
    """Step back one approval: an approved plan goes back to review (also after a build;
    the files stay), otherwise an approved brief opens for changes again (an architecture
    made from it stays, marked as earlier)."""
    scope = scope_for(workspace_id)
    page, project = _factory(scope, page_id, Role.EDITOR)
    if _active_run(project) is not None:
        raise Conflict("A build is running. Stop it first.")
    if project.stage in (
        FactoryStage.PLANNED.value,
        FactoryStage.BUILT.value,
        FactoryStage.RELEASED.value,
    ):
        project.stage = FactoryStage.ARCHITECTURE.value
        project.plan_approved_at = None
        project.plan_approved_by_id = None
    elif project.stage in (FactoryStage.APPROVED.value, FactoryStage.ARCHITECTURE.value):
        project.stage = FactoryStage.BRIEF.value
        project.approved_at = None
        project.approved_by_id = None
    db_session.flush()
    data = factory_json(scope, page, project)
    db_session.commit()
    return jsonify(factory=data)


# --- architecture (stage F2) ----------------------------------------------------------


class ArchitectureBody(BaseModel):
    # A stack key, or None to let the model pick one for the brief.
    stack: str | None = None


def _approved_versions(page_id: uuid.UUID | None, label: str, user_id: uuid.UUID) -> None:
    content = db_session.get(DocumentContent, page_id) if page_id else None
    if content is not None:
        db_session.add(
            DocumentVersion(
                page_id=page_id, state=content.state, label=label, created_by_id=user_id
            )
        )


def _hide_on_board(database: Page, names: tuple[str, ...]) -> None:
    """Keep board cards short: long text properties stay in the table and the row panel."""
    db_session.flush()
    hidden = [
        str(p.id)
        for p in db_session.scalars(
            select(DatabaseProperty).where(DatabaseProperty.database_id == database.id)
        )
        if p.name in names
    ]
    for view in db_session.scalars(
        select(DatabaseView).where(
            DatabaseView.database_id == database.id, DatabaseView.type == ViewType.BOARD
        )
    ):
        view.config = {**view.config, "hidden": hidden}


@factory_bp.post("/architecture")
@ai_endpoint
def design_architecture(workspace_id: uuid.UUID, page_id: uuid.UUID):
    scope = scope_for(workspace_id)
    page, project = _factory(scope, page_id, Role.EDITOR)
    if project.stage not in (FactoryStage.APPROVED.value, FactoryStage.ARCHITECTURE.value):
        raise Conflict(
            "Approve the brief first."
            if project.stage in BRIEF_OPEN
            else "The plan is approved. Reopen it to redesign the architecture."
        )
    body = parse_body(ArchitectureBody)
    if body.stack is not None and body.stack not in STACKS:
        raise BadRequest(f"Unknown stack. Choose one of: {', '.join(STACKS)}.")
    ai = factory_ai(project, "plan")
    chat = ai.require_chat()

    # The brief as it reads now: people may have edited it after it was written.
    brief_page = _visible(scope, project.brief_page_id) if project.brief_page_id else None
    if brief_page is None:
        raise Conflict("The brief is missing. Reopen the factory and write it again.")
    brief_text = page_text(brief_page[0]).strip()
    if not brief_text:
        raise UnprocessableEntity("The brief is empty. Write it again before the architecture.")
    brief_text = fit_sources([("Brief", brief_text)])[0][1]

    raw = chat.complete(
        ChatRequest(
            task="factory.architecture",
            system=ARCHITECTURE_SYSTEM,
            messages=architecture_messages(page.title, brief_text, body.stack),
            payload={"title": page.title, "brief": brief_text, "stack": body.stack},
            schema=architecture_schema(),
            max_tokens=32000,
        )
    )
    try:
        arch = clean_architecture(json.loads(raw), body.stack)
    except ValueError as exc:
        raise AiError("The model's answer was not in the expected format. Try again.") from exc
    if not arch["components"] or not arch["tasks"]:
        raise AiError("The model's design had no components or no tasks. Try again.")

    user = current_user()
    doc = _new_child(page, project.architecture_page_id, "Architecture", PageType.DOCUMENT, 1)
    _store(doc, document_state(architecture_blocks(arch, (brief_page[0].id, brief_page[0].title))))

    map_page = _new_child(page, project.map_page_id, "System map", PageType.MINDMAP, 2)
    state, _count = mindmap_state(system_map_spec(page.title, arch))
    _store(map_page, state)

    tasks_page = _new_child(page, project.tasks_page_id, "Tasks", PageType.DATABASE, 3)
    create_database(db_session, tasks_page, tasks_database_spec(arch), user_id=user.id)
    _hide_on_board(tasks_page, ("Depends on", "Detail"))
    mark_dirty(db_session, [tasks_page.id])

    project.stack = arch["stack"]
    # Pin the exact pack, so later builds use it even after a newer version is installed.
    project.stack_pack = get_pack(arch["stack"]).pin
    project.architecture_page_id = doc.id
    project.map_page_id = map_page.id
    project.tasks_page_id = tasks_page.id
    project.architecture_generated_at = datetime.now(UTC)
    project.stage = FactoryStage.ARCHITECTURE.value
    db_session.flush()
    data = factory_json(scope, page, project)
    db_session.commit()
    return jsonify(factory=data, demo=ai.demo), 201


@factory_bp.post("/approve-plan")
@login_required
def approve_plan(workspace_id: uuid.UUID, page_id: uuid.UUID):
    scope = scope_for(workspace_id)
    page, project = _factory(scope, page_id, Role.EDITOR)
    if project.stage != FactoryStage.ARCHITECTURE.value:
        raise Conflict(
            "The plan is already approved."
            if project.stage == FactoryStage.PLANNED.value
            else "Design the architecture first."
        )
    user = current_user()
    _approved_versions(project.architecture_page_id, "Approved architecture", user.id)
    _approved_versions(project.map_page_id, "Approved system map", user.id)
    project.stage = FactoryStage.PLANNED.value
    project.plan_approved_at = datetime.now(UTC)
    project.plan_approved_by_id = user.id
    db_session.flush()
    data = factory_json(scope, page, project)
    db_session.commit()
    return jsonify(factory=data)


# --- build (stage F3) -----------------------------------------------------------------

BUILDABLE = {FactoryStage.PLANNED.value, FactoryStage.BUILT.value, FactoryStage.RELEASED.value}


def git_hosts(settings) -> list[str]:
    return [h.strip() for h in settings.factory_git_hosts.split(",") if h.strip()]


MAX_EVENTS = 500


def _active_run(project: FactoryProject) -> FactoryRun | None:
    return db_session.scalars(
        select(FactoryRun)
        .where(FactoryRun.factory_id == project.page_id, FactoryRun.status.in_(ACTIVE_RUN_STATUSES))
        .order_by(FactoryRun.created_at.desc())
        .limit(1)
    ).first()


def run_json(run: FactoryRun) -> dict:
    return {
        "id": str(run.id),
        "status": run.status,
        "started_by": _person(
            db_session.get(User, run.started_by_id) if run.started_by_id else None
        ),
        "created_at": _iso(run.created_at),
        "started_at": _iso(run.started_at),
        "finished_at": _iso(run.finished_at),
        "steps": run.steps,
        "tokens": run.tokens,
        "tasks_done": run.tasks_done,
        "tasks_total": run.tasks_total,
        "summary": run.summary,
        "error": run.error,
        "sandbox": run.context.get("sandbox"),
        "model": run.context.get("model"),
        "provider": run.context.get("provider"),
        "attempt": run.attempt,
        "retry_of": str(run.retry_of_id) if run.retry_of_id else None,
        "heartbeat_at": _iso(run.heartbeat_at),
        # Durability (ymer/factory/states.py): why it ended, why it was retried and when
        # a waiting retry starts, its last checkpoint, and the limits it ran under.
        "end_reason": run.end_reason,
        "retry_class": run.retry_class,
        "retry_at": _iso(run.retry_at),
        "checkpoint": run.checkpoint,
        "limits": {
            "max_seconds": settings_for(current_app).factory_max_run_seconds or None,
            "max_tokens": min(
                settings_for(current_app).factory_max_tokens,
                run.context.get("max_tokens") or settings_for(current_app).factory_max_tokens,
            ),
            "max_steps": settings_for(current_app).factory_max_steps,
        },
        "last_event": run.event_seq,
        "agent": run_agent_json(run),
        # What its model calls used and cost, from the ledger (ymer.factory.usage).
        "usage": usage_json(db_session, run_id=run.id, settings=settings_for(current_app)),
    }


def run_agent_json(run: FactoryRun) -> dict:
    """The skills and connectors a build was given, and which it used."""
    pinned = run.context.get("agent_tools") or {}
    used = run.context.get("agent_usage") or {}
    return {
        "skills": [
            {"name": s["name"], "version": s.get("version")} for s in pinned.get("skills") or []
        ],
        "connectors": list(pinned.get("connectors") or []),
        "skills_used": list(used.get("skills") or []),
        "connector_calls": int(used.get("connector_calls") or 0),
    }


def build_json(project: FactoryProject) -> dict:
    latest = db_session.scalars(
        select(FactoryRun)
        .where(FactoryRun.factory_id == project.page_id)
        .order_by(FactoryRun.created_at.desc())
        .limit(1)
    ).first()
    unresolved = db_session.scalars(
        select(FactorySideEffect)
        .where(
            FactorySideEffect.factory_id == project.page_id,
            FactorySideEffect.status.in_(UNRESOLVED_STATUSES),
        )
        .order_by(FactorySideEffect.created_at.desc())
    ).all()
    sandbox = sandbox_for(current_app)
    return {
        "latest_run": run_json(latest) if latest else None,
        "unresolved_changes": [effect_json(effect) for effect in unresolved],
        "file_count": db_session.scalar(
            select(func.count()).where(FactoryFile.factory_id == project.page_id)
        ),
        "sandbox": sandbox.name if sandbox else None,
    }


def _run(project: FactoryProject, run_id: uuid.UUID) -> FactoryRun:
    run = db_session.get(FactoryRun, run_id)
    if run is None or run.factory_id != project.page_id:
        raise NotFound("No such build.")
    return run


@factory_bp.post("/runs")
@login_required
def start_run(workspace_id: uuid.UUID, page_id: uuid.UUID):
    scope = scope_for(workspace_id)
    page, project = _factory(scope, page_id, Role.EDITOR)
    # One start at a time per factory: a second request waits here, then finds the first
    # one's build, so a double click or two editors never queue two builds (or freeze
    # the same plan version twice). The row is read again, as it is once the wait ends.
    db_session.refresh(project, with_for_update=True)
    if project.stage not in BUILDABLE:
        raise Conflict("Approve the architecture and its tasks before building.")
    if _active_run(project) is not None:
        raise Conflict("A build is already running.")
    if unresolved(db_session, project.page_id) is not None:
        raise Conflict("Reconcile unresolved connector changes before starting another build.")
    chat = factory_ai(project, "build").chat
    if chat is None:
        raise ServiceUnavailable("AI features are turned off on this server.")
    sandbox = sandbox_for(current_app)
    if sandbox is None:
        raise ServiceUnavailable("Builds are turned off on this server.")
    if not can_build(chat):
        raise UnprocessableEntity(f"Builds cannot use the {chat.name} provider.")
    choice = chosen(project, "build")
    left = remaining(db_session, scope.workspace, settings_for(current_app))
    if left is not None and left <= 0:
        raise Conflict(
            "This workspace has used its Factory budget for this month. "
            "A workspace owner can raise the limit."
        )
    # The build works from what the person starting it can read.
    texts = {}
    for key, pid in (
        ("brief", project.brief_page_id),
        ("architecture", project.architecture_page_id),
        ("tasks", project.tasks_page_id),
    ):
        seen = _visible(scope, pid) if pid else None
        if seen is None:
            raise Conflict(f"You need access to the {key} page to start a build.")
        texts[key] = page_text(seen[0]).strip() if key != "tasks" else ""
    try:
        run = queue_run(
            db_session,
            project,
            title=page.title,
            brief_text=texts["brief"],
            architecture_text=texts["architecture"],
            user_id=current_user().id,
        )
    except (PackError, PlanError) as exc:
        raise Conflict(str(exc)) from exc
    run.context = {
        **run.context,
        "sandbox": sandbox.name,
        "model": chat.model,
        "provider": chat.name,
    }
    # The skills' text and the connectors are pinned now, so a retry builds the same way.
    run.context = {
        **run.context,
        "agent_tools": agent_tools_for_run(project, settings_for(current_app)),
    }
    if left is not None:
        run.context = {**run.context, "max_tokens": left}
    if choice is not None:
        # The worker builds the provider again from the catalog, key and all.
        run.context = {**run.context, "model_choice": choice}
    elif current_user().ai_local_provider_id:
        run.context = {**run.context, "model_choice": current_user().ai_local_provider_id}
    elif current_user().ai_provider:
        run.context = {**run.context, "personal_provider": current_user().ai_provider}
    audit.record(
        "factory.build",
        actor=current_user(),
        workspace_id=workspace_id,
        target=("page", page.id),
        details={
            "run_id": str(run.id),
            "sandbox": sandbox.name,
            "provider": chat.name,
            "model": chat.model,
            "skills": [sk["name"] for sk in run.context["agent_tools"]["skills"]],
            "connectors": run.context["agent_tools"]["connectors"],
        },
    )
    db_session.commit()
    if settings_for(current_app).factory_run_inline:
        start_inline(current_app._get_current_object(), run.id)
    return jsonify(run=run_json(run)), 202


@factory_bp.get("/runs")
@login_required
def list_runs(workspace_id: uuid.UUID, page_id: uuid.UUID):
    scope = scope_for(workspace_id)
    _page, project = _factory(scope, page_id, Role.VIEWER)
    runs = db_session.scalars(
        select(FactoryRun)
        .where(FactoryRun.factory_id == project.page_id)
        .order_by(FactoryRun.created_at.desc())
        .limit(20)
    ).all()
    return jsonify(runs=[run_json(r) for r in runs])


@factory_bp.get("/runs/<uuid:run_id>")
@login_required
def get_run(workspace_id: uuid.UUID, page_id: uuid.UUID, run_id: uuid.UUID):
    scope = scope_for(workspace_id)
    _page, project = _factory(scope, page_id, Role.VIEWER)
    run = _run(project, run_id)
    after = request.args.get("after", default=0, type=int)
    events = db_session.scalars(
        select(FactoryRunEvent)
        .where(FactoryRunEvent.run_id == run.id, FactoryRunEvent.seq > after)
        .order_by(FactoryRunEvent.seq)
        .limit(MAX_EVENTS + 1)
    ).all()
    more = len(events) > MAX_EVENTS
    events = events[:MAX_EVENTS]
    effects = db_session.scalars(
        select(FactorySideEffect)
        .where(
            FactorySideEffect.factory_id == project.page_id,
            FactorySideEffect.status.in_(UNRESOLVED_STATUSES),
        )
        .order_by(FactorySideEffect.created_at)
    ).all()
    return jsonify(
        run=run_json(run),
        events=[
            {
                "seq": e.seq,
                "kind": e.kind,
                "title": e.title,
                "detail": e.detail,
                "at": _iso(e.created_at),
                "task_key": e.task_key,
                "attempt_id": str(e.attempt_id) if e.attempt_id else None,
            }
            for e in events
        ],
        # Replay: more lines wait after these; ask again with after=<last seq>.
        has_more=more,
        stage=project.stage,
        plan=run_view(db_session, run),
        # Kept for clients that poll a single build's endpoint.
        unresolved_changes=[effect_json(e) for e in effects],
    )


@factory_bp.post("/runs/<uuid:run_id>/stop")
@login_required
def stop_run(workspace_id: uuid.UUID, page_id: uuid.UUID, run_id: uuid.UUID):
    scope = scope_for(workspace_id)
    # No recovery first: a stop on a build whose worker died must count as a stop, so
    # recovery then ends it as stopped instead of failing it and starting it again.
    _page, project = _factory(scope, page_id, Role.EDITOR, recover_runs=False)
    run = db_session.scalars(
        select(FactoryRun).where(FactoryRun.id == _run(project, run_id).id).with_for_update()
    ).one()
    if run.status in (RunStatus.QUEUED.value, RunStatus.RETRY_WAIT.value):
        waiting = run.status == RunStatus.RETRY_WAIT.value
        move(run, RunStatus.STOPPED)
        run.summary = (
            "Stopped while it waited to be tried again."
            if waiting
            else "Stopped before it started."
        )
        run.end_reason = EndReason.STOPPED.value
        run.finished_at = datetime.now(UTC)
        add_event(db_session, run.id, "finish", "Build stopped", run.summary)
    elif run.status == RunStatus.STOPPING.value:
        # Asked twice: the worker is gone or stuck, so mark the run stopped now, and take
        # its lease so a stuck worker that wakes up cannot write over it.
        give_up_lease(run)
        move(run, RunStatus.STOPPED)
        run.summary = "Stopped by a person (the build did not answer)."
        run.end_reason = EndReason.STOPPED.value
        run.finished_at = datetime.now(UTC)
        add_event(db_session, run.id, "finish", "Build stopped", run.summary)
        # The fenced worker cannot put its task back any more, so do it here (one build
        # at a time, so what is In progress was this build's).
        if project.tasks_page_id is not None:
            for task in read_tasks(db_session, project.tasks_page_id):
                if task["status"] == IN_PROGRESS:
                    set_task_status(db_session, project.tasks_page_id, task["row_id"], TO_DO)
    elif run.status == RunStatus.RUNNING.value:
        move(run, RunStatus.STOPPING)
    db_session.commit()
    return jsonify(run=run_json(run))


class SideEffectBody(BaseModel):
    made: bool


@factory_bp.get("/side-effects")
@login_required
def list_side_effects(workspace_id: uuid.UUID, page_id: uuid.UUID):
    """Outside changes builds of this factory asked for (newest first)."""
    scope = scope_for(workspace_id)
    _page, project = _factory(scope, page_id, Role.VIEWER)
    rows = db_session.scalars(
        select(FactorySideEffect)
        .where(FactorySideEffect.factory_id == project.page_id)
        .order_by(FactorySideEffect.created_at.desc())
        .limit(100)
    ).all()
    return jsonify(side_effects=[effect_json(e) for e in rows])


@factory_bp.post("/side-effects/<uuid:effect_id>")
@login_required
def resolve_side_effect(workspace_id: uuid.UUID, page_id: uuid.UUID, effect_id: uuid.UUID):
    """A person checked the outside service: the change left unanswered was made, or not."""
    scope = scope_for(workspace_id)
    page, project = _factory(scope, page_id, Role.EDITOR)
    body = SideEffectBody.model_validate(request.get_json(silent=True) or {})
    effect = db_session.scalars(
        select(FactorySideEffect)
        .where(
            FactorySideEffect.id == effect_id,
            FactorySideEffect.factory_id == project.page_id,
        )
        .with_for_update()
    ).first()
    if effect is None:
        raise NotFound("No such change.")
    if effect.status not in UNRESOLVED_STATUSES:
        raise Conflict("That change is not waiting to be checked.")
    if _active_run(project) is not None:
        raise Conflict("Wait until the build has ended.")
    resolve_effect(effect, made=body.made, user_id=current_user().id)
    audit.record(
        "factory.side_effect.resolve",
        actor=current_user(),
        workspace_id=workspace_id,
        target=("page", page.id),
        details={
            "side_effect_id": str(effect.id),
            "connector": effect.connector,
            "tool": effect.tool,
            "made": body.made,
        },
    )
    db_session.commit()
    return jsonify(side_effect=effect_json(effect))


@factory_bp.get("/files")
@login_required
def list_files(workspace_id: uuid.UUID, page_id: uuid.UUID):
    scope = scope_for(workspace_id)
    _page, project = _factory(scope, page_id, Role.VIEWER)
    rows = db_session.execute(
        select(FactoryFile.path, func.length(FactoryFile.content), FactoryFile.updated_at)
        .where(FactoryFile.factory_id == project.page_id)
        .order_by(FactoryFile.path)
    ).all()
    return jsonify(
        files=[{"path": p, "size": size, "updated_at": _iso(at)} for p, size, at in rows]
    )


@factory_bp.get("/files/content")
@login_required
def file_content(workspace_id: uuid.UUID, page_id: uuid.UUID):
    scope = scope_for(workspace_id)
    _page, project = _factory(scope, page_id, Role.VIEWER)
    path = request.args.get("path", "")
    row = db_session.get(FactoryFile, (project.page_id, path)) if path else None
    if row is None:
        raise NotFound("No such file.")
    return jsonify(path=row.path, content=row.content, updated_at=_iso(row.updated_at))
