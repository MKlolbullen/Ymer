"""Workspace presence and explicit public document snapshots."""

import secrets
import uuid
from datetime import UTC, datetime, timedelta

from flask import Blueprint, jsonify
from sqlalchemy import select, update
from werkzeug.exceptions import BadRequest, NotFound

from ymer import audit
from ymer.api.workspaces import scope_for
from ymer.auth import current_user, login_required
from ymer.content import outline
from ymer.db import db_session
from ymer.models import DocumentContent, Page, PageType, Role, User, WorkspaceMember

polish_bp = Blueprint("polish", __name__)
PRESENCE_TTL = timedelta(seconds=45)
SHARE_PATH = "/workspaces/<uuid:workspace_id>/pages/<uuid:page_id>/public-share"


def _no_cache(**body):
    response = jsonify(**body)
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Robots-Tag"] = "noindex, nofollow"
    return response


@polish_bp.post("/workspaces/<uuid:workspace_id>/presence")
@login_required
def presence(workspace_id: uuid.UUID):
    scope = scope_for(workspace_id)
    scope.require_workspace_role(Role.VIEWER)
    now = datetime.now(UTC)
    db_session.execute(
        update(WorkspaceMember)
        .where(
            WorkspaceMember.workspace_id == workspace_id,
            WorkspaceMember.user_id == current_user().id,
        )
        .values(last_seen_at=now)
    )
    members = db_session.execute(
        select(User.id, User.display_name)
        .join(WorkspaceMember, WorkspaceMember.user_id == User.id)
        .where(
            WorkspaceMember.workspace_id == workspace_id,
            WorkspaceMember.last_seen_at >= now - PRESENCE_TTL,
            User.is_active.is_(True),
        )
        .order_by(User.display_name, User.id)
    ).all()
    db_session.commit()
    return _no_cache(members=[{"id": str(uid), "display_name": name} for uid, name in members])


def _owned_document(workspace_id: uuid.UUID, page_id: uuid.UUID) -> Page:
    scope = scope_for(workspace_id)
    scope.require_workspace_role(Role.OWNER)
    page = scope.get_page(page_id)
    if page.type is not PageType.DOCUMENT:
        raise BadRequest("Only documents can be published.")
    return page


def _share(page: Page):
    if not page.public_token:
        return None
    return {
        "token": page.public_token,
        "title": page.public_title,
        "content": page.public_content,
    }


@polish_bp.get(SHARE_PATH)
@login_required
def get_share(workspace_id: uuid.UUID, page_id: uuid.UUID):
    return _no_cache(share=_share(_owned_document(workspace_id, page_id)))


@polish_bp.post(SHARE_PATH)
@login_required
def publish(workspace_id: uuid.UUID, page_id: uuid.UUID):
    page = _owned_document(workspace_id, page_id)
    # Freeze the currently stored state; later private edits do not affect the snapshot.
    stored = db_session.get(DocumentContent, page.id)
    page.public_token = secrets.token_urlsafe(32)
    page.public_title = page.title
    page.public_content = outline(stored.state if stored else None, page.type)
    audit.record(
        "page.publish", actor=current_user(), workspace_id=workspace_id, target=("page", page.id)
    )
    db_session.commit()
    return _no_cache(share=_share(page))


@polish_bp.delete(SHARE_PATH)
@login_required
def revoke(workspace_id: uuid.UUID, page_id: uuid.UUID):
    page = _owned_document(workspace_id, page_id)
    page.public_token = None
    page.public_title = None
    page.public_content = None
    audit.record(
        "page.unpublish", actor=current_user(), workspace_id=workspace_id, target=("page", page.id)
    )
    db_session.commit()
    return _no_cache(share=None)


@polish_bp.get("/public/<token>")
def public_document(token: str):
    if len(token) != 43:
        raise NotFound("Shared document not found.")
    page = db_session.scalar(select(Page).where(Page.public_token == token))
    if page is None:
        raise NotFound("Shared document not found.")
    return _no_cache(title=page.public_title, content=page.public_content)
