"""Taking secrets out of what a build writes to its log (roadmap YM-02-06).

A build's log shows commands, their output, connector inputs and the agent's notes. Any
of them can carry a secret: a key the agent found in an environment variable, a token in
a URL, a private key a test printed. :func:`redact` replaces, before a line is stored:

- every value Ymer itself holds as a secret (settings whose names say key, secret, token
  or password, the environment variables that hold connector headers or the keys of the
  model catalog, and other environment variables named like secrets), wherever it
  appears;
- strings shaped like well-known credentials (provider API keys, GitHub and GitLab
  tokens, AWS access keys, Slack tokens, JWTs, private key blocks), passwords in URLs,
  ``Authorization`` values and ``password=...``-style assignments.

The patterns are deliberately broad: a log line with a false positive is still useful,
a leaked key is not.

The summary a model gives when it ends a task is kept outside the log (on the attempt,
in later tasks' notes); ``build.work_on_task`` passes it through :func:`redact` too.
"""

import json
import os
import re
from collections.abc import Iterable

MASK = "[redacted]"
# Values shorter than this are not masked by value (they would match ordinary words).
MIN_SECRET = 8
_SECRET_NAME = re.compile(r"(key|secret|token|password|passwd|credential)", re.I)

_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (
        re.compile(
            r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|\Z)",
            re.S,
        ),
        MASK,
    ),
    (re.compile(r"\bsk-ant-[A-Za-z0-9_\-]{16,}"), MASK),
    (re.compile(r"\b(?:sk|rk|pk)-(?:proj-|live-|test-)?[A-Za-z0-9_\-]{20,}"), MASK),
    (re.compile(r"\bxai-[A-Za-z0-9]{20,}"), MASK),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}"), MASK),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{30,}"), MASK),
    (re.compile(r"\bglpat-[A-Za-z0-9_\-]{20,}"), MASK),
    (re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), MASK),
    (re.compile(r"\bAIza[0-9A-Za-z_\-]{35}"), MASK),
    (re.compile(r"\bxox[abprs]-[A-Za-z0-9\-]{10,}"), MASK),
    (re.compile(r"\beyJ[A-Za-z0-9_\-]{8,}\.eyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}"), MASK),
    # https://user:password@host -> https://user:[redacted]@host
    (re.compile(r"(\b[a-z][a-z0-9+.\-]*://[^\s:/@]+:)[^\s@/]+(@)", re.I), rf"\1{MASK}\2"),
    (
        re.compile(r"(\bAuthorization\s*[:=]\s*\"?(?:Bearer|Basic|token)?\s*)[^\s\"',]+", re.I),
        rf"\1{MASK}",
    ),
    (re.compile(r"(\bBearer\s+)[A-Za-z0-9_\-.=~+/]{12,}"), rf"\1{MASK}"),
    (
        re.compile(
            r"(\b[A-Za-z0-9_]*(?:password|passwd|secret|api[_\-]?key|access[_\-]?key|token)"
            r"[A-Za-z0-9_]*\b[\"']?\s*[:=]\s*[\"']?)([^\s\"',;]{6,})",
            re.I,
        ),
        rf"\1{MASK}",
    ),
]


def _setting_secrets(settings: object | None) -> set[str]:
    if settings is None:
        return set()
    values: set[str] = set()
    for name in type(settings).model_fields:  # pydantic settings
        if not _SECRET_NAME.search(name):
            continue
        value = getattr(settings, name, None)
        if hasattr(value, "get_secret_value"):
            value = value.get_secret_value()
        if isinstance(value, str) and len(value) >= MIN_SECRET:
            values.add(value)
    return values


def _env_secrets(extra_names: Iterable[str] = ()) -> set[str]:
    names = set(extra_names)
    values = set()
    for name, value in os.environ.items():
        if (name in names or _SECRET_NAME.search(name)) and len(value) >= MIN_SECRET:
            values.add(value)
    return values


def _catalog_key_names(settings: object | None) -> list[str]:
    """The environment variables that hold the keys of the model catalog
    (``api_key_env`` in ``YMER_AI_MODELS``): secrets whatever the admin called them.

    The names are read the way the catalog reads them, without the spaces or line breaks
    around them: the catalog accepts ``" CODEX_LOGIN "`` and uses the key in
    ``CODEX_LOGIN``, so that is the variable to mask."""
    try:
        items = json.loads(getattr(settings, "ai_models", None) or "[]")
    except (TypeError, ValueError):  # a bad list is reported elsewhere
        return []
    if not isinstance(items, list):
        return []
    names = [
        item["api_key_env"].strip()
        for item in items
        if isinstance(item, dict) and isinstance(item.get("api_key_env"), str)
    ]
    return [name for name in names if name]


def known_secrets(settings: object | None = None) -> set[str]:
    """The secret values this process holds: its settings', and the environment's."""
    names: list[str] = _catalog_key_names(settings)
    raw = getattr(settings, "mcp_servers", None)
    if raw:
        try:
            from ymer.factory.mcp import parse_connectors

            for connector in parse_connectors(raw):
                names.extend(connector.headers_env.values())
        except Exception:  # noqa: BLE001 - a bad list is reported elsewhere
            pass
    return _setting_secrets(settings) | _env_secrets(names)


def _current_settings() -> object | None:
    try:
        from flask import current_app, has_app_context

        if has_app_context():
            from ymer.app import settings_for

            return settings_for(current_app)
        from ymer.config import get_settings

        return get_settings()
    except Exception:  # noqa: BLE001 - redaction must never stop a log line
        return None


def redact(text: str | None, secrets: Iterable[str] | None = None) -> str | None:
    """``text`` with secrets masked (None stays None). ``secrets`` defaults to
    :func:`known_secrets` of the current settings."""
    if not text:
        return text
    values = known_secrets(_current_settings()) if secrets is None else set(secrets)
    # Longest first, so a secret that contains another is masked whole.
    for value in sorted(values, key=len, reverse=True):
        if len(value) >= MIN_SECRET and value in text:
            text = text.replace(value, MASK)
    for pattern, replacement in _PATTERNS:
        text = pattern.sub(replacement, text)
    return text
