# ruff: noqa: F811  (the team fixture is imported from test_factory)
"""Other AI models for the Factory: the model catalog, the Chat Completions build agent,
a factory's model choice, the tool-calling check and comparing models in the eval.

No real provider is called. A small local server speaks the OpenAI Chat Completions
protocol (as Ollama, vLLM, OpenAI, xAI, Gemini and Venice do) and plays a model that
writes a file, runs the tests and finishes each task.
"""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from tests.test_factory import _approved_brief, team  # noqa: F401 (fixture)
from ymer.ai.catalog import CatalogError, chat_for_entry, parse_catalog
from ymer.ai.providers import AiError, AiRefused, OpenAICompatibleProvider
from ymer.app import settings_for
from ymer.factory.agent import (
    TOOLS,
    ChatCompletionsAgent,
    ToolResult,
    can_build,
    check_tools,
    start_session,
)
from ymer.factory.evals import comparison_markdown, model_label
from ymer.factory.runner import work_once

KEY = "sk-test-not-a-real-key"
ENV = {"TEST_OPENAI_KEY": KEY, "TEST_GEMINI_KEY": "g-key"}


# --- the catalog --------------------------------------------------------------------------


def _parse(items, environ=ENV):
    return parse_catalog(json.dumps(items), environ)


def test_the_catalog_reads_hosted_and_self_hosted_models():
    entries = _parse(
        [
            {"id": "gpt", "provider": "openai", "model": "gpt-x", "api_key_env": "TEST_OPENAI_KEY"},
            {
                "id": "gem",
                "label": "Gemini for builds",
                "provider": "gemini",
                "model": "gemini-x",
                "api_key_env": "TEST_GEMINI_KEY",
                "max_output_tokens": 8000,
            },
            {
                "id": "local",
                "provider": "openai-compatible",
                "model": "qwen",
                "base_url": "http://gpu.internal:11434/v1/",
            },
        ]
    )
    assert [e.id for e in entries] == ["gpt", "gem", "local"]
    assert entries[0].label == "gpt-x (OpenAI)" and entries[1].label == "Gemini for builds"
    assert entries[2].base_url == "http://gpu.internal:11434/v1"
    assert parse_catalog(None) == [] and parse_catalog("  ") == []
    # The browser never sees keys, the variables that hold them or internal URLs.
    for entry in entries:
        shown = json.dumps(entry.public())
        assert "TEST_" not in shown and "gpu.internal" not in shown and KEY not in shown


@pytest.mark.parametrize(
    ("items", "message"),
    [
        ({"id": "x"}, "JSON list"),
        ([{"id": "x", "provider": "openai"}], "needs 'model'"),
        ([{"id": "Bad Id", "provider": "openai", "model": "m"}], "ids are"),
        ([{"id": "default", "provider": "openai", "model": "m"}], "ids are"),
        ([{"id": "x", "provider": "mystery", "model": "m"}], "provider must be"),
        ([{"id": "x", "provider": "openai-compatible", "model": "m"}], "needs base_url"),
        ([{"id": "x", "provider": "openai", "model": "m"}], "needs api_key_env"),
        (
            [{"id": "x", "provider": "openai", "model": "m", "api_key_env": "NOT_SET_HERE"}],
            "NOT_SET_HERE is not set",
        ),
        (
            [{"id": "x", "provider": "openai", "model": "m", "api_key_env": "lower-case"}],
            "environment variable name",
        ),
        (
            [
                {
                    "id": "x",
                    "provider": "openai",
                    "model": "m",
                    "api_key_env": "TEST_OPENAI_KEY",
                    "effort": "high",
                }
            ],
            "effort only applies",
        ),
        ([{"id": "x", "provider": "anthropic", "model": "m", "api_key": "sk"}], "unknown field"),
        (
            [
                {"id": "x", "provider": "openai-compatible", "model": "m", "base_url": "ftp://a"},
            ],
            "http",
        ),
        (
            [
                {"id": "x", "provider": "openai-compatible", "model": "m", "base_url": "http://a"},
                {"id": "x", "provider": "openai-compatible", "model": "m", "base_url": "http://a"},
            ],
            "twice",
        ),
    ],
)
def test_a_bad_catalog_is_refused_with_the_reason(items, message):
    with pytest.raises(CatalogError, match=message):
        _parse(items)


def test_a_bad_catalog_stops_the_server_at_start():
    from ymer import create_app

    with pytest.raises(RuntimeError, match="not valid JSON"):
        create_app({"env": "test", "ai_models": "[not json"})


def test_catalog_entries_become_providers(monkeypatch):
    from ymer.config import Settings

    monkeypatch.setenv("TEST_OPENAI_KEY", KEY)
    settings = Settings(_env_file=None)
    gpt, local, claude = _parse(
        [
            {"id": "gpt", "provider": "openai", "model": "gpt-x", "api_key_env": "TEST_OPENAI_KEY"},
            {"id": "local", "provider": "openai-compatible", "model": "q", "base_url": "http://h"},
            {
                "id": "claude",
                "provider": "anthropic",
                "model": "claude-x",
                "api_key_env": "TEST_OPENAI_KEY",
                "effort": "high",
            },
        ]
    )
    chat = chat_for_entry(gpt, settings)
    assert isinstance(chat, OpenAICompatibleProvider)
    assert (chat.name, chat.hosted, chat.api_key) == ("openai", True, KEY)
    assert chat.base_url == "https://api.openai.com/v1"
    chat = chat_for_entry(local, settings)
    assert (chat.name, chat.hosted, chat.api_key, chat.base_url) == (
        "openai",
        False,
        None,
        "http://h",
    )
    chat = chat_for_entry(claude, settings)
    assert (chat.name, chat.model, chat.effort) == ("anthropic", "claude-x", "high")
    assert all(can_build(chat_for_entry(e, settings)) for e in (gpt, local, claude))
    monkeypatch.delenv("TEST_OPENAI_KEY")
    with pytest.raises(AiError, match="key"):
        chat_for_entry(gpt, settings)


# --- the Chat Completions agent -------------------------------------------------------------


class Replies(OpenAICompatibleProvider):
    """A provider whose ``chat`` hands back scripted replies and keeps the requests."""

    name = "openai"
    model = "gpt-x"
    hosted = True

    def __init__(self, *replies):  # no server, so no base URL or key
        self.replies = list(replies)
        self.requests = []

    def chat(self, body, max_tokens, retries=0):
        self.requests.append((json.loads(json.dumps(body)), max_tokens))
        return self.replies.pop(0)


def _reply(content=None, calls=(), finish="tool_calls", usage=None):
    message = {"role": "assistant", "content": content}
    if calls:
        message["tool_calls"] = [
            {"id": cid, "type": "function", "function": {"name": name, "arguments": args}}
            for cid, name, args in calls
        ]
    data = {"choices": [{"message": message, "finish_reason": finish}]}
    if usage is not None:
        data["usage"] = usage
    return data


def test_the_agent_sends_tools_and_reads_tool_calls():
    provider = Replies(
        _reply(
            "Writing it.",
            [
                ("c1", "write_file", json.dumps({"path": "a.py", "content": "x = 1\n"})),
                ("", "run_tests", ""),
                ("c3", "read_file", "{not json"),
                ("c4", "read_file", json.dumps({"path": 3})),
            ],
            usage={
                "prompt_tokens": 1000,
                "completion_tokens": 50,
                "prompt_tokens_details": {"cached_tokens": 800},
            },
        ),
        _reply("Done.", finish="stop"),
    )
    agent = ChatCompletionsAgent(provider, system="SYS", context="CTX", first="Do task 1")
    turn = agent.step()
    body, limit = provider.requests[0]
    assert limit == 32_000
    assert body["messages"][0] == {"role": "system", "content": "SYS\n\nCTX"}
    assert body["messages"][1] == {"role": "user", "content": "Do task 1"}
    assert [t["function"]["name"] for t in body["tools"]] == [t["name"] for t in TOOLS]
    assert body["tools"][0]["type"] == "function"
    assert body["tools"][2]["function"]["parameters"]["required"] == ["path", "content"]

    assert turn.text == "Writing it." and turn.stop_reason == "tool_use"
    # 200 fresh prompt tokens, 800 cached at a tenth, 50 written.
    assert turn.tokens == 200 + 80 + 50
    write, tests, broken, wrong = turn.calls
    assert (write.id, write.name, write.error) == ("c1", "write_file", None)
    assert write.input == {"path": "a.py", "content": "x = 1\n"}
    assert tests.id.startswith("call_") and tests.error is None and tests.input == {}
    assert "JSON object" in broken.error
    assert "must be a string" in wrong.error

    # Every call gets an answer, as a tool message, errors marked as such.
    agent.add_results(
        [
            ToolResult("c1", "Wrote a.py"),
            ToolResult(tests.id, "1 passed"),
            ToolResult("c3", broken.error, is_error=True),
            ToolResult("c4", "", is_error=True),
        ]
    )
    echoed = agent.messages[2]
    assert echoed["role"] == "assistant" and len(echoed["tool_calls"]) == 4
    assert echoed["tool_calls"][1]["id"] == tests.id
    assert agent.messages[3] == {"role": "tool", "tool_call_id": "c1", "content": "Wrote a.py"}
    assert agent.messages[5]["content"].startswith("Error: ")
    assert agent.messages[6]["content"] == "Error: "

    turn = agent.step()
    assert turn.calls == [] and turn.stop_reason == "end_turn"
    # No usage in the reply: the tokens are estimated, never taken as zero.
    assert turn.tokens > 500
    agent.nudge("Continue")
    assert agent.messages[-1] == {"role": "user", "content": "Continue"}


def test_a_cut_off_reply_and_a_refusal():
    write = ("c1", "write_file", json.dumps({"path": "a.py", "content": "x"}))
    agent = ChatCompletionsAgent(
        Replies(_reply(calls=[write], finish="length")), system="s", context="c", first="f"
    )
    turn = agent.step()
    assert turn.stop_reason == "max_tokens" and "cut off" in turn.calls[0].error
    for reply in (_reply("no", finish="content_filter"), _reply(finish="stop")):
        if reply["choices"][0]["finish_reason"] == "stop":
            reply["choices"][0]["message"]["refusal"] = "I can't help with that."
        agent = ChatCompletionsAgent(Replies(reply), system="s", context="c", first="f")
        with pytest.raises(AiRefused):
            agent.step()
    agent = ChatCompletionsAgent(Replies({"choices": []}), system="s", context="c", first="f")
    with pytest.raises(AiError, match="could not read"):
        agent.step()


def test_sessions_and_output_limits_per_provider():
    hosted = OpenAICompatibleProvider(
        name="xai", model="m", base_url="https://x", api_key="k", timeout=5, hosted=True
    )
    local = OpenAICompatibleProvider(model="m", base_url="http://x", api_key=None, timeout=5)
    for chat, limit in ((hosted, 32_000), (local, 16_000)):
        session = start_session(chat, context="c", first="f", script={})
        assert isinstance(session, ChatCompletionsAgent) and session.max_tokens == limit
    local.max_output_tokens = 4096
    assert start_session(local, context="c", first="f", script={}).max_tokens == 4096


def test_openai_gets_its_own_token_limit_field(monkeypatch):
    sent = {}

    def post(url, body, api_key, timeout, retries=0):
        sent.update(url=url, body=body, retries=retries)
        return _reply(finish="stop")

    monkeypatch.setattr("ymer.ai.providers._post_json", post)
    for name, field in (("openai", "max_completion_tokens"), ("gemini", "max_tokens")):
        chat = OpenAICompatibleProvider(
            name=name, model="m", base_url="https://h/v1", api_key="k", timeout=5, hosted=True
        )
        ChatCompletionsAgent(chat, system="s", context="c", first="f").step()
        assert sent["body"][field] == 32_000 and sent["retries"] == 2
        assert sent["url"] == "https://h/v1/chat/completions"


def test_check_tools_reports_whether_a_model_can_build():
    finish = ("c", "finish_task", json.dumps({"outcome": "blocked", "summary": "connection check"}))
    assert check_tools(Replies(_reply(calls=[finish])))["ok"] is True
    text = check_tools(Replies(_reply("Sure, done!", finish="stop")))
    assert text["ok"] is False and "text instead" in text["message"]
    wrong = check_tools(Replies(_reply(calls=[("c", "list_files", "{}")])))
    assert wrong["ok"] is False and "list_files" in wrong["message"]


# --- a model server and a factory that builds on it --------------------------------------


class ModelServer:
    """A local Chat Completions server that builds each task in three steps:
    write a module and its test, run the tests, finish. ``mode`` changes its behavior."""

    def __init__(self):
        self.requests: list[dict] = []
        self.headers: list[dict] = []
        self.mode = "build"
        server = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                server.requests.append(body)
                server.headers.append(dict(self.headers))
                if self.path != "/v1/chat/completions":
                    self.send_response(404)
                    self.end_headers()
                    return
                if "tools" not in body:
                    self.send_response(500)  # this model only builds
                    self.end_headers()
                    return
                data = json.dumps(server.answer(body)).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}/v1"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def answer(self, body: dict) -> dict:
        if self.mode == "text":
            return _reply("I would rather chat.", finish="stop")
        last = body["messages"][-1]
        n = len(self.requests)
        usage = {"prompt_tokens": 100, "completion_tokens": 10}
        if last["role"] == "user":
            if "connection check" in last["content"]:
                args = {"outcome": "blocked", "summary": "connection check"}
                return _reply(calls=[("c0", "finish_task", json.dumps(args))], usage=usage)
            files = {
                f"src/app/part{n}.py": "def value():\n    return 1\n",
                f"tests/test_part{n}.py": "def test_value():\n    assert True\n",
            }
            calls = [
                (f"w{n}{i}", "write_file", json.dumps({"path": p, "content": c}))
                for i, (p, c) in enumerate(files.items())
            ]
            return _reply("Writing the module.", calls, usage=usage)
        previous = next(m for m in reversed(body["messages"]) if m["role"] == "assistant")
        name = previous["tool_calls"][0]["function"]["name"]
        if name == "write_file":
            return _reply(calls=[(f"t{n}", "run_tests", "{}")], usage=usage)
        args = {"outcome": "done", "summary": "Added a module and its test."}
        return _reply(calls=[(f"f{n}", "finish_task", json.dumps(args))], usage=usage)

    def close(self):
        self.httpd.shutdown()


@pytest.fixture
def model_server():
    server = ModelServer()
    yield server
    server.close()


@pytest.fixture
def catalog(app, model_server, monkeypatch):
    monkeypatch.setenv("TEST_LOCAL_KEY", KEY)
    items = [
        {
            "id": "local",
            "label": "Local coder",
            "provider": "openai-compatible",
            "model": "local-coder",
            "base_url": model_server.url,
            "api_key_env": "TEST_LOCAL_KEY",
        },
        {
            "id": "gpt",
            "provider": "openai",
            "model": "gpt-x",
            "api_key_env": "TEST_LOCAL_KEY",
        },
    ]
    settings = settings_for(app)
    app.extensions["ymer_settings"] = settings.model_copy(update={"ai_models": json.dumps(items)})
    return items


def _planned(client, team):
    h = team.editor.headers
    _approved_brief(client, team)
    client.post(f"{team.url}/architecture", json={"stack": "python-cli"}, headers=h)
    return client.post(f"{team.url}/approve-plan", headers=h).get_json()["factory"]


@pytest.mark.db
def test_the_server_lists_its_models_without_secrets(client, team, catalog):
    resp = client.get("/api/ai/models", headers=team.viewer.headers)
    models = resp.get_json()["models"]
    assert [m["id"] for m in models] == ["default", "local", "gpt"]
    assert models[0]["label"] == "Demo model" and models[0]["provider"] == "fake"
    assert models[1] == {
        "id": "local",
        "label": "Local coder",
        "provider": "openai-compatible",
        "provider_label": "OpenAI-compatible",
        "model": "local-coder",
        "tools": True,
        "price": None,
        "capabilities": ["parallel_tools", "tools"],
    }
    assert "TEST_LOCAL_KEY" not in resp.get_data(as_text=True)
    assert "127.0.0.1" not in resp.get_data(as_text=True)
    assert client.get("/api/ai/models").status_code == 401


@pytest.mark.db
def test_a_factory_picks_its_models(client, team, catalog):
    url = f"{team.url}/ai-models"
    data = client.get(team.url, headers=team.viewer.headers).get_json()["factory"]["ai"]
    assert data["models"] == {"default": None, "plan": None, "build": None, "review": None}
    assert data["effective"]["build"]["id"] == "default"
    assert [o["id"] for o in data["options"]] == ["default", "local", "gpt"]

    assert client.put(url, json={"build": "local"}, headers=team.viewer.headers).status_code == 403
    for body in ({"build": "nope"}, {"deploy": "local"}, {"build": 3}):
        assert client.put(url, json=body, headers=team.editor.headers).status_code == 422
    assert client.put(url, json=["local"], headers=team.editor.headers).status_code == 400

    resp = client.put(url, json={"plan": "default", "build": "local"}, headers=team.editor.headers)
    ai = resp.get_json()["factory"]["ai"]
    assert ai["models"] == {"default": None, "plan": "default", "build": "local", "review": None}
    assert ai["effective"]["review"]["same_as_build"] is True
    assert ai["effective"]["build"]["label"] == "Local coder"

    # The planning role now goes to the chosen model: this one only builds, so it fails.
    client.put(url, json={"plan": "local"}, headers=team.editor.headers)
    client.put(
        f"{team.url}/sources", json={"page_ids": [str(team.spec.id)]}, headers=team.editor.headers
    )
    assert client.post(f"{team.url}/brief", headers=team.editor.headers).status_code == 502
    cleared = client.put(url, json={"plan": None, "build": None}, headers=team.editor.headers)
    assert set(cleared.get_json()["factory"]["ai"]["models"].values()) == {None}


@pytest.mark.db
def test_a_build_runs_on_an_openai_compatible_model(app, client, team, catalog, model_server):
    planned = _planned(client, team)
    client.put(f"{team.url}/ai-models", json={"build": "local"}, headers=team.editor.headers)
    resp = client.post(f"{team.url}/runs", headers=team.editor.headers)
    assert resp.status_code == 202, resp.get_json()
    run = resp.get_json()["run"]
    assert (run["provider"], run["model"]) == ("openai", "local-coder")

    assert work_once(app) is True
    data = client.get(f"{team.url}/runs/{run['id']}", headers=team.viewer.headers).get_json()
    assert data["run"]["status"] == "passed", data["run"]["error"]
    tasks = planned["tasks"]["count"]
    assert data["run"]["tasks_done"] == tasks
    # Three model calls a task, each reporting 110 tokens.
    assert data["run"]["steps"] == 3 * tasks and data["run"]["tokens"] == 330 * tasks
    start = next(e for e in data["events"] if e["kind"] == "start")
    assert "local-coder (openai)" in start["detail"]

    calls = [r for r in model_server.requests if "tools" in r]
    build_calls = [r for r in calls if "build stage" in r["messages"][0]["content"]]
    assert len(build_calls) == 3 * tasks
    assert {r["model"] for r in build_calls} == {"local-coder"}
    # The review roles judge with the model the factory builds with, in their own
    # conversations, with only their own tools.
    roles = [r for r in calls if r not in build_calls]
    assert roles and {r["model"] for r in roles} == {"local-coder"}
    for r in roles:
        names = {t["function"]["name"] for t in r["tools"]}
        assert "write_file" not in names and "submit_review" in names
    assert all(h.get("Authorization") == f"Bearer {KEY}" for h in model_server.headers)
    files = client.get(f"{team.url}/files", headers=team.viewer.headers).get_json()["files"]
    assert any(f["path"].startswith("src/app/part") for f in files)


@pytest.mark.db
def test_a_build_fails_cleanly_when_its_model_is_withdrawn(app, client, team, catalog):
    _planned(client, team)
    client.put(f"{team.url}/ai-models", json={"build": "local"}, headers=team.editor.headers)
    run = client.post(f"{team.url}/runs", headers=team.editor.headers).get_json()["run"]
    settings = settings_for(app)
    app.extensions["ymer_settings"] = settings.model_copy(update={"ai_models": None})
    work_once(app)
    data = client.get(f"{team.url}/runs/{run['id']}", headers=team.viewer.headers).get_json()
    assert data["run"]["status"] == "failed"
    assert "no longer offered" in data["run"]["error"]
    # And no new build starts on it.
    resp = client.post(f"{team.url}/runs", headers=team.editor.headers)
    assert resp.status_code == 503 and "no longer offered" in resp.get_json()["message"]


@pytest.mark.db
def test_checking_a_model_asks_it_for_a_tool_call(client, team, catalog, model_server):
    h = team.viewer.headers
    ok = client.post("/api/ai/models/local/check", headers=h).get_json()
    assert ok["ok"] is True and ok["provider"] == "openai" and ok["model"] == "local-coder"
    assert ok["tokens"] == 110 and ok["seconds"] >= 0
    model_server.mode = "text"
    bad = client.post("/api/ai/models/local/check", headers=h).get_json()
    assert bad["ok"] is False and "text instead" in bad["message"]
    assert client.post("/api/ai/models/default/check", headers=h).get_json()["ok"] is True
    assert client.post("/api/ai/models/nope/check", headers=h).status_code == 404


# --- comparing models in the eval -------------------------------------------------------


def _report(label, passed, digest="d1"):
    provider, model = label.split("/")
    results = [
        {"id": f"idea-{i}", "passed": i < passed, "outcome": "passed" if i < passed else "build"}
        for i in range(4)
    ]
    return {
        "started_at": "2026-12-06T10:00:00+00:00",
        "ideas_digest": digest,
        "config": {
            "ai_provider": provider,
            "ai_model": model,
            "sandbox": "docker",
            "models": {
                "plan": {"id": "default", "provider": "anthropic", "model": "claude-opus-5-5"},
                "build": {"id": provider, "provider": provider, "model": model},
            },
        },
        "summary": {
            "ideas": 4,
            "passed": passed,
            "success_rate": passed / 4,
            "stack_accuracy": 1.0,
            "seconds_median": 60,
            "tokens": 1_000_000,
            "tokens_per_success": 1_000_000 // passed if passed else None,
            "usd_estimate": None,
        },
        "results": results,
    }


def test_eval_reports_compare_side_by_side():
    claude, gpt = _report("anthropic/claude-opus-5-5", 4), _report("openai/gpt-x", 2)
    assert model_label(claude) == "anthropic / claude-opus-5-5"
    assert model_label(gpt) == "openai / gpt-x (planned by anthropic / claude-opus-5-5)"
    old = {"config": {"ai_provider": "fake", "ai_model": "fake"}}
    assert model_label(old) == "fake / fake"
    text = comparison_markdown([claude, gpt])
    assert "4/4 (100%)" in text and "2/4 (50%)" in text
    assert "| idea-3 | passed | failed at build |" in text
    assert "different idea sets" in comparison_markdown([claude, _report("openai/gpt-x", 1, "d2")])


@pytest.mark.db
def test_the_eval_can_build_with_a_catalog_model(app, db, catalog, model_server):
    from ymer.factory.evals import load_ideas, run_eval

    ideas = [i for i in load_ideas() if i.stack == "python-cli"][:1]
    report = run_eval(app, ideas, models={"build": "local"})
    assert report["config"]["models"]["build"] == {
        "id": "local",
        "provider": "openai-compatible",
        "model": "local-coder",
    }
    assert report["config"]["models"]["plan"]["id"] == "default"
    result = report["results"][0]
    assert result["build_status"] == "passed", result["reason"]
    assert result["tokens"] > 0
    assert any("tools" in r for r in model_server.requests)


def test_factory_answer_schemas_work_with_strict_structured_outputs():
    """OpenAI-style providers get these schemas with strict mode, which needs every
    object closed and every property required."""
    from ymer.factory.architecture import architecture_schema
    from ymer.factory.brief import BRIEF_SCHEMA
    from ymer.factory.changes import SPEC_SCHEMA, plan_schema

    def problems(schema, path="$"):
        if isinstance(schema, dict):
            if schema.get("type") == "object":
                props = set(schema.get("properties", {}))
                if schema.get("additionalProperties") is not False:
                    yield f"{path} is open"
                if set(schema.get("required", [])) != props:
                    yield f"{path} has optional properties"
            for key, value in schema.items():
                yield from problems(value, f"{path}.{key}")
        elif isinstance(schema, list):
            for i, value in enumerate(schema):
                yield from problems(value, f"{path}[{i}]")

    for schema in (BRIEF_SCHEMA, architecture_schema(), SPEC_SCHEMA, plan_schema()):
        assert list(problems(schema)) == []


def test_a_models_output_limit_caps_every_request(monkeypatch):
    sent = []

    def post(url, body, api_key, timeout, retries=0):
        sent.append(body)
        return _reply("{}", finish="stop")

    monkeypatch.setattr("ymer.ai.providers._post_json", post)
    from ymer.ai.providers import AnthropicProvider, ChatRequest, capped

    chat = OpenAICompatibleProvider(model="m", base_url="http://h", api_key=None, timeout=5)
    chat.max_output_tokens = 4096
    chat.complete(ChatRequest(task="t", system="s", messages=[], max_tokens=16_000))
    ChatCompletionsAgent(chat, system="s", context="c", first="f").step()
    assert [b["max_tokens"] for b in sent] == [4096, 4096]
    claude = AnthropicProvider(
        model="c", effort=None, api_key="k", base_url=None, timeout=5, fallbacks=False
    )
    assert capped(claude, 32_000) == 32_000
    claude.max_output_tokens = 8000
    assert capped(claude, 32_000) == 8000 and capped(claude, 2000) == 2000


@pytest.mark.db
def test_checks_respect_ai_off(app, client, team, catalog):
    app.extensions["ymer_ai"].chat = None
    resp = client.post("/api/ai/models/local/check", headers=team.viewer.headers)
    assert resp.status_code == 503


@pytest.mark.db
def test_a_build_stops_when_its_model_id_now_means_another_model(
    app, client, team, catalog, model_server
):
    _planned(client, team)
    client.put(f"{team.url}/ai-models", json={"build": "local"}, headers=team.editor.headers)
    run = client.post(f"{team.url}/runs", headers=team.editor.headers).get_json()["run"]
    changed = [{**catalog[0], "model": "another-model"}, catalog[1]]
    settings = settings_for(app)
    app.extensions["ymer_settings"] = settings.model_copy(update={"ai_models": json.dumps(changed)})
    work_once(app)
    data = client.get(f"{team.url}/runs/{run['id']}", headers=team.viewer.headers).get_json()
    assert data["run"]["status"] == "failed"
    assert "local-coder is now another-model" in data["run"]["error"]
    assert not [r for r in model_server.requests if "tools" in r]
