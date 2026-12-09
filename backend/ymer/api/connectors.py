"""The MCP connectors this server offers Factory builds, and a check that one answers.

Nothing here returns a header value, the variable that holds it or the server's path.
"""

import time

from flask import Blueprint, current_app, jsonify
from werkzeug.exceptions import NotFound

from ymer import audit
from ymer.api.ai import ai_endpoint
from ymer.app import settings_for
from ymer.auth import current_user, login_required
from ymer.factory.mcp import ConnectorError, connectors_for, find_connector
from ymer.factory.mcp.client import PARTIAL_CATALOG, McpClient, McpError
from ymer.factory.runtime.run_tools import approved

bp = Blueprint("connectors", __name__, url_prefix="/ai/connectors")


@bp.get("")
@login_required
def list_connectors():
    return jsonify(connectors=[c.public() for c in connectors_for(settings_for(current_app))])


@bp.post("/<connector_id>/check")
@ai_endpoint
def check_connector(connector_id: str):
    """Connect, list the tools, and say which ones a build could call."""
    connector = find_connector(settings_for(current_app), connector_id)
    if connector is None:
        raise NotFound("This server does not offer that connector.")
    started = time.monotonic()
    result: dict = {"id": connector.id, "label": connector.label}
    try:
        with McpClient(
            connector.url, headers=connector.headers(), timeout=connector.timeout
        ) as client:
            client.initialize()
            tools = client.list_tools()
            complete = client.complete
        allowed = [t.name for t in tools if approved(connector, t)]
        hidden = len(tools) - len(allowed)
        message = (
            f"Connected. Builds may call {len(allowed)} of its {len(tools)} tools."
            if allowed
            else "Connected, but none of its tools are approved for builds."
        )
        if not complete:
            message += f" {PARTIAL_CATALOG}"
        result |= {"ok": bool(allowed), "tools": allowed, "hidden": hidden, "message": message}
    except (McpError, ConnectorError) as exc:
        result |= {"ok": False, "tools": [], "hidden": 0, "message": str(exc)}
    result["seconds"] = round(time.monotonic() - started, 2)
    audit.record(
        "ai.connector_check",
        actor=current_user(),
        details={"connector_id": connector.id, "ok": result["ok"]},
        commit=True,
    )
    return jsonify(result)
