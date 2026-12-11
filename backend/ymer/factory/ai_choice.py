"""Which AI model a Factory project uses, per role.

- ``plan``: the brief, the architecture and planning change requests (one answer each).
- ``build``: the build agent, which works through the tasks with tools.
- ``review``: the test evaluator and the release reviewer (``ymer.factory.review``).

``default`` is the project's own default: the model for every role not set on its own.

A role set to a catalog id (``ymer.ai.catalog``) uses that model for everyone working on
the factory, so a team gets the same model whoever presses the button. A role left unset
(and no project default) behaves as before: the person's own model from their AI
settings, else the server default; the review roles then use ``YMER_FACTORY_REVIEW_MODEL``
or the model of the build they judge. The value ``default`` pins the server default even
for people with their own model.

Build and review need a model that calls tools: one the catalog marks ``"tools": false``
is refused for them when saved, not when a build starts.
"""

from typing import Any

from flask import current_app
from werkzeug.exceptions import ServiceUnavailable, UnprocessableEntity

from ymer.ai import AiError, AiServices, get_ai
from ymer.ai.catalog import DEFAULT_ID, chat_for_entry, find
from ymer.ai.personal import user_ai
from ymer.app import settings_for
from ymer.models import FactoryProject

ROLES = ("plan", "build", "review")
PROJECT_DEFAULT = "default"  # the key of the project's own default in ai_models
KEYS = (PROJECT_DEFAULT, *ROLES)
TOOL_ROLES = ("build", "review")


def picked(project: FactoryProject, key: str) -> str | None:
    """What was saved for one key (a role, or the project default), nothing inherited."""
    value = (project.ai_models or {}).get(key)
    return value if isinstance(value, str) and value else None


def chosen(project: FactoryProject, role: str) -> str | None:
    """The model a role uses: its own pick, else the project's default, else None."""
    return picked(project, role) or picked(project, PROJECT_DEFAULT)


def clean_choice(body: dict[str, Any]) -> dict[str, str]:
    """A ``{role: id}`` choice from a request, checked against the catalog."""
    settings = settings_for(current_app)
    out: dict[str, str] = {}
    for role, value in body.items():
        if role not in KEYS:
            raise UnprocessableEntity(f"Unknown role {role!r}; use default, plan, build or review.")
        if value is None or value == "":
            continue
        if not isinstance(value, str):
            raise UnprocessableEntity("A model is chosen by its id.")
        if value == DEFAULT_ID:
            out[role] = value
            continue
        entry = find(settings, value)
        if entry is None:
            raise UnprocessableEntity(f"This server does not offer a model called {value!r}.")
        if not entry.tools and role in (*TOOL_ROLES, PROJECT_DEFAULT):
            raise UnprocessableEntity(
                f"{entry.label} cannot call tools, so it cannot build or review. "
                "Pick it for planning only."
            )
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
    """The models this server offers a factory: the default first, then the catalog.

    Each says what its driver can do (``capabilities``, for the picker's badges), whether
    it can build (``tools``) and its price, if the admin gave one."""
    from ymer.ai.catalog import catalog_for, default_entry, default_price
    from ymer.factory.agent import driver_for

    settings = settings_for(current_app)
    chat = get_ai().chat
    first = default_entry(chat)
    if first is not None and chat is not None:
        first["capabilities"] = sorted(driver_for(chat).capabilities)
        first["tools"] = bool(first["capabilities"])
        price = default_price(settings) if chat.name != "fake" else None
        first["price"] = price.public() if price else None
    out = [first] if first else []
    for entry in catalog_for(settings):
        item = entry.public()
        item["capabilities"] = sorted(driver_for(chat_stub(entry)).capabilities)
        out.append(item)
    return out


def chat_stub(entry: Any) -> Any:
    """Enough of a provider for :func:`ymer.factory.agent.driver_for` to pick a driver,
    without reading the key (the picker lists models; it calls none)."""
    from ymer.ai.providers import OpenAICompatibleProvider

    if entry.provider == "anthropic":

        class _Claude:
            name = "anthropic"
            model = entry.model
            tools = entry.tools

        return _Claude()
    stub = OpenAICompatibleProvider(
        model=entry.model, base_url="http://stub", api_key=None, timeout=1, api=entry.api
    )
    stub.tools = entry.tools  # type: ignore[attr-defined]
    return stub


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

    def described(choice: str) -> dict[str, Any]:
        return by_id.get(choice) or {
            "id": choice,
            "label": f"{choice} (no longer offered)",
            "missing": True,
        }

    effective: dict[str, Any] = {}
    for role in ("plan", "build"):
        choice = chosen(project, role)
        effective[role] = described(choice) if choice else (personal or by_id.get(DEFAULT_ID))
    review = chosen(project, "review")
    server_review = settings_for(current_app).factory_review_model
    if review:
        effective["review"] = described(review)
    elif server_review:
        effective["review"] = described(server_review)
    else:
        effective["review"] = {**(effective["build"] or {}), "same_as_build": True}
    return {
        "models": {key: picked(project, key) for key in KEYS},
        "options": offered,
        "effective": effective,
    }
