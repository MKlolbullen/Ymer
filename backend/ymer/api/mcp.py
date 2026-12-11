"""Ymer's MCP gateway endpoint and the tokens that open it (roadmap YM-06-03).

- ``POST /api/mcp``: the MCP endpoint (``ymer.mcp``), for AI clients with a token.
- ``GET|POST /api/workspaces/<id>/mcp-tokens``, ``DELETE .../<token_id>``: a person's
  tokens for that workspace. A workspace owner also sees, and can revoke, everyone's.
"""

import json
import uuid
from datetime import UTC, datetime
from urllib.parse import urlsplit

from flask import Blueprint, Response, current_app, jsonify, request
from pydantic import BaseModel, Field
from sqlalchemy import select
from werkzeug.exceptions import BadRequest, Forbidden, NotFound

import ymer
from ymer import audit, ratelimit
from ymer.api.validation import parse_body
from ymer.api.workspaces import scope_for
from ymer.app import settings_for
from ymer.auth import current_user, login_required
from ymer.db import db_session
from ymer.mcp import PROTOCOL_VERSIONS, TokenRefused, authenticate, handle, issue, token_json
from ymer.models import McpToken, PageType

gateway_bp = Blueprint("mcp_gateway", __name__)
tokens_bp = Blueprint(
    "mcp_tokens", __name__, url_prefix="/workspaces/<uuid:workspace_id>/mcp-tokens"
)

MAX_BODY = 1_000_000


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
    db_session.commit()  # last_used_at, and the audit event
    if answer is None:
        return Response(status=202)
    return _json(answer)


# --- tokens -----------------------------------------------------------------------------


class TokenBody(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    days: int | None = Field(default=None, ge=1, le=365)
    factory_ids: list[uuid.UUID] | None = Field(default=None, max_length=50)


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
    )
    audit.record(
        "mcp.token_create",
        actor=current_user(),
        workspace_id=workspace_id,
        target=("mcp_token", row.id),
        details={"name": row.name, "days": days, "projects": len(factory_ids or [])},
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
