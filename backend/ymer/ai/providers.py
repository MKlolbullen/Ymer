"""Model providers behind one small interface.

Every model call in Ymer goes through :class:`ChatProvider` or :class:`Embedder`, so the
model can be swapped by configuration (``YMER_AI_PROVIDER``, ``YMER_AI_EMBEDDING_PROVIDER``)
without touching the features that use it.

- ``anthropic``: Claude through the official SDK. Default model ``claude-opus-5-5``.
  Requests stream (long outputs never hit an HTTP timeout), ask for JSON with structured
  outputs when a schema is given, and opt into server-side refusal fallbacks.
- ``openai``: any OpenAI-compatible ``/chat/completions`` and ``/embeddings`` server, which
  covers local models (Ollama, vLLM, LM Studio, llama.cpp) and most hosted gateways.
- ``fake``: deterministic, offline stand-ins (``ymer.ai.fake``) so the app, its tests and
  its screenshots work without any key. The UI labels their output as a demo.
"""

import http.client
import json
import logging
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Protocol

log = logging.getLogger(__name__)


class AiError(Exception):
    """A model call failed; the message is safe to show to the user."""


class AiRefused(AiError):
    """The model declined the request."""


class AiTransient(AiError):
    """A failure worth trying again later: rate limits, an overloaded or unreachable
    provider. Factory builds that end on one are retried with backoff
    (``ymer.factory.states``); everything else treats it as any other ``AiError``."""


@dataclass
class ChatRequest:
    """One model call.

    ``task`` names what is being asked (``assist.summarize``, ``ask``, ``generate.mindmap``)
    and ``payload`` carries its inputs as data. Real providers only read ``system`` and
    ``messages``; the fake provider works from ``task`` and ``payload``.
    """

    task: str
    system: str
    messages: list[dict[str, str]]
    payload: dict[str, Any] = field(default_factory=dict)
    # JSON Schema the answer must match; the reply is then a JSON string.
    schema: dict[str, Any] | None = None
    max_tokens: int = 8000


class ChatProvider(Protocol):
    name: str
    model: str

    def complete(self, request: ChatRequest) -> str: ...


class Embedder(Protocol):
    name: str
    model: str

    def embed(self, texts: list[str]) -> list[list[float]]: ...


def capped(provider: Any, max_tokens: int) -> int:
    """``max_tokens``, lowered to the model's own output limit when one is configured."""
    cap = getattr(provider, "max_output_tokens", None)
    return min(max_tokens, cap) if cap else max_tokens


# --- Claude ---------------------------------------------------------------------------


class AnthropicProvider:
    name = "anthropic"
    FALLBACK_BETA = "server-side-fallback-2026-07-01"

    def __init__(
        self,
        *,
        model: str,
        effort: str | None,
        api_key: str | None,
        base_url: str | None,
        timeout: float,
        fallbacks: bool,
        follow_redirects: bool = True,
    ) -> None:
        import anthropic  # imported lazily so the fake provider needs no SDK

        self.model = model
        self.effort = effort
        self.fallbacks = fallbacks
        # A model's own output limit (from the model catalog); requests never ask for more.
        self.max_output_tokens: int | None = None
        # With no api_key the SDK reads ANTHROPIC_API_KEY (or an `ant auth login` profile).
        self.client = anthropic.Anthropic(
            api_key=api_key or None,
            base_url=base_url or None,
            timeout=timeout,
            max_retries=2,
            http_client=None
            if follow_redirects
            else anthropic.DefaultHttpxClient(follow_redirects=False),
        )
        self._anthropic = anthropic

    def complete(self, request: ChatRequest) -> str:
        output_config: dict[str, Any] = {"effort": self.effort} if self.effort else {}
        if request.schema is not None:
            output_config["format"] = {"type": "json_schema", "schema": request.schema}
        kwargs: dict[str, Any] = {
            "model": self.model,
            "max_tokens": capped(self, request.max_tokens),
            "system": request.system,
            "messages": request.messages,
        }
        if output_config:
            kwargs["output_config"] = output_config
        if self.fallbacks:
            kwargs["betas"] = [self.FALLBACK_BETA]
            kwargs["fallbacks"] = "default"
        try:
            with self.client.beta.messages.stream(**kwargs) as stream:
                message = stream.get_final_message()
        except (self._anthropic.APIStatusError, self._anthropic.APIConnectionError) as exc:
            raise claude_error(self._anthropic, exc) from exc
        if message.stop_reason == "refusal":
            raise AiRefused("The model declined this request.")
        text = "".join(block.text for block in message.content if block.type == "text")
        if message.stop_reason == "max_tokens" and request.schema is not None:
            raise AiError("The answer was too long and got cut off. Try with less text.")
        return text


# What the Messages API calls a failure that is not the request's fault. A stream that
# breaks after it began reports one of these on a 200 answer, so the status alone is
# not enough to tell.
CLAUDE_RETRY_TYPES = frozenset(
    {"rate_limit_error", "overloaded_error", "api_error", "timeout_error"}
)


def claude_error(errors: Any, exc: Exception) -> AiError:
    """The error to raise for a failed Claude request (``errors`` is the SDK module).
    One place for requests and build steps, so both agree on what is worth another try:
    rate limits, an overloaded or failing provider, and one that cannot be reached."""
    if isinstance(exc, errors.AuthenticationError):
        return AiError("The AI provider rejected the API key.")
    if isinstance(exc, errors.RateLimitError):
        return AiTransient("The AI provider is rate limiting requests. Try again shortly.")
    if isinstance(exc, errors.APIStatusError):
        log.warning("Claude request failed: %s %s", exc.status_code, exc.type or "")
        if exc.status_code >= 400:
            retry = exc.status_code in RETRY_STATUS
            text = f"The AI provider answered with an error ({exc.status_code})."
        else:
            retry = exc.type in CLAUDE_RETRY_TYPES
            text = f"The AI provider stopped answering ({exc.type or 'error'})."
        return (AiTransient if retry else AiError)(text)
    return AiTransient("Could not reach the AI provider.")  # connection errors, timeouts


# --- OpenAI-compatible (local models and gateways) -------------------------------------

# Hosted providers that speak the OpenAI Chat Completions protocol (or, for Anthropic,
# its own), by the names people pick them with.
ENDPOINTS = {
    "anthropic": "https://api.anthropic.com",
    "openai": "https://api.openai.com/v1",
    "xai": "https://api.x.ai/v1",
    "gemini": "https://generativelanguage.googleapis.com/v1beta/openai",
    "venice": "https://api.venice.ai/api/v1",
}


class _NoCredentialRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


# Answers worth one more try: rate limits and overloaded or restarting servers
# (529 is how Anthropic says "overloaded").
RETRY_STATUS = frozenset({408, 429, 500, 502, 503, 504, 529})


def _post_json(url: str, body: dict, api_key: str | None, timeout: float, retries: int = 0) -> dict:
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    data = json.dumps(body).encode()
    for attempt in range(retries + 1):
        req = urllib.request.Request(url, data=data, headers=headers)
        try:
            opener = urllib.request.build_opener(_NoCredentialRedirect) if api_key else None
            send = opener.open if opener else urllib.request.urlopen
            with send(req, timeout=timeout) as response:  # noqa: S310
                return json.loads(response.read())
        except urllib.error.HTTPError as exc:
            log.warning("AI endpoint %s answered %s", url, exc.code)
            if exc.code in RETRY_STATUS and attempt < retries:
                time.sleep(min(2**attempt, 8))
                continue
            if exc.code in (401, 403):
                raise AiError("The AI provider rejected the API key.") from exc
            if exc.code == 429:
                raise AiTransient("The AI provider is rate limiting requests.") from exc
            error = AiTransient if exc.code in RETRY_STATUS else AiError
            raise error(f"The AI provider answered with an error ({exc.code}).") from exc
        except (OSError, http.client.HTTPException) as exc:
            # Not reached, or reached and then lost: a connection that is reset or closed
            # before the whole answer arrived is not a URLError, and a long answer (a
            # build step) is where that happens. All of it is worth another try.
            if attempt < retries:
                time.sleep(min(2**attempt, 8))
                continue
            raise AiTransient("Could not reach the AI provider.") from exc
        except ValueError as exc:  # not JSON, or not text at all
            raise AiError("The AI provider sent an answer Ymer could not read.") from exc
    raise AssertionError("unreachable")


class OpenAICompatibleProvider:
    name = "openai"

    def __init__(
        self,
        *,
        model: str,
        base_url: str,
        api_key: str | None,
        timeout: float,
        name: str = "openai",
        hosted: bool = False,
        api: str = "chat",
    ) -> None:
        self.name = name
        self.hosted = hosted
        # "chat": /chat/completions. "responses": OpenAI's Responses API (/responses),
        # which the Codex models need; builds then use ResponsesAgent (ymer.factory.agent).
        self.api = api
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.timeout = timeout
        self.max_output_tokens: int | None = None

    def chat(self, body: dict[str, Any], max_tokens: int, retries: int = 0) -> dict:
        """POST one ``/chat/completions`` request (``model`` and the token limit added)."""
        # OpenAI's own API renamed the limit; other servers still read max_tokens.
        limit = "max_completion_tokens" if self.hosted and self.name == "openai" else "max_tokens"
        return _post_json(
            f"{self.base_url}/chat/completions",
            {"model": self.model, limit: capped(self, max_tokens), **body},
            self.api_key,
            self.timeout,
            retries,
        )

    def respond(self, body: dict[str, Any], max_tokens: int, retries: int = 0) -> dict:
        """POST one ``/responses`` request (``model`` and the token limit added).

        Nothing is stored at the provider (``store: false``): every request carries the
        whole conversation, so no session lives on the provider's side between steps."""
        return _post_json(
            f"{self.base_url}/responses",
            {
                "model": self.model,
                "max_output_tokens": capped(self, max_tokens),
                "store": False,
                **body,
            },
            self.api_key,
            self.timeout,
            retries,
        )

    def complete(self, request: ChatRequest) -> str:
        if getattr(self, "api", "chat") == "responses":
            return self._complete_responses(request)
        body: dict[str, Any] = {
            "messages": [{"role": "system", "content": request.system}, *request.messages],
        }
        if request.schema is not None:
            body["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": "answer", "schema": request.schema, "strict": True},
            }
        data = self.chat(body, request.max_tokens)
        try:
            return data["choices"][0]["message"]["content"] or ""
        except (KeyError, IndexError, TypeError) as exc:
            raise AiError("The AI provider sent an answer Ymer could not read.") from exc

    def _complete_responses(self, request: ChatRequest) -> str:
        body: dict[str, Any] = {"instructions": request.system, "input": request.messages}
        if request.schema is not None:
            body["text"] = {
                "format": {
                    "type": "json_schema",
                    "name": "answer",
                    "schema": request.schema,
                    "strict": True,
                }
            }
        data = self.respond(body, request.max_tokens)
        # Looked at before the text is read: a failed answer can come without any output.
        if isinstance(data, dict) and data.get("status") == "failed":
            raise response_failure(data)
        text, refused = response_text(data)
        if refused:
            raise AiRefused("The model declined this request.")
        if data.get("status") == "incomplete" and request.schema is not None:
            raise AiError("The answer was too long and got cut off. Try with less text.")
        return text


# Why a Responses API answer can come back "failed" although the request was fine: the
# provider's own fault, or its rate limit. Both arrive on a 200 answer, in ``error.code``.
RESPONSES_RETRY_CODES = frozenset({"server_error", "rate_limit_exceeded"})


def response_failure(data: dict) -> AiError:
    """The error to raise for a Responses API answer with status ``failed``: worth another
    try when the provider says the failure was its own, like the same thing said with an
    HTTP status."""
    error = data.get("error")
    code = error.get("code") if isinstance(error, dict) else None
    log.warning("Responses API answer failed: %.60r", code)
    if isinstance(code, str) and code in RESPONSES_RETRY_CODES:
        return AiTransient("The AI provider could not finish the answer. Try again shortly.")
    return AiError("The AI provider could not finish the answer.")


def response_text(data: Any) -> tuple[str, bool]:
    """The text of a Responses API answer, and whether the model refused."""
    if not isinstance(data, dict) or not isinstance(data.get("output"), list):
        raise AiError("The AI provider sent an answer Ymer could not read.")
    parts: list[str] = []
    refused = False
    for item in data["output"]:
        if not isinstance(item, dict) or item.get("type") != "message":
            continue
        for part in item.get("content") or []:
            if not isinstance(part, dict):
                continue
            if part.get("type") == "output_text" and isinstance(part.get("text"), str):
                parts.append(part["text"])
            elif part.get("type") == "refusal":
                refused = True
    return "".join(parts), refused


class OpenAICompatibleEmbedder:
    name = "openai"

    def __init__(self, *, model: str, base_url: str, api_key: str | None, timeout: float) -> None:
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.timeout = timeout

    def embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        data = _post_json(
            f"{self.base_url}/embeddings",
            {"model": self.model, "input": texts},
            self.api_key,
            self.timeout,
        )
        try:
            items = sorted(data["data"], key=lambda item: item.get("index", 0))
            return [list(map(float, item["embedding"])) for item in items]
        except (KeyError, TypeError, ValueError) as exc:
            raise AiError("The embedding provider sent an answer Ymer could not read.") from exc
