"""MCP connectors: outside tools (MCP servers) a build agent may call, approved by an admin.

``YMER_MCP_SERVERS`` lists the servers, as JSON::

    [
      {"id": "docs", "label": "Library docs", "url": "https://mcp.example.com/mcp",
       "tools": "read_only"},
      {"id": "github", "label": "GitHub (read)", "url": "https://api.githubcopilot.com/mcp/",
       "headers_env": {"Authorization": "GITHUB_MCP_AUTH"},
       "tools": ["get_file_contents", "search_code"]}
    ]

- ``url``: the server's Streamable HTTP endpoint. https, unless ``allow_http`` is true
  (a server on the same private network).
- ``headers_env`` maps request headers to the names of environment variables holding
  their values (for example ``Authorization`` = ``Bearer ...``). The values never sit in
  this list, in the database, in run logs or in answers to the browser, and a missing
  variable stops the server at start.
- ``tools`` is required and is the admin's approval: a list of tool names the agent may
  call (whatever they do), or ``"read_only"`` for the tools the server itself marks as
  read-only. Any other tool the server offers is never shown to the agent.
- ``timeout`` (seconds per call, 1-120) and ``max_output_chars`` are optional.

Editors pick, per factory, which of these servers its builds may use. Every call is logged
on the build, with its input, outcome and the rule that allowed it, and what a server sends
back reaches the model as untrusted data, never as instructions.
"""

import json
import os
import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

# Used with fullmatch, so a trailing newline does not slip through.
_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,23}")
_ENV = re.compile(r"[A-Z_][A-Z0-9_]{0,99}")
_HEADER = re.compile(r"[A-Za-z0-9-]{1,60}")
_TOOL = re.compile(r"[A-Za-z0-9_.\-/]{1,128}")
_FIELDS = {
    "id",
    "label",
    "url",
    "headers_env",
    "tools",
    "allow_http",
    "timeout",
    "max_output_chars",
}
READ_ONLY = "read_only"
# Headers Ymer sets itself; an admin cannot override them.
_RESERVED = {"content-type", "accept", "mcp-session-id", "mcp-protocol-version", "host"}


class ConnectorError(ValueError):
    """``YMER_MCP_SERVERS`` is not valid; the message says which entry and why."""


@dataclass(frozen=True)
class Connector:
    id: str
    label: str
    url: str
    tools: tuple[str, ...] | None  # None: the tools the server marks read-only
    headers_env: dict[str, str] = field(default_factory=dict)
    timeout: float = 30.0
    max_output_chars: int = 20_000

    @property
    def host(self) -> str:
        return urlparse(self.url).hostname or ""

    @property
    def rule(self) -> str:
        """How this server's tools were approved, for the run log."""
        if self.tools is None:
            return "admin approved this server's read-only tools"
        return "admin approved this tool by name"

    def headers(self) -> dict[str, str]:
        """The configured headers, read from the environment now."""
        out = {}
        for header, env in self.headers_env.items():
            value = os.environ.get(env)
            if not value:
                raise ConnectorError(f"The environment variable {env} for {self.label} is unset.")
            out[header] = value
        return out

    def public(self) -> dict[str, Any]:
        """What the browser may see: no headers, no variable names, no path."""
        return {
            "id": self.id,
            "label": self.label,
            "host": self.host,
            "tools": list(self.tools) if self.tools is not None else READ_ONLY,
        }


def parse_connectors(raw: str | None, environ: dict[str, str] | None = None) -> list[Connector]:
    """The entries of ``YMER_MCP_SERVERS``, checked. Raises :class:`ConnectorError`."""
    if not raw or not raw.strip():
        return []
    environ = os.environ if environ is None else environ
    try:
        items = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ConnectorError(f"YMER_MCP_SERVERS is not valid JSON: {exc}") from exc
    if not isinstance(items, list):
        raise ConnectorError("YMER_MCP_SERVERS must be a JSON list of servers.")
    out: list[Connector] = []
    for n, item in enumerate(items, 1):
        where = f"YMER_MCP_SERVERS entry {n}"
        if not isinstance(item, dict):
            raise ConnectorError(f"{where} must be an object.")
        unknown = sorted(set(item) - _FIELDS)
        if unknown:
            raise ConnectorError(f"{where} has unknown field(s): {', '.join(unknown)}.")
        cid = item.get("id")
        if not isinstance(cid, str) or not _ID.fullmatch(cid):
            raise ConnectorError(f"{where}: id must be 1-24 lowercase letters, digits, dashes.")
        where = f"YMER_MCP_SERVERS entry {cid!r}"
        if any(c.id == cid for c in out):
            raise ConnectorError(f"{where} appears twice.")
        url = item.get("url")
        try:
            parsed = urlparse(url) if isinstance(url, str) else None
            _ = parsed and parsed.port  # raises on a port that is not a number
        except ValueError:
            parsed = None
        if (
            parsed is None
            or parsed.scheme not in ("https", "http")
            or not parsed.hostname
            or any(c.isspace() for c in url)
        ):
            raise ConnectorError(f"{where}: url must be an http(s) URL.")
        if parsed.username or parsed.password:
            raise ConnectorError(f"{where}: put credentials in headers_env, not in the url.")
        if parsed.scheme == "http" and item.get("allow_http") is not True:
            raise ConnectorError(f"{where}: url must use https (or set allow_http: true).")
        tools = item.get("tools")
        if tools == READ_ONLY:
            allowed: tuple[str, ...] | None = None
        elif (
            isinstance(tools, list)
            and tools
            and all(isinstance(t, str) and _TOOL.fullmatch(t) for t in tools)
        ):
            allowed = tuple(dict.fromkeys(tools))
        else:
            raise ConnectorError(
                f"{where}: tools must be a list of tool names the agent may call, "
                f'or "{READ_ONLY}" for the tools the server marks read-only.'
            )
        headers = item.get("headers_env")
        headers = {} if headers is None else headers
        if not isinstance(headers, dict):
            raise ConnectorError(f"{where}: headers_env must map header names to variables.")
        for header, env in headers.items():
            if not isinstance(header, str) or not _HEADER.fullmatch(header):
                raise ConnectorError(f"{where}: {header!r} is not a header name.")
            if header.lower() in _RESERVED:
                raise ConnectorError(f"{where}: Ymer sets the {header} header itself.")
            if not isinstance(env, str) or not _ENV.fullmatch(env):
                raise ConnectorError(f"{where}: {env!r} is not an environment variable name.")
            if not environ.get(env):
                raise ConnectorError(f"{where}: the environment variable {env} is not set.")
        timeout = item.get("timeout", 30)
        if (
            isinstance(timeout, bool)
            or not isinstance(timeout, int | float)
            or not (1 <= timeout <= 120)
        ):
            raise ConnectorError(f"{where}: timeout must be 1-120 seconds.")
        limit = item.get("max_output_chars", 20_000)
        if isinstance(limit, bool) or not isinstance(limit, int) or not 500 <= limit <= 200_000:
            raise ConnectorError(f"{where}: max_output_chars must be 500-200000.")
        label = item.get("label") or cid
        if not isinstance(label, str):
            raise ConnectorError(f"{where}: label must be text.")
        out.append(
            Connector(
                id=cid,
                label=label.strip()[:80] or cid,
                url=url,
                tools=allowed,
                headers_env=dict(headers),
                timeout=float(timeout),
                max_output_chars=limit,
            )
        )
    return out


def connectors_for(settings: Any) -> list[Connector]:
    return parse_connectors(getattr(settings, "mcp_servers", None))


def find_connector(settings: Any, connector_id: str) -> Connector | None:
    return next((c for c in connectors_for(settings) if c.id == connector_id), None)
