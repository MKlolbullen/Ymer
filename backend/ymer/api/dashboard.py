"""Personal workspace navigation state. All reads are filtered by current page access."""

import uuid
from datetime import UTC, datetime

from flask import Blueprint, jsonify
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from werkzeug.exceptions import Conflict

from ymer.api.pages import page_json
from ymer.api.validation import parse_body
from ymer.api.workspaces import scope_for
from ymer.auth import current_user, login_required
from ymer.db import db_session
from ymer.models import DatabaseRow, DocumentContent, Page, PersonalPage, User
from ymer.permissions import WorkspaceScope

dashboard_bp = Blueprint(
    "dashboard", __name__, url_prefix="/workspaces/<uuid:workspace_id>/dashboard"
)
MAX_FAVOURITES = 100
MAX_RECENTS = 50
DISPLAY_RECENTS = 12


def _personal(scope: WorkspaceScope):
    return select(PersonalPage).where(
        PersonalPage.user_id == scope.user.id,
        PersonalPage.workspace_id == scope.workspace.id,
    )


def _lock_user() -> None:
    # Serializes personal state changes across devices. Does not lock workspace content.
    db_session.execute(select(User.id).where(User.id == current_user().id).with_for_update())


def _entry(scope: WorkspaceScope, page: Page) -> PersonalPage:
    entry = db_session.get(PersonalPage, (scope.user.id, page.id))
    if entry is None:
        entry = PersonalPage(user_id=scope.user.id, page_id=page.id, workspace_id=page.workspace_id)
        db_session.add(entry)
    return entry


def _favourites(scope: WorkspaceScope) -> list[PersonalPage]:
    return list(
        db_session.scalars(
            _personal(scope)
            .where(PersonalPage.favourite_position.is_not(None))
            .order_by(PersonalPage.favourite_position, PersonalPage.page_id)
        )
    )


@dashboard_bp.get("")
@login_required
def get_dashboard(workspace_id: uuid.UUID):
    scope = scope_for(workspace_id)
    visible = {page.id: (page, role) for page, role in scope.visible_pages()}
    entries = list(db_session.scalars(_personal(scope)))
    entries = [entry for entry in entries if entry.page_id in visible]

    def render(entry: PersonalPage) -> dict:
        page, role = visible[entry.page_id]
        return {
            "page": page_json(page, role),
            "opened_at": entry.opened_at.isoformat() if entry.opened_at else None,
        }

    favourites = sorted(
        (entry for entry in entries if entry.favourite_position is not None),
        key=lambda entry: (entry.favourite_position, entry.page_id),
    )
    recents = sorted(
        (entry for entry in entries if entry.opened_at is not None),
        key=lambda entry: (entry.opened_at, entry.page_id),
        reverse=True,
    )
    # A document save can change CRDT content without changing the page title.
    row_times = (
        select(DatabaseRow.database_id, func.max(DatabaseRow.updated_at).label("modified"))
        .where(DatabaseRow.workspace_id == workspace_id)
        .group_by(DatabaseRow.database_id)
        .subquery()
    )
    latest = func.greatest(Page.updated_at, DocumentContent.updated_at, row_times.c.modified)
    modified = db_session.execute(
        select(Page.id, latest.label("modified"))
        .outerjoin(DocumentContent, DocumentContent.page_id == Page.id)
        .outerjoin(row_times, row_times.c.database_id == Page.id)
        .where(Page.workspace_id == workspace_id)
        .order_by(latest.desc(), Page.id)
    )
    recent_changes = []
    for page_id, timestamp in modified:
        if page_id in visible:
            page, role = visible[page_id]
            recent_changes.append(
                {"page": page_json(page, role), "modified_at": timestamp.isoformat()}
            )
            if len(recent_changes) >= DISPLAY_RECENTS:
                break
    return jsonify(
        favourites=[render(entry) for entry in favourites],
        recents=[render(entry) for entry in recents[:DISPLAY_RECENTS]],
        modified=recent_changes,
        page_count=len(visible),
    )


class FavouriteBody(BaseModel):
    favourite: bool


@dashboard_bp.put("/pages/<uuid:page_id>/favourite")
@login_required
def set_favourite(workspace_id: uuid.UUID, page_id: uuid.UUID):
    scope = scope_for(workspace_id)
    page = scope.get_page(page_id)
    body = parse_body(FavouriteBody)
    _lock_user()
    entry = _entry(scope, page)
    if body.favourite and entry.favourite_position is None:
        favourites = _favourites(scope)
        if len(favourites) >= MAX_FAVOURITES:
            raise Conflict("You can keep up to 100 favourites in one workspace.")
        entry.favourite_position = (
            max((item.favourite_position for item in favourites), default=-1) + 1
        )
    elif not body.favourite:
        entry.favourite_position = None
    if entry.favourite_position is None and entry.opened_at is None:
        # A newly constructed, unpinned entry has not been flushed yet.
        if entry in db_session.new:
            db_session.expunge(entry)
        else:
            db_session.delete(entry)
    db_session.commit()
    return "", 204


class FavouriteOrder(BaseModel):
    page_ids: list[uuid.UUID] = Field(max_length=MAX_FAVOURITES)


@dashboard_bp.put("/favourites/order")
@login_required
def order_favourites(workspace_id: uuid.UUID):
    scope = scope_for(workspace_id)
    body = parse_body(FavouriteOrder)
    _lock_user()
    favourites = _favourites(scope)
    visible = {page.id for page, _ in scope.visible_pages()}
    editable = [entry for entry in favourites if entry.page_id in visible]
    by_id = {entry.page_id: entry for entry in editable}
    if len(body.page_ids) != len(by_id) or set(body.page_ids) != set(by_id):
        raise Conflict("Favourites changed. Refresh and try again.")
    # Keep any currently inaccessible favourites in their original slots.
    ordered = iter(body.page_ids)
    for position, entry in enumerate(favourites):
        target = by_id[next(ordered)] if entry.page_id in by_id else entry
        target.favourite_position = position
    db_session.commit()
    return "", 204


@dashboard_bp.post("/pages/<uuid:page_id>/opened")
@login_required
def record_open(workspace_id: uuid.UUID, page_id: uuid.UUID):
    scope = scope_for(workspace_id)
    page = scope.get_page(page_id)
    _lock_user()
    entry = _entry(scope, page)
    entry.opened_at = datetime.now(UTC)
    db_session.flush()
    older = list(
        db_session.scalars(
            _personal(scope)
            .where(PersonalPage.opened_at.is_not(None))
            .order_by(PersonalPage.opened_at.desc(), PersonalPage.page_id)
            .offset(MAX_RECENTS)
        )
    )
    for item in older:
        if item.favourite_position is None:
            db_session.delete(item)
        else:
            item.opened_at = None
    db_session.commit()
    return "", 204


@dashboard_bp.delete("/recents")
@login_required
def clear_recents(workspace_id: uuid.UUID):
    scope = scope_for(workspace_id)
    _lock_user()
    for entry in db_session.scalars(_personal(scope)):
        if entry.favourite_position is None:
            db_session.delete(entry)
        else:
            entry.opened_at = None
    db_session.commit()
    return "", 204
