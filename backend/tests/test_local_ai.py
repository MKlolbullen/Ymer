"""Local chat, embedding and probe contracts against a loopback mock inference server."""

import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from ymer.ai import AiError, ChatRequest, build_services
from ymer.ai.catalog import chat_for_entry, parse_catalog
from ymer.ai.local import LocalEmbedder, LocalProvider, normalize_url
from ymer.ai.providers import AiTransient
from ymer.config import Settings
from ymer.factory.agent import can_build


@pytest.fixture
def endpoint():
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def reply(self, body):
            raw = json.dumps(body).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            if self.path == "/v1/models":
                self.reply({"data": [{"id": "qwen"}, {"id": "nomic"}, {"id": "qwen"}]})
            else:
                self.send_error(404)

        def do_POST(self):
            data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append((self.path, data))
            if data.get("model") == "redirect":
                self.send_response(302)
                self.send_header("Location", "/v1/models")
                self.end_headers()
            elif data.get("model") in ("restarting", "unknown"):
                self.send_error(503 if data["model"] == "restarting" else 404)
            elif data.get("model") in ("cut", "cut-chunked"):
                # Half an answer, then the connection is gone (the server died mid-reply).
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                if data["model"] == "cut":
                    self.send_header("Content-Length", "1000")
                    part = b'{"choices": ['
                else:
                    self.send_header("Transfer-Encoding", "chunked")
                    part = b'd\r\n{"choices": [\r\n'
                self.end_headers()
                self.wfile.write(part)
                self.wfile.flush()
                self.connection.shutdown(socket.SHUT_RDWR)
            elif self.path == "/v1/chat/completions":
                if "tools" in data:
                    message = {
                        "tool_calls": [
                            {
                                "id": "check",
                                "function": {
                                    "name": "finish_task",
                                    "arguments": json.dumps(
                                        {"outcome": "blocked", "summary": "connection check"}
                                    ),
                                },
                            }
                        ]
                    }
                else:
                    message = {"content": "OK"}
                self.reply({"choices": [{"message": message}]})
            elif self.path == "/v1/embeddings":
                self.reply(
                    {
                        "data": [
                            {"index": i, "embedding": [1.0, float(i + 1)]}
                            for i in reversed(range(len(data["input"])))
                        ]
                    }
                )
            else:
                self.send_error(404)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", requests
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=3)


def test_local_inference_and_catalog(endpoint):
    url, requests = endpoint
    entry = parse_catalog(
        json.dumps(
            [
                {
                    "id": "local-qwen",
                    "provider": "local",
                    "model": "qwen",
                    "base_url": url,
                    "embed_model": "nomic",
                }
            ]
        )
    )[0]
    chat = chat_for_entry(entry, Settings(_env_file=None))
    assert isinstance(chat, LocalProvider) and can_build(chat)
    assert chat.name == "local" and chat.catalog_id == "local-qwen"
    assert url not in json.dumps(entry.public())
    assert chat.list_models() == ["nomic", "qwen"]
    assert chat.complete(ChatRequest(task="test", system="test", messages=[])) == "OK"
    probe = chat.health_check("nomic")
    assert probe["healthy"] and probe["chat_ok"] and probe["embed_ok"]
    assert probe["tool_calling"] is True
    assert probe["context_length"] is None
    assert any("tools" in data for _, data in requests)


def test_local_embeddings_namespace_and_order(endpoint):
    url, _ = endpoint
    settings = Settings(
        _env_file=None,
        ai_provider="local",
        ai_model="qwen",
        ai_base_url=url,
        ai_embedding_provider="local",
        ai_embedding_model="nomic",
    )
    services = build_services(settings)
    assert isinstance(services.chat, LocalProvider)
    embedder = services.require_embedder()
    assert embedder.embed(["a", "b"]) == [[1.0, 1.0], [1.0, 2.0]]
    assert (
        embedder.model
        != LocalEmbedder(
            model="nomic", base_url="http://other:11434", api_key=None, timeout=1
        ).model
    )


def test_local_redirect_fails_without_fallback(endpoint):
    url, requests = endpoint
    chat = LocalProvider(model="redirect", base_url=url, api_key=None, timeout=2)
    with pytest.raises(AiError, match="HTTP 302"):
        chat.complete(ChatRequest(task="test", system="test", messages=[]))
    assert len(requests) == 1


def test_a_local_server_that_is_down_or_restarting_is_worth_another_try(endpoint):
    # A build retries only on AiTransient; a wrong model or request is not that.
    url, _ = endpoint
    with pytest.raises(AiTransient, match="HTTP 503"):
        LocalProvider(model="restarting", base_url=url, api_key=None, timeout=1).chat({}, 10)
    with pytest.raises(AiError, match="HTTP 404") as wrong:
        LocalProvider(model="unknown", base_url=url, api_key=None, timeout=1).chat({}, 10)
    assert not isinstance(wrong.value, AiTransient)
    down = LocalProvider(model="qwen", base_url="http://127.0.0.1:9", api_key=None, timeout=1)
    with pytest.raises(AiTransient, match="unreachable"):
        down.chat({}, 10)


@pytest.mark.parametrize(
    ("model", "said"), [("cut", "closed the connection"), ("cut-chunked", "unreachable")]
)
def test_a_local_answer_cut_off_on_the_way_is_worth_another_try(endpoint, model, said):
    # The server was reached and then lost: not a bad answer, and not a crash.
    url, _ = endpoint
    with pytest.raises(AiTransient, match=said):
        LocalProvider(model=model, base_url=url, api_key=None, timeout=2).chat({}, 10)


@pytest.mark.parametrize(
    "url",
    ["file:///tmp/x", "http://a:0", "http://user:pass@a", "http://a/v2", "http://a?x=1"],
)
def test_local_url_rejects_non_origin(url):
    with pytest.raises(ValueError):
        normalize_url(url)


@pytest.mark.parametrize(
    "vectors",
    [
        [{"index": 0, "embedding": [0.0, 0.0]}],
        [{"index": 0, "embedding": [float("nan")]}],
        [{"index": 1, "embedding": [1.0]}],
        [{"index": 0, "embedding": ["1"]}],
        [],
    ],
)
def test_invalid_embeddings_fail_closed(monkeypatch, vectors):
    monkeypatch.setattr("ymer.ai.local.request_json", lambda *_: {"data": vectors})
    embedder = LocalEmbedder(model="nomic", base_url="http://a", api_key=None, timeout=1)
    with pytest.raises(AiError, match="invalid vectors"):
        embedder.embed(["one"])
