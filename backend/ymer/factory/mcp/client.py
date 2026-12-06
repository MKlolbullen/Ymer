"""A small, synchronous MCP client over Streamable HTTP, for build workers.

It speaks protocol version 2025-11-25 (and accepts a server that answers with 2025-06-18
or 2025-03-26): ``initialize``, ``notifications/initialized``, ``tools/list`` and
``tools/call``, each one HTTP POST whose answer is either a JSON object or a short
Server-Sent Events stream ending in the response. It never follows redirects, reads at
most ``MAX_RESPONSE_BYTES`` of an answer, and does not answer requests a server sends
back (sampling, elicitation, roots): a build agent has nothing to offer them.
"""

import contextlib
import itertools
import json
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any

from ymer import __version__

PROTOCOL_VERSION = "2025-11-25"
SUPPORTED_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26")
MAX_RESPONSE_BYTES = 2_000_000
MAX_TOOL_PAGES = 10
MAX_TOOLS = 200


class McpError(Exception):
    """The server could not be reached, refused, or answered something unreadable."""


@dataclass(frozen=True)
class RemoteTool:
    name: str
    description: str
    input_schema: dict
    read_only: bool  # the server's own readOnlyHint (a hint, not a guarantee)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None  # the 3xx answer is returned as it is, and refused below


@dataclass
class _Answer:
    status_code: int
    headers: dict[str, str]
    content: bytes


class McpClient:
    def __init__(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        timeout: float = 30.0,
    ) -> None:
        self.url = url
        self.base_headers = dict(headers or {})
        self.timeout = timeout
        self.session_id: str | None = None
        self.protocol: str | None = None
        self.server: dict[str, Any] = {}
        self._ids = itertools.count(1)
        self._open = urllib.request.build_opener(_NoRedirect).open

    # --- plumbing ---------------------------------------------------------------------

    def _headers(self) -> dict[str, str]:
        h = {
            **self.base_headers,
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "User-Agent": f"ymer-factory/{__version__}",
        }
        if self.protocol:
            h["MCP-Protocol-Version"] = self.protocol
        if self.session_id:
            h["Mcp-Session-Id"] = self.session_id
        return h

    def _send(self, method: str, body: dict | None) -> _Answer:
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.url, data=data, headers=self._headers(), method=method)
        try:
            resp = self._open(req, timeout=self.timeout)
        except urllib.error.HTTPError as exc:
            resp = exc  # an error status still has a body worth reading
        except TimeoutError as exc:
            raise McpError("The connector did not answer in time.") from exc
        except (urllib.error.URLError, OSError) as exc:
            raise McpError("Could not reach the connector.") from exc
        try:
            raw = resp.read(MAX_RESPONSE_BYTES + 1)
        except TimeoutError as exc:
            raise McpError("The connector did not answer in time.") from exc
        except OSError as exc:
            raise McpError("The connector's answer was cut off.") from exc
        finally:
            resp.close()
        if len(raw) > MAX_RESPONSE_BYTES:
            raise McpError("The connector's answer was too large.")
        headers = {k.lower(): v for k, v in resp.headers.items()}
        return _Answer(resp.status if hasattr(resp, "status") else resp.code, headers, raw)

    def _post(self, body: dict) -> _Answer:
        return self._send("POST", body)

    def _request(self, method: str, params: dict | None = None) -> dict:
        rid = next(self._ids)
        body: dict[str, Any] = {"jsonrpc": "2.0", "id": rid, "method": method}
        if params is not None:
            body["params"] = params
        r = self._post(body)
        if r.status_code in (301, 302, 303, 307, 308):
            raise McpError("The connector answered with a redirect, which Ymer does not follow.")
        if r.status_code == 404 and self.session_id:
            raise McpError("The connector ended the session.")
        if r.status_code in (401, 403):
            raise McpError(f"The connector refused the request ({r.status_code}).")
        if r.status_code >= 400:
            message = _error_text(_maybe_json(r.content)) or f"HTTP {r.status_code}"
            raise McpError(f"The connector answered with an error: {message}")
        sid = r.headers.get("mcp-session-id")
        if sid and method == "initialize":
            if len(sid) > 200 or not sid.isascii() or not sid.isprintable():
                raise McpError("The connector sent a session id Ymer cannot use.")
            self.session_id = sid
        kind = r.headers.get("content-type", "").split(";")[0].strip().lower()
        if kind == "text/event-stream":
            message = _from_sse(r.content.decode("utf-8", "replace"), rid)
        else:
            message = _maybe_json(r.content)
        if not isinstance(message, dict) or message.get("id") != rid:
            raise McpError("The connector sent an answer Ymer could not read.")
        if "error" in message:
            raise McpError(f"The connector answered with an error: {_error_text(message)}")
        result = message.get("result")
        if not isinstance(result, dict):
            raise McpError("The connector sent an answer Ymer could not read.")
        return result

    def _notify(self, method: str) -> None:
        r = self._post({"jsonrpc": "2.0", "method": method})
        if r.status_code >= 400:
            raise McpError(f"The connector refused {method} ({r.status_code}).")

    # --- the protocol -----------------------------------------------------------------

    def initialize(self) -> dict:
        result = self._request(
            "initialize",
            {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "ymer-factory", "version": __version__},
            },
        )
        version = result.get("protocolVersion")
        if version not in SUPPORTED_VERSIONS:
            raise McpError(f"The connector speaks MCP {version!r}, which Ymer does not support.")
        self.protocol = version
        info = result.get("serverInfo")
        self.server = info if isinstance(info, dict) else {}
        self._notify("notifications/initialized")
        return result

    def list_tools(self) -> list[RemoteTool]:
        tools: list[RemoteTool] = []
        cursor = None
        for _ in range(MAX_TOOL_PAGES):
            result = self._request("tools/list", {"cursor": cursor} if cursor else {})
            for raw in result.get("tools") or []:
                tool = _tool(raw)
                if tool is not None and len(tools) < MAX_TOOLS:
                    tools.append(tool)
            cursor = result.get("nextCursor")
            if not isinstance(cursor, str) or not cursor:
                break
        return tools

    def call_tool(self, name: str, arguments: dict) -> dict:
        return self._request("tools/call", {"name": name, "arguments": arguments})

    def close(self) -> None:
        """End the session on the server (best effort)."""
        if self.session_id:
            with contextlib.suppress(McpError):
                self._send("DELETE", None)
            self.session_id = None

    def __enter__(self) -> "McpClient":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


def _maybe_json(raw: bytes) -> Any:
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None


def _error_text(message: Any) -> str:
    error = message.get("error") if isinstance(message, dict) else None
    if isinstance(error, dict) and isinstance(error.get("message"), str):
        return error["message"][:300]
    return ""


def _from_sse(text: str, rid: int) -> Any:
    """The response with id ``rid`` from an SSE body (notifications are skipped)."""
    data: list[str] = []
    for line in [*text.splitlines(), ""]:
        if line.startswith("data:"):
            data.append(line[5:].removeprefix(" "))
        elif not line.strip() and data:
            message = _maybe_json("\n".join(data).encode())
            data = []
            if isinstance(message, dict) and message.get("id") == rid and "method" not in message:
                return message
    return None


def _tool(raw: Any) -> RemoteTool | None:
    if not isinstance(raw, dict) or not isinstance(raw.get("name"), str):
        return None
    schema = raw.get("inputSchema")
    if not isinstance(schema, dict) or schema.get("type") != "object":
        return None  # every tool input is a JSON object; anything else is not usable
    annotations = raw.get("annotations") if isinstance(raw.get("annotations"), dict) else {}
    description = raw.get("description") if isinstance(raw.get("description"), str) else ""
    return RemoteTool(
        name=raw["name"],
        description=description,
        input_schema=schema,
        read_only=annotations.get("readOnlyHint") is True,
    )


def result_text(result: dict, limit: int) -> tuple[str, bool]:
    """A tools/call result as text for the model, clipped, and whether it is an error."""
    parts: list[str] = []
    for item in result.get("content") or []:
        if not isinstance(item, dict):
            continue
        kind = item.get("type")
        if kind == "text" and isinstance(item.get("text"), str):
            parts.append(item["text"])
        elif kind == "resource" and isinstance(item.get("resource"), dict):
            res = item["resource"]
            if isinstance(res.get("text"), str):
                parts.append(f"[{res.get('uri', 'resource')}]\n{res['text']}")
            else:
                parts.append(f"[binary resource {res.get('uri', '')} omitted]")
        elif kind == "resource_link":
            parts.append(f"[link: {item.get('name', '')} {item.get('uri', '')}]")
        else:
            parts.append(f"[{kind or 'unknown'} content omitted]")
    if not parts and "structuredContent" in result:
        parts.append(json.dumps(result["structuredContent"], ensure_ascii=False)[:limit])
    text = "\n".join(parts) or "(no output)"
    if len(text) > limit:
        text = text[:limit] + f"\n[... cut: the answer was {len(text):,} characters]"
    return text, result.get("isError") is True
