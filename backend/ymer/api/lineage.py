"""Read-only lineage API; only domain services may create edges."""

import uuid

from flask import Blueprint, jsonify, request
from werkzeug.exceptions import BadRequest

from ymer.api.workspaces import scope_for
from ymer.auth import login_required
from ymer.lineage import edges_for

lineage_bp = Blueprint("lineage", __name__, url_prefix="/workspaces/<uuid:workspace_id>/lineage")


@lineage_bp.get("")
@login_required
def get_lineage(workspace_id: uuid.UUID):
    supplied = [
        (kind, request.args[f"{kind}_id"])
        for kind in ("page", "run", "release", "proposal")
        if f"{kind}_id" in request.args
    ]
    if len(supplied) != 1:
        raise BadRequest("Select exactly one lineage node.")
    kind, raw_id = supplied[0]
    try:
        node_id = uuid.UUID(raw_id)
    except ValueError as exc:
        raise BadRequest("Lineage ID must be a UUID.") from exc
    result = jsonify(**edges_for(scope_for(workspace_id), kind, node_id))
    result.headers["Cache-Control"] = "no-store"
    return result
