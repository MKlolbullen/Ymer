"""Which AI model a Factory project uses, per role.

- ``plan``: the brief, the architecture and planning change requests (one answer each).
- ``build``: the build agent, which works through the tasks with tools.

A role set to a catalog id (``ymer.ai.catalog``) uses that model for everyone working on
the factory, so a team gets the same model whoever presses the button. A role left unset
behaves as before: the person's own model from their AI settings, else the server default.
``default`` pins the server default even for people with their own model.
"""

from typing import Any

from flask import current_app
from werkzeug.exceptions import ServiceUnavailable, UnprocessableEntity

from ymer.ai import AiError, AiServices, get_ai
from ymer.ai.catalog import DEFAULT_ID, chat_for_entry, find
from ymer.ai.personal import user_ai
from ymer.app import settings_for
from ymer.models import FactoryProject

ROLES = ("plan", "build")


def chosen(project: FactoryProject, role: str) -> str | None:
    value = (project.ai_models or {}).get(role)
    return value if isinstance(value, str) and value else None


def clean_choice(body: dict[str, Any]) -> dict[str, str]:
    """A ``{role: id}`` choice from a request, checked against the catalog."""
    settings = settings_for(current_app)
    out: dict[str, str] = {}
    for role, value in body.items():
        if role not in ROLES:
            raise UnprocessableEntity(f"Unknown role {role!r}; use plan or build.")
        if value is None or value == "":
            continue
        if not isinstance(value, str):
            raise UnprocessableEntity("A model is chosen by its id.")
        if value != DEFAULT_ID and find(settings, value) is None:
            raise UnprocessableEntity(f"This server does not offer a model called {value!r}.")
        out[role] = value
    return out


def factory_ai(project: FactoryProject, role: str) -> AiServices:
    """The AI services for one role of this factory (inside a request)."""
    base = get_ai()
    choice = chosen(project, role)
    if choice is None or base.chat is None:
        return user_ai()
    if choice == DEFAULT_ID:
        return base
    entry = find(settings_for(current_app), choice)
    if entry is None:
        raise ServiceUnavailable(
            f"The model {choice!r} picked for this factory is no longer offered on this "
            "server. Pick another one under AI models."
        )
    try:
        chat = chat_for_entry(entry, settings_for(current_app))
    except AiError as exc:
        raise ServiceUnavailable(str(exc)) from exc
    return AiServices(chat=chat, embedder=base.embedder)


def options() -> list[dict[str, Any]]:
    """The models this server offers a factory: the default first, then the catalog."""
    from ymer.ai.catalog import catalog_for, default_entry

    first = default_entry(get_ai().chat)
    return ([first] if first else []) + [e.public() for e in catalog_for(settings_for(current_app))]


def ai_json(project: FactoryProject) -> dict[str, Any]:
    """The factory's model choice and, per role, the model a build would use now."""
    from ymer.ai.catalog import PROVIDER_LABELS
    from ymer.auth import current_user
    from ymer.db import db_session
    from ymer.models.user import UserAiProfile

    offered = options()
    by_id = {o["id"]: o for o in offered}
    user = current_user()
    personal = None
    if user.ai_local_provider_id and get_ai().chat is not None:
        personal = by_id.get(user.ai_local_provider_id) or {
            "id": user.ai_local_provider_id,
            "label": "Your local model (no longer offered)",
            "missing": True,
        }
    elif user.ai_provider and get_ai().chat is not None:
        profile = db_session.get(UserAiProfile, (user.id, user.ai_provider))
        if profile is not None:
            personal = {
                "id": None,
                "label": f"Your model ({profile.model})",
                "provider": profile.provider,
                "provider_label": PROVIDER_LABELS.get(profile.provider, profile.provider),
                "model": profile.model,
            }
    effective: dict[str, Any] = {}
    for role in ROLES:
        choice = chosen(project, role)
        if choice is not None:
            effective[role] = by_id.get(choice) or {
                "id": choice,
                "label": f"{choice} (no longer offered)",
                "missing": True,
            }
        else:
            effective[role] = personal or by_id.get(DEFAULT_ID)
    return {
        "models": {role: chosen(project, role) for role in ROLES},
        "options": offered,
        "effective": effective,
    }
