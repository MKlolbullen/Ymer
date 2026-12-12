"""Ymer's MCP gateway endpoint and the tokens that open it (roadmap YM-06-03).

- ``POST /api/mcp``: the MCP endpoint (``ymer.mcp``), for AI clients with a token.
- ``GET|POST /api/workspaces/<id>/mcp-tokens``, ``DELETE .../<token_id>``: a person's
  tokens for that workspace. A workspace owner also sees, and can revoke, everyone's.
- ``GET /api/workspaces/<id>/mcp-requests``, ``POST .../<request_id>/decision``: what AI
  tools asked for with write tokens (``ymer.mcp_write``), and a person's answer. Only a
  signed-in person reviews; a token never can.
"""

import json
import uuid
from datetime import UTC, datetime
from typing import Literal
from urllib.parse import urlsplit

from flask import Blueprint, Response, current_app, jsonify, request
from pydantic import BaseModel, Field
from sqlalchemy import select
from werkzeug.exceptions import BadRequest, Conflict, Forbidden, NotFound

import ymer
from ymer import audit, ratelimit
from ymer.api.validation import parse_body
from ymer.api.workspaces import scope_for
from ymer.app import settings_for
from ymer.auth import current_user, login_required
from ymer.db import db_session
from ymer.mcp import PROTOCOL_VERSIONS, TokenRefused, authenticate, handle, issue, token_json
from ymer.mcp_write import _active_run, apply_patch, apply_task_update, request_json
from ymer.models import FactoryProject, McpRequest, McpToken, PageType, Role, User

gateway_bp = Blueprint("mcp_gateway", __name__)
tokens_bp = Blueprint(
    "mcp_tokens", __name__, url_prefix="/workspaces/<uuid:workspace_id>/mcp-tokens"
)
requests_bp = Blueprint(
    "mcp_requests", __name__, url_prefix="/workspaces/<uuid:workspace_id>/mcp-requests"
)

MAX_BODY = 1_000_000
MAX_LISTED = 200  # requests in one listing


def _json(data: dict, status: int = 200, **headers: str) -> Response:
    response = jsonify(data)
    response.status_code = status
    for key, value in headers.items():
        response.headers[key.replace("_", "-")] = value
    return response


def _origin_allowed(origin: str | None) -> bool:
    """MCP servers must check Origin (DNS rebinding): a browser page may only call from
    Ymer's own origins. Clients outside a browser send none."""
    if not origin:
        return True
    settings = settings_for(current_app)
    allowed = {o.rstrip("/") for o in settings.cors_origins}
    if settings.public_url:
        parts = urlsplit(settings.public_url)
        allowed.add(f"{parts.scheme}://{parts.netloc}")
    return origin.rstrip("/") in allowed


@gateway_bp.route("/mcp", methods=["GET", "DELETE"])
def mcp_no_stream():
    if not settings_for(current_app).mcp_gateway:
        raise NotFound()
    # Stateless server: no stream to open, no session to end.
    return _json({"error": "This MCP server only answers POST."}, 405, Allow="POST")


@gateway_bp.post("/mcp")
def mcp_endpoint():
    settings = settings_for(current_app)
    if not settings.mcp_gateway:
        raise NotFound()
    if not _origin_allowed(request.headers.get("Origin")):
        raise Forbidden("This origin may not call Ymer's MCP server.")
    asked = request.headers.get("MCP-Protocol-Version")
    if asked and asked not in PROTOCOL_VERSIONS:
        raise BadRequest(f"Unsupported MCP-Protocol-Version {asked!r}.")
    if (request.content_length or 0) > MAX_BODY:
        raise BadRequest("The request is too large.")
    try:
        caller = authenticate(db_session, request.headers.get("Authorization"))
    except TokenRefused as exc:
        db_session.rollback()
        return _json(
            {"jsonrpc": "2.0", "id": None, "error": {"code": -32001, "message": str(exc)}},
            401,
            WWW_Authenticate='Bearer realm="ymer-mcp"',
        )
    ratelimit.hit(
        "mcp",
        str(caller.token.id),
        settings.mcp_rate_limit,
        60,
        "Too many MCP calls with this token. Slow down and try again.",
    )
    try:
        message = json.loads(request.get_data(cache=False) or b"null")
    except ValueError:
        db_session.rollback()
        return _json(
            {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error."}},
            400,
        )
    if isinstance(message, list):
        db_session.rollback()
        return _json(
            {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32600, "message": "Batches are not supported."},
            },
            400,
        )
    answer = handle(caller, message, ymer.__version__)
    if isinstance(message, dict) and message.get("method") == "tools/call":
        params = message.get("params") if isinstance(message.get("params"), dict) else {}
        failed = answer is None or "error" in answer or answer["result"].get("isError")
        audit.record(
            "mcp.tool_call",
            actor=caller.user,
            workspace_id=caller.token.workspace_id,
            target=("mcp_token", caller.token.id),
            details={"tool": str(params.get("name"))[:60], "ok": not failed},
        )
    db_session.commit()  # last_used_at, the call's requests, and the audit event
    if caller.after_commit and settings.factory_run_inline:
        from ymer.factory.runner import start_checks_inline

        for kind, item_id in caller.after_commit:
            if kind == "checks":
                start_checks_inline(current_app._get_current_object(), item_id)
    if answer is None:
        return Response(status=202)
    return _json(answer)


# --- tokens -----------------------------------------------------------------------------


class TokenBody(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    days: int | None = Field(default=None, ge=1, le=365)
    factory_ids: list[uuid.UUID] | None = Field(default=None, max_length=50)
    # "write" lets the client ask for changes, which a person applies (ymer.mcp_write).
    scope: Literal["read", "write"] = "read"


@tokens_bp.get("")
@login_required
def list_tokens(workspace_id: uuid.UUID):
    scope = scope_for(workspace_id)
    query = select(McpToken).where(McpToken.workspace_id == workspace_id)
    if not scope.is_owner:
        query = query.where(McpToken.user_id == current_user().id)
    rows = db_session.scalars(query.order_by(McpToken.created_at.desc())).all()
    settings = settings_for(current_app)
    return jsonify(
        enabled=settings.mcp_gateway,
        max_days=settings.mcp_token_days,
        tokens=[token_json(r) | {"mine": r.user_id == current_user().id} for r in rows],
    )


@tokens_bp.post("")
@login_required
def create_token(workspace_id: uuid.UUID):
    settings = settings_for(current_app)
    if not settings.mcp_gateway:
        raise NotFound("The MCP gateway is turned off on this server.")
    body = parse_body(TokenBody)
    scope = scope_for(workspace_id)
    if body.scope == "write":
        scope.require_workspace_role(Role.EDITOR)
    factory_ids = None
    if body.factory_ids:
        factory_ids = []
        for fid in dict.fromkeys(body.factory_ids):
            page = scope.get_page(fid)  # 404 when the person cannot see it
            if page.type is not PageType.FACTORY:
                raise BadRequest("Only Factory projects can be chosen.")
            factory_ids.append(fid)
    days = min(body.days or settings.mcp_token_days, settings.mcp_token_days)
    row, token = issue(
        db_session,
        user=current_user(),
        workspace_id=workspace_id,
        name=body.name.strip(),
        days=days,
        factory_ids=factory_ids,
        scope=body.scope,
    )
    audit.record(
        "mcp.token_create",
        actor=current_user(),
        workspace_id=workspace_id,
        target=("mcp_token", row.id),
        details={
            "name": row.name,
            "days": days,
            "projects": len(factory_ids or []),
            "scope": row.scope,
        },
    )
    db_session.commit()
    db_session.refresh(row)
    return jsonify(token=token_json(row) | {"mine": True}, secret=token), 201


@tokens_bp.delete("/<uuid:token_id>")
@login_required
def revoke_token(workspace_id: uuid.UUID, token_id: uuid.UUID):
    scope = scope_for(workspace_id)
    row = db_session.get(McpToken, token_id)
    if row is None or row.workspace_id != workspace_id:
        raise NotFound("Token not found.")
    if row.user_id != current_user().id and not scope.is_owner:
        raise NotFound("Token not found.")
    if row.revoked_at is None:
        row.revoked_at = datetime.now(UTC)
        audit.record(
            "mcp.token_revoke",
            actor=current_user(),
            workspace_id=workspace_id,
            target=("mcp_token", row.id),
            details={"name": row.name},
        )
    db_session.commit()
    return jsonify(token=token_json(row) | {"mine": row.user_id == current_user().id})


# --- requests from write tokens ---------------------------------------------------------


def _person(user_id: uuid.UUID | None) -> dict | None:
    user = db_session.get(User, user_id) if user_id else None
    return {"id": str(user.id), "display_name": user.display_name} if user else None


def _visible(scope, row: McpRequest, minimum: Role = Role.VIEWER):
    """The request's project page when the person may see it with ``minimum``; else 404
    (or 403 when they see it but may not change it). A task update shows a task's title
    and detail, so it also needs read access to the Tasks database itself, which a nearer
    page grant can take away from someone who sees the project."""
    page = scope.get_page(row.factory_id, minimum)
    if row.kind == "task_update":
        project = db_session.get(FactoryProject, row.factory_id)
        if project is None or project.tasks_page_id is None:
            raise NotFound()
        scope.get_page(project.tasks_page_id)
    return page


def _request_out(row: McpRequest, page) -> dict:
    out = request_json(row)
    out["payload"] = row.payload
    out["project_title"] = page.title
    out["requested_by"] = _person(row.user_id)
    out["reviewed_by"] = _person(row.reviewer_id)
    token = db_session.get(McpToken, row.token_id) if row.token_id else None
    out["token_name"] = token.name if token else None
    return out


@requests_bp.get("")
@login_required
def list_requests(workspace_id: uuid.UUID):
    scope = scope_for(workspace_id)
    status = request.args.get("status")
    query = select(McpRequest).where(McpRequest.workspace_id == workspace_id)
    if status:
        query = query.where(McpRequest.status == status)
    query = query.order_by(McpRequest.created_at.desc(), McpRequest.id)
    # Requests on projects this person cannot see are skipped before counting, so
    # they never crowd out the ones the person can review.
    out: list[dict] = []
    offset = 0
    while len(out) < MAX_LISTED:
        rows = db_session.scalars(query.offset(offset).limit(MAX_LISTED)).all()
        if not rows:
            break
        offset += len(rows)
        for row in rows:
            try:
                page = _visible(scope, row)
            except (NotFound, Forbidden):
                continue
            out.append(_request_out(row, page))
            if len(out) == MAX_LISTED:
                break
    return jsonify(requests=out)


class DecisionBody(BaseModel):
    decision: Literal["apply", "reject"]
    note: str = Field(default="", max_length=2000)


@requests_bp.post("/<uuid:request_id>/decision")
@login_required
def decide_request(workspace_id: uuid.UUID, request_id: uuid.UUID):
    scope = scope_for(workspace_id)
    body = parse_body(DecisionBody)
    row = db_session.get(McpRequest, request_id, with_for_update=True)
    if row is None or row.workspace_id != workspace_id:
        raise NotFound("Request not found.")
    try:
        page = _visible(scope, row)
    except (NotFound, Forbidden) as exc:
        raise NotFound("Request not found.") from exc
    # Applying changes the project, so it takes the editor role, as in the UI.
    _visible(scope, row, Role.EDITOR)
    if row.status != "pending":
        raise Conflict(f"This request is already {row.status}.")
    project = db_session.get(FactoryProject, row.factory_id)
    user = current_user()
    note = body.note.strip() or None
    if body.decision == "reject":
        row.status = "rejected"
    elif row.kind == "approval":
        # A yes is recorded, nothing more: the person releases or deploys with the usual
        # buttons, which keep every gate (checks, billing, sign-off).
        row.status = "applied"
        row.result = {"approved": True}
    elif row.kind in ("task_update", "patch"):
        db_session.execute(
            select(FactoryProject.page_id)
            .where(FactoryProject.page_id == row.factory_id)
            .with_for_update()
        )
        if _active_run(db_session, project) is not None:
            raise Conflict("A build is running. Apply this once it has finished.")
        if row.kind == "task_update":
            # Changing a task is a row edit: it takes the editor role on the Tasks
            # database itself, as editing the row in the UI does.
            if project.tasks_page_id is not None:
                scope.get_page(project.tasks_page_id, Role.EDITOR)
            try:
                row.result = apply_task_update(db_session, project, row)
                row.status = "applied"
            except ValueError as exc:
                raise Conflict(str(exc)) from exc
        else:
            result = apply_patch(db_session, project, row)
            row.result = {**(row.result or {}), **result}
            row.status = "failed" if result["conflicts"] else "applied"
    else:
        raise Conflict("This request needs no review.")
    row.reviewer_id, row.review_note, row.reviewed_at = user.id, note, datetime.now(UTC)
    audit.record(
        "mcp.request_review",
        actor=user,
        workspace_id=workspace_id,
        target=("mcp_request", row.id),
        details={"kind": row.kind, "status": row.status, "factory": str(row.factory_id)},
    )
    db_session.commit()
    return jsonify(request=_request_out(row, page))
