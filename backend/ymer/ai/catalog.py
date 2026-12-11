"""Models the installation offers by name, so a Factory project can pick its own.

The server's default chat model (``YMER_AI_PROVIDER``) is always offered as ``default``.
``YMER_AI_MODELS`` adds more, as a JSON list::

    [
      {"id": "gpt", "label": "GPT-5.5 (OpenAI)", "provider": "openai",
       "model": "gpt-5.5", "api_key_env": "OPENAI_API_KEY"},
      {"id": "gemini", "provider": "gemini", "model": "gemini-3-pro",
       "api_key_env": "GEMINI_API_KEY"},
      {"id": "local", "label": "Qwen on our GPU box", "provider": "openai-compatible",
       "model": "qwen3-coder", "base_url": "http://gpu.internal:11434/v1"}
    ]

- ``provider``: ``anthropic``, ``openai``, ``xai``, ``gemini``, ``venice`` (their hosted
  APIs), or ``openai-compatible`` for any other server with an OpenAI-style
  ``/chat/completions`` (Ollama, vLLM, LM Studio, gateways), which needs ``base_url``.
- ``api_key_env`` names the environment variable that holds the key. The key itself never
  sits in the list, in the database or in any answer to the browser. A hosted provider
  needs one, and a missing variable stops the server at start, not a build hours later.
- ``local`` is a first-class administrator-configured inference endpoint using the
  OpenAI-compatible API. Optional ``embed_model`` names a model for the shared index.
- ``effort`` (Claude only) and ``max_output_tokens`` (per model reply) are optional.
- ``api`` (``openai`` and ``openai-compatible`` only): ``chat`` (the default) talks
  ``/chat/completions``; ``responses`` talks OpenAI's Responses API (``/responses``), which
  the Codex models need (docs/engineering/adr/0001-codex-driver.md).
- ``tools``: ``false`` marks a model that cannot call tools. It can still plan, but is
  never offered for builds or the review roles.
- ``price``: US dollars per million tokens, with where the figures came from, for the
  usage ledger's cost estimates (``ymer.factory.usage``)::

      "price": {"input": 2, "output": 8, "cache_read": 0.2,
                "source": "the provider's pricing page, read 2026-12-11"}

  (illustrative figures: copy the real ones from the provider).

  ``cache_read`` and ``cache_write`` default to the input price. A model without a price
  has an unknown cost: reports say so instead of counting it as free.

Builds need a model that calls tools; ``POST /api/ai/models/<id>/check`` asks the model
for one tool call, so an admin can see a model works before a project relies on it.
"""

import json
import os
import re
from dataclasses import dataclass
from typing import Any

from ymer.ai.local import LocalProvider, normalize_url
from ymer.ai.providers import (
    ENDPOINTS,
    AiError,
    AnthropicProvider,
    ChatProvider,
    OpenAICompatibleProvider,
)
from ymer.config import Settings

DEFAULT_ID = "default"
COMPATIBLE = "openai-compatible"
LOCAL = "local"
PROVIDERS = (*ENDPOINTS, COMPATIBLE, LOCAL)
_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
_ENV = re.compile(r"^[A-Z_][A-Z0-9_]{0,99}$")
_FIELDS = {
    "id",
    "label",
    "provider",
    "model",
    "base_url",
    "api_key_env",
    "effort",
    "max_output_tokens",
    "embed_model",
    "api",
    "tools",
    "price",
}
APIS = ("chat", "responses")
_PRICE_FIELDS = ("input", "output", "cache_read", "cache_write")
PROVIDER_LABELS = {
    "anthropic": "Anthropic",
    "openai": "OpenAI",
    "xai": "xAI",
    "gemini": "Google Gemini",
    "venice": "Venice",
    COMPATIBLE: "OpenAI-compatible",
    LOCAL: "Local",
    "fake": "Demo",
}


class CatalogError(ValueError):
    """``YMER_AI_MODELS`` is not valid; the message says which entry and why."""


@dataclass(frozen=True)
class Price:
    """US dollars per million tokens, and where the figures came from."""

    input: float
    output: float
    cache_read: float
    cache_write: float
    source: str

    def cost(self, *, input: int, output: int, cache_read: int, cache_write: int) -> float:
        return (
            input * self.input
            + output * self.output
            + cache_read * self.cache_read
            + cache_write * self.cache_write
        ) / 1_000_000

    def public(self) -> dict[str, Any]:
        return {
            "input": self.input,
            "output": self.output,
            "cache_read": self.cache_read,
            "cache_write": self.cache_write,
            "source": self.source,
        }


def parse_price(raw: Any, where: str) -> Price:
    """A ``price`` object, checked. Raises :class:`CatalogError`."""
    if not isinstance(raw, dict):
        raise CatalogError(f"{where}: price must be an object.")
    unknown = sorted(set(raw) - {*_PRICE_FIELDS, "source"})
    if unknown:
        raise CatalogError(f"{where}: price has unknown field(s): {', '.join(unknown)}.")
    values: dict[str, float] = {}
    for key in _PRICE_FIELDS:
        value = raw.get(key)
        if value is None and key in ("cache_read", "cache_write"):
            continue
        if isinstance(value, bool) or not isinstance(value, int | float) or not 0 <= value < 10_000:
            raise CatalogError(
                f"{where}: price.{key} must be US dollars per million tokens (0-10000)."
            )
        values[key] = float(value)
    source = raw.get("source")
    if not isinstance(source, str) or not source.strip():
        raise CatalogError(f"{where}: price needs a source (where the figures came from).")
    return Price(
        input=values["input"],
        output=values["output"],
        cache_read=values.get("cache_read", values["input"]),
        cache_write=values.get("cache_write", values["input"]),
        source=source.strip()[:200],
    )


@dataclass(frozen=True)
class ModelEntry:
    id: str
    label: str
    provider: str
    model: str
    base_url: str | None = None
    api_key_env: str | None = None
    effort: str | None = None
    max_output_tokens: int | None = None
    embed_model: str | None = None
    api: str = "chat"
    tools: bool = True
    price: Price | None = None

    def public(self) -> dict[str, Any]:
        """What the browser may see: no key, no variable name, no internal URL."""
        return {
            "id": self.id,
            "label": self.label,
            "provider": self.provider,
            "provider_label": PROVIDER_LABELS.get(self.provider, self.provider),
            "model": self.model,
            **({"embed_model": self.embed_model} if self.provider == LOCAL else {}),
            **({"api": self.api} if self.api != "chat" else {}),
            "tools": self.tools,
            "price": self.price.public() if self.price else None,
        }


def parse_catalog(raw: str | None, environ: dict[str, str] | None = None) -> list[ModelEntry]:
    """The entries of ``YMER_AI_MODELS``, checked. Raises :class:`CatalogError`."""
    if not raw or not raw.strip():
        return []
    environ = os.environ if environ is None else environ
    try:
        items = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise CatalogError(f"YMER_AI_MODELS is not valid JSON: {exc}") from exc
    if not isinstance(items, list):
        raise CatalogError("YMER_AI_MODELS must be a JSON list of models.")
    entries: list[ModelEntry] = []
    for n, item in enumerate(items, 1):
        where = f"YMER_AI_MODELS entry {n}"
        if not isinstance(item, dict):
            raise CatalogError(f"{where} must be an object.")
        unknown = sorted(set(item) - _FIELDS)
        if unknown:
            raise CatalogError(f"{where} has unknown field(s): {', '.join(unknown)}.")
        for key in ("id", "provider", "model"):
            if not isinstance(item.get(key), str) or not item[key].strip():
                raise CatalogError(f"{where} needs {key!r}.")
        for key in ("label", "base_url", "api_key_env", "effort", "embed_model"):
            if item.get(key) is not None and not isinstance(item[key], str):
                raise CatalogError(f"{where}: {key!r} must be a string.")
        entry_id, provider = item["id"].strip(), item["provider"].strip()
        where = f"YMER_AI_MODELS entry {entry_id!r}"
        if not _ID.match(entry_id) or entry_id == DEFAULT_ID:
            raise CatalogError(
                f"{where}: ids are 1-40 lowercase letters, digits and dashes, "
                f"and {DEFAULT_ID!r} is taken by the server default."
            )
        if any(e.id == entry_id for e in entries):
            raise CatalogError(f"{where} appears twice.")
        if provider not in PROVIDERS:
            raise CatalogError(f"{where}: provider must be one of {', '.join(PROVIDERS)}.")
        base_url = (item.get("base_url") or "").strip().rstrip("/") or None
        if provider in (COMPATIBLE, LOCAL) and not base_url:
            raise CatalogError(f"{where}: this model needs base_url.")
        if provider == LOCAL:
            try:
                base_url = normalize_url(base_url or "")
            except ValueError as exc:
                raise CatalogError(f"{where}: invalid local inference URL.") from exc
        embed_model = (item.get("embed_model") or "").strip() or None
        if embed_model and (
            provider != LOCAL or len(embed_model) > 200 or not embed_model.isprintable()
        ):
            raise CatalogError(f"{where}: embed_model requires a valid local model ID.")
        if base_url and not re.match(r"^https?://[^\s/]+", base_url):
            raise CatalogError(f"{where}: base_url must be an http(s) URL.")
        key_env = (item.get("api_key_env") or "").strip() or None
        if key_env is not None and not _ENV.match(key_env):
            raise CatalogError(f"{where}: api_key_env must be an environment variable name.")
        if provider not in (COMPATIBLE, LOCAL) and key_env is None:
            raise CatalogError(f"{where}: a hosted provider needs api_key_env.")
        if key_env is not None and not environ.get(key_env):
            raise CatalogError(f"{where}: the environment variable {key_env} is not set.")
        limit = item.get("max_output_tokens")
        if limit is not None and (
            isinstance(limit, bool) or not isinstance(limit, int) or not 256 <= limit <= 256_000
        ):
            raise CatalogError(f"{where}: max_output_tokens must be 256-256000.")
        if item.get("effort") is not None and provider != "anthropic":
            raise CatalogError(f"{where}: effort only applies to Claude.")
        api = item.get("api", "chat")
        if api not in APIS:
            raise CatalogError(f"{where}: api must be chat or responses.")
        if api == "responses" and provider not in ("openai", COMPATIBLE):
            raise CatalogError(
                f"{where}: the Responses API is only offered for openai and openai-compatible."
            )
        tools = item.get("tools", True)
        if not isinstance(tools, bool):
            raise CatalogError(f"{where}: tools must be true or false.")
        price = parse_price(item["price"], where) if item.get("price") is not None else None
        label = (item.get("label") or "").strip() or (
            f"{item['model'].strip()} ({PROVIDER_LABELS[provider]})"
        )
        entries.append(
            ModelEntry(
                id=entry_id,
                label=label[:100],
                provider=provider,
                model=item["model"].strip(),
                base_url=base_url,
                api_key_env=key_env,
                effort=(item.get("effort") or "").strip() or None,
                max_output_tokens=limit,
                embed_model=embed_model,
                api=api,
                tools=tools,
                price=price,
            )
        )
    return entries


def catalog_for(settings: Settings) -> list[ModelEntry]:
    return parse_catalog(settings.ai_models)


def find(settings: Settings, entry_id: str) -> ModelEntry | None:
    return next((e for e in catalog_for(settings) if e.id == entry_id), None)


def chat_for_entry(entry: ModelEntry, settings: Settings) -> ChatProvider:
    """A provider for one catalog entry, with its key read from the environment now."""
    key = os.environ.get(entry.api_key_env) if entry.api_key_env else None
    if entry.api_key_env and not key:
        raise AiError(f"The key for {entry.label} is missing on the server.")
    if entry.provider == "anthropic":
        chat: ChatProvider = AnthropicProvider(
            model=entry.model,
            effort=entry.effort,
            api_key=key,
            base_url=entry.base_url or ENDPOINTS["anthropic"],
            timeout=settings.ai_timeout,
            fallbacks=False,
            follow_redirects=False,
        )
    elif entry.provider == LOCAL:
        chat = LocalProvider(
            model=entry.model,
            base_url=entry.base_url or "",
            api_key=key,
            timeout=settings.ai_timeout,
        )
    else:
        hosted = entry.provider != COMPATIBLE
        chat = OpenAICompatibleProvider(
            name=entry.provider if hosted else "openai",
            model=entry.model,
            base_url=entry.base_url or ENDPOINTS[entry.provider],
            api_key=key,
            timeout=settings.ai_timeout,
            hosted=hosted,
            api=entry.api,
        )
    chat.catalog_id = entry.id  # type: ignore[attr-defined]
    # Every request to this model (planning answers and build steps) stays within it.
    chat.max_output_tokens = entry.max_output_tokens  # type: ignore[attr-defined]
    # A model marked "tools": false never gets a build agent (ymer.factory.agent).
    chat.tools = entry.tools  # type: ignore[attr-defined]
    return chat


def default_price(settings: Settings) -> Price | None:
    """``YMER_AI_DEFAULT_PRICE``: the price of the server's default model, if known."""
    raw = getattr(settings, "ai_default_price", None)
    if not raw or not str(raw).strip():
        return None
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise CatalogError(f"YMER_AI_DEFAULT_PRICE is not valid JSON: {exc}") from exc
    return parse_price(data, "YMER_AI_DEFAULT_PRICE")


def price_for(chat: Any, settings: Settings) -> Price | None:
    """What one model costs, or None when nobody said (never taken as free)."""
    if getattr(chat, "name", None) == "fake":
        return Price(0, 0, 0, 0, "demo model, no charge")
    catalog_id = getattr(chat, "catalog_id", None)
    if catalog_id:
        entry = find(settings, catalog_id)
        return entry.price if entry is not None and entry.model == chat.model else None
    if getattr(chat, "personal", False):
        return None  # a person's own key and model: Ymer has no price for it
    if getattr(chat, "model", None) == settings.ai_model:
        try:
            return default_price(settings)
        except CatalogError:
            return None
    return None


def default_entry(chat: ChatProvider | None) -> dict[str, Any] | None:
    """The server's default model, described like a catalog entry."""
    if chat is None:
        return None
    provider = "fake" if chat.name == "fake" else chat.name
    return {
        "id": DEFAULT_ID,
        "label": "Demo model" if provider == "fake" else f"Server default ({chat.model})",
        "provider": provider,
        "provider_label": PROVIDER_LABELS.get(provider, provider),
        "model": chat.model,
    }
