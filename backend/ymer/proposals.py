"""Shared proposal services for HTTP requests and fenced Factory workers.

No agent call writes a page. Only review applies a typed operation in the review
transaction. New documents can be initialized before any collab client opens them;
existing live document bodies are deliberately not replaceable in this phase.
"""

import hashlib
import uuid
from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from werkzeug.exceptions import Conflict, Forbidden, NotFound, UnprocessableEntity

from ymer.ai.indexing import mark_dirty
from ymer.content import index_document
from ymer.databases import create_default_schema
from ymer.documents import save_state
from ymer.importing.markdown import markdown_to_state
from ymer.lineage import record_proposal
from ymer.models import AuditEvent, FactoryRun, Page, PageType, Proposal, Role, User
from ymer.pages import next_position
from ymer.permissions import WorkspaceScope


class Draft(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["create_page", "create_database", "rename_page"]
    anchor_page_id: uuid.UUID | None = None
    title: str = Field(min_length=1, max_length=500)
    content_md: str = Field(default="", max_length=50000)


class Review(BaseModel):
    model_config = ConfigDict(extra="forbid")
    comment: str = Field(default="", max_length=2000)
    title: str | None = Field(default=None, min_length=1, max_length=500)
    content_md: str | None = Field(default=None, max_length=50000)


def require_anchor(scope: WorkspaceScope, anchor: uuid.UUID | None) -> Page | None:
    if anchor is None:
        scope.require_workspace_role(Role.EDITOR)
        return None
    return scope.get_page(anchor, Role.EDITOR)


def event(session: Session, proposal: Proposal, actor: User, action: str) -> None:
    session.add(
        AuditEvent(
            action=action,
            actor_id=actor.id,
            workspace_id=proposal.workspace_id,
            target_type="proposal",
            target_id=str(proposal.id),
            details={"kind": proposal.kind, "status": proposal.status},
        )
    )


def validated_payload(draft: Draft) -> dict:
    title = draft.title.strip()
    if not title or not title.isprintable():
        raise UnprocessableEntity("Enter a printable title.")
    if "\x00" in draft.content_md:
        raise UnprocessableEntity("Document content contains an invalid character.")
    if draft.kind != "create_page" and draft.content_md:
        raise UnprocessableEntity("Only document creation accepts Markdown content.")
    if draft.kind == "rename_page" and draft.anchor_page_id is None:
        raise UnprocessableEntity("Select the page to rename.")
    return {"title": title, "content_md": draft.content_md}


def create_proposal(
    scope: WorkspaceScope,
    draft: Draft,
    *,
    run: FactoryRun | None = None,
    call_key: str | None = None,
) -> Proposal:
    session = scope.session
    anchor = require_anchor(scope, draft.anchor_page_id)
    payload = validated_payload(draft)
    if run is not None:
        if run.started_by_id != scope.user.id:
            raise Forbidden("The run actor does not match.")
        scope.get_page(run.factory_id, Role.EDITOR)
        if draft.kind != "create_page" or draft.anchor_page_id != run.factory_id:
            raise Forbidden("Factory may only propose a new document inside its own project.")
        if call_key is None:
            raise Forbidden("The agent call must have an identity.")
        existing = session.scalar(
            select(Proposal).where(Proposal.source_run_id == run.id, Proposal.call_key == call_key)
        )
        if existing is not None:
            if existing.payload != payload:
                raise Conflict("This tool call already has a different proposal.")
            return existing
        count = session.scalar(
            select(func.count()).select_from(Proposal).where(Proposal.source_run_id == run.id)
        )
        if count >= 20:
            raise Conflict("A Factory run can submit at most 20 proposals.")
    proposal = Proposal(
        workspace_id=scope.workspace.id,
        anchor_page_id=draft.anchor_page_id,
        kind=draft.kind,
        payload=payload,
        expected_title=anchor.title if draft.kind == "rename_page" and anchor else None,
        actor_id=scope.user.id,
        source_run_id=run.id if run else None,
        call_key=call_key,
        status="pending",
    )
    session.add(proposal)
    session.flush()
    event(session, proposal, scope.user, "proposal.created")
    return proposal


def propose_factory_document(
    session: Session, run: FactoryRun, call_id: str, data: dict
) -> Proposal:
    actor = (
        session.get(User, run.started_by_id, populate_existing=True) if run.started_by_id else None
    )
    factory = session.get(Page, run.factory_id)
    if actor is None or not actor.is_active or factory is None:
        raise Forbidden("The initiating account or project is unavailable.")
    scope = WorkspaceScope.load(session, actor, factory.workspace_id)
    draft = Draft(
        kind="create_page",
        anchor_page_id=factory.id,
        title=data["title"],
        content_md=data["content_md"],
    )
    return create_proposal(
        scope, draft, run=run, call_key=hashlib.sha256(call_id.encode()).hexdigest()
    )


def require_review_access(scope: WorkspaceScope, proposal: Proposal) -> None:
    if proposal.workspace_id != scope.workspace.id:
        raise NotFound("Proposal not found.")
    require_anchor(scope, proposal.anchor_page_id)
    if proposal.source_run_id is not None:
        run = scope.session.get(FactoryRun, proposal.source_run_id)
        if run is None:
            raise NotFound("Proposal not found.")
        scope.get_page(run.factory_id, Role.EDITOR)
    if proposal.result_page_id is not None:
        scope.get_page(proposal.result_page_id)


def review_proposal(
    scope: WorkspaceScope,
    proposal: Proposal,
    review: Review,
    *,
    accept: bool,
    version_interval: int,
) -> Proposal:
    session = scope.session
    require_review_access(scope, proposal)
    status = "accepted" if accept else "rejected"
    if proposal.status != "pending":
        if proposal.status == status and review.title is None and review.content_md is None:
            return proposal
        raise Conflict("This proposal has already been reviewed.")
    if not accept and (review.title is not None or review.content_md is not None):
        raise UnprocessableEntity("Rejected proposals cannot be edited.")
    if "\x00" in review.comment:
        raise UnprocessableEntity("Review comment contains an invalid character.")
    if accept:
        # Re-evaluate the initiating actor as well as the reviewer, including source project.
        actor = (
            session.get(User, proposal.actor_id, populate_existing=True)
            if proposal.actor_id
            else None
        )
        if actor is None or not actor.is_active:
            raise Forbidden("The initiating account is no longer active.")
        original_scope = WorkspaceScope.load(session, actor, scope.workspace.id)
        require_review_access(original_scope, proposal)
        payload = validated_payload(
            Draft(
                kind=proposal.kind,
                anchor_page_id=proposal.anchor_page_id,
                title=review.title if review.title is not None else proposal.payload["title"],
                content_md=(
                    review.content_md
                    if review.content_md is not None
                    else proposal.payload["content_md"]
                ),
            )
        )
        if proposal.kind == "rename_page":
            page = session.get(
                Page, proposal.anchor_page_id, with_for_update=True, populate_existing=True
            )
            if page is None or page.title != proposal.expected_title:
                raise Conflict("The page title changed after this proposal. Create a new proposal.")
            page.title = payload["title"]
        else:
            page = Page(
                workspace_id=scope.workspace.id,
                parent_id=proposal.anchor_page_id,
                type=PageType.DOCUMENT if proposal.kind == "create_page" else PageType.DATABASE,
                title=payload["title"],
                position=next_position(session, scope.workspace.id, proposal.anchor_page_id),
                created_by_id=scope.user.id,
            )
            session.add(page)
            session.flush()
            if page.type is PageType.DATABASE:
                create_default_schema(session, page)
            elif payload["content_md"]:
                state = markdown_to_state(payload["content_md"]).state
                save_state(
                    session,
                    page.id,
                    state,
                    user_id=scope.user.id,
                    version_interval=version_interval,
                )
                index_document(session, page, state)
        mark_dirty(session, [page.id])
        proposal.result_page_id = page.id
        # Preserve the original agent/human draft for provenance and call replay.
        proposal.reviewed_payload = payload
    proposal.status = status
    proposal.reviewer_id = scope.user.id
    proposal.review_note = review.comment.strip() or None
    proposal.reviewed_at = datetime.now(UTC)
    event(session, proposal, scope.user, f"proposal.{status}")
    if accept:
        record_proposal(session, proposal)
    return proposal
