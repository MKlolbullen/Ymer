"""First-class local inference through the OpenAI-compatible API of Ollama/vLLM.

Only administrator-configured endpoints reach this adapter. No automatic fallback,
HTTP redirects or environment proxy. Probes send synthetic data, never page content.
"""

import hashlib
import http.client
import json
import math
import time
import urllib.error
import urllib.request
from contextlib import suppress
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from ymer.ai.providers import (
    RETRY_STATUS,
    AiError,
    AiTransient,
    OpenAICompatibleProvider,
    capped,
)

MAX_RESPONSE = 16 * 1024 * 1024


def normalize_url(value: str) -> str:
    try:
        parts = urlsplit(value.strip())
        port = parts.port
    except ValueError as exc:
        raise ValueError("Invalid local inference endpoint.") from exc
    if (
        parts.scheme not in ("http", "https")
        or not parts.hostname
        or parts.username is not None
        or parts.password is not None
        or parts.query
        or parts.fragment
        or any(c.isspace() or ord(c) < 32 for c in value)
        or (port is not None and not 1 <= port <= 65535)
        or parts.path.rstrip("/") not in ("", "/v1")
    ):
        raise ValueError("Use an http(s) local inference origin or its /v1 endpoint.")
    return urlunsplit((parts.scheme, parts.netloc, "/v1", "", ""))


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def request_json(
    base_url: str,
    path: str,
    key: str | None,
    timeout: float,
    body: dict | None = None,
) -> dict:
    headers = {"Accept": "application/json"}
    if body is not None:
        headers["Content-Type"] = "application/json"
    if key:
        headers["Authorization"] = f"Bearer {key}"
    req = urllib.request.Request(
        base_url + path,
        data=json.dumps(body).encode() if body is not None else None,
        headers=headers,
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)
    try:
        with opener.open(req, timeout=timeout) as response:
            raw = response.read(MAX_RESPONSE + 1)
            # What the server announced and did not send (None when it gave no length).
            missing = getattr(response, "length", None)
        if len(raw) > MAX_RESPONSE:
            raise AiError("Local model response exceeded the size limit.")
        if missing:
            # The connection ended in the middle of the answer: lost, not a bad answer.
            raise AiTransient("Local model endpoint closed the connection mid-answer.")
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise AiError("Local model returned an invalid response.")
        return data
    except urllib.error.HTTPError as exc:
        # A busy or restarting server, like one that is down, is worth another try: a
        # build that ends on AiTransient waits and is retried.
        error = AiTransient if exc.code in RETRY_STATUS else AiError
        raise error(f"Local model endpoint returned HTTP {exc.code}.") from exc
    except (OSError, http.client.HTTPException) as exc:  # not reached, or lost mid-answer
        raise AiTransient(
            "Local model endpoint is unreachable. Check the inference server."
        ) from exc
    except (ValueError, UnicodeError) as exc:
        raise AiError("Local model endpoint returned invalid JSON.") from exc


class LocalProvider(OpenAICompatibleProvider):
    """Reuse the chat/structured output and Factory tool-call contract."""

    def __init__(self, *, model: str, base_url: str, api_key: str | None, timeout: float) -> None:
        super().__init__(
            name="local",
            model=model,
            base_url=normalize_url(base_url),
            api_key=api_key,
            timeout=timeout,
        )

    def chat(self, body: dict[str, Any], max_tokens: int, retries: int = 0) -> dict:
        # Keep the existing Factory interface. No implicit retries/fallback on local requests.
        return request_json(
            self.base_url,
            "/chat/completions",
            self.api_key,
            self.timeout,
            {**body, "model": self.model, "max_tokens": capped(self, max_tokens)},
        )

    def list_models(self) -> list[str]:
        data = request_json(self.base_url, "/models", self.api_key, min(self.timeout, 5))
        items = data.get("data")
        if not isinstance(items, list):
            raise AiError("Local model catalog returned an invalid response.")
        return sorted(
            {
                item["id"]
                for item in items[:1000]
                if isinstance(item, dict)
                and isinstance(item.get("id"), str)
                and 0 < len(item["id"]) <= 200
                and item["id"].isprintable()
            }
        )

    def supports_tools(self) -> bool:
        """A real synthetic function-call test, not a model-name heuristic."""
        from ymer.factory.agent import check_tools

        return bool(check_tools(self)["ok"])

    def health_check(self, embedding_model: str | None = None) -> dict:
        from ymer.ai.providers import ChatRequest

        started = time.monotonic()
        result: dict[str, Any] = {
            "healthy": False,
            "chat_ok": False,
            "embed_ok": None,
            "tool_calling": None,
            "context_length": None,
            "models": [],
        }
        # Limit the interactive probe independently of long-running generation.
        probe = LocalProvider(
            model=self.model,
            base_url=self.base_url,
            api_key=self.api_key,
            timeout=min(self.timeout, 10),
        )
        # Some compatible gateways do not implement model enumeration.
        with suppress(AiError):
            result["models"] = probe.list_models()
        try:
            answer = probe.complete(
                ChatRequest(
                    task="probe",
                    system="Reply with OK.",
                    messages=[{"role": "user", "content": "Connection check"}],
                    max_tokens=16,
                )
            )
            result["chat_ok"] = isinstance(answer, str) and bool(answer.strip())
        except AiError:
            pass
        if result["chat_ok"]:
            try:
                result["tool_calling"] = probe.supports_tools()
            except (AiError, KeyError, TypeError, ValueError):
                result["tool_calling"] = False
        if embedding_model:
            try:
                LocalEmbedder(
                    model=embedding_model,
                    base_url=self.base_url,
                    api_key=self.api_key,
                    timeout=probe.timeout,
                ).embed(["Ymer connection check"])
                result["embed_ok"] = True
            except AiError:
                result["embed_ok"] = False
        result["healthy"] = result["chat_ok"] and result["embed_ok"] is not False
        result["latency_ms"] = round((time.monotonic() - started) * 1000)
        return result


class LocalEmbedder:
    name = "local"

    def __init__(self, *, model: str, base_url: str, api_key: str | None, timeout: float) -> None:
        self.remote_model = model
        self.base_url = normalize_url(base_url)
        self.api_key = api_key
        self.timeout = timeout
        # The existing vector index uses the model field as its embedding-space identity.
        # Distinguish endpoints even when their served model names happen to match.
        digest = hashlib.sha256(f"{self.base_url}\0{model}".encode()).hexdigest()
        self.model = f"local:{digest}"

    def embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        data = request_json(
            self.base_url,
            "/embeddings",
            self.api_key,
            self.timeout,
            {"model": self.remote_model, "input": texts},
        )
        try:
            items = data["data"]
            if not isinstance(items, list) or len(items) != len(texts):
                raise ValueError
            if any(type(item["index"]) is not int for item in items):
                raise ValueError
            ordered = sorted(items, key=lambda item: item["index"])
            if [item["index"] for item in ordered] != list(range(len(texts))):
                raise ValueError
            vectors = []
            for item in ordered:
                vector = item["embedding"]
                if not isinstance(vector, list) or not 1 <= len(vector) <= 16000:
                    raise ValueError
                if any(type(x) not in (int, float) for x in vector):
                    raise ValueError
                converted = [float(x) for x in vector]
                if not all(math.isfinite(x) for x in converted) or not any(converted):
                    raise ValueError
                vectors.append(converted)
            if len({len(v) for v in vectors}) != 1:
                raise ValueError
            return vectors
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            raise AiError("Local embedding endpoint returned invalid vectors.") from exc
