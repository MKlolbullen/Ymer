"""The AI models this server offers Factory projects, and a check that one can build.

Nothing here returns a key, the variable that holds it or a self-hosted server's URL.
"""

import time

from flask import Blueprint, current_app, jsonify
from werkzeug.exceptions import NotFound, ServiceUnavailable

from ymer import audit
from ymer.ai import get_ai
from ymer.ai.catalog import DEFAULT_ID, chat_for_entry, find
from ymer.api.ai import ai_endpoint
from ymer.app import settings_for
from ymer.auth import current_user, login_required
from ymer.factory.agent import check_tools
from ymer.factory.ai_choice import options

bp = Blueprint("ai_models", __name__, url_prefix="/ai/models")


@bp.get("")
@login_required
def list_models():
    return jsonify(models=options())


@bp.post("/<model_id>/check")
@ai_endpoint
def check_model(model_id: str):
    """Ask the model for one tool call: whether a build could run on it, and how fast."""
    chat = get_ai().chat
    if chat is None:  # AI off turns off every model, not only the default
        raise ServiceUnavailable("AI features are turned off on this server.")
    if model_id != DEFAULT_ID:
        entry = find(settings_for(current_app), model_id)
        if entry is None:
            raise NotFound("This server does not offer that model.")
        chat = chat_for_entry(entry, settings_for(current_app))
    started = time.monotonic()
    result = check_tools(chat)
    result["seconds"] = round(time.monotonic() - started, 2)
    result |= {"id": model_id, "provider": chat.name, "model": chat.model}
    audit.record(
        "ai.model_check",
        actor=current_user(),
        details={"model_id": model_id, "ok": result["ok"]},
        commit=True,
    )
    return jsonify(result)
