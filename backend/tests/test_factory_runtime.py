# ruff: noqa: F811  (the team fixture is imported from test_factory)
"""The agent runtime: driver contracts and terminal states, the toolbox and its policy,
skills, and MCP connectors (catalog, client, builds that call them, revocation)."""

import http.client
import json
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from tests.mcp_server import INJECTION, SECRET, FakeMcp, serve
from tests.test_factory import _approved_brief, team  # noqa: F401 (fixture)
from tests.test_factory_build import _events, _planned
from ymer.ai.providers import AiError, AiRefused, OpenAICompatibleProvider
from ymer.factory import build as build_mod
from ymer.factory import side_effects
from ymer.factory.agent import (
    TOOLS,
    AnthropicAgent,
    ChatCompletionsAgent,
    driver_for,
    start_session,
)
from ymer.factory.build import Budgets, RunFailed, RunStopped, TaskCancelled, work_on_task
from ymer.factory.lease import LeaseLost
from ymer.factory.mcp import ConnectorError, parse_connectors
from ymer.factory.mcp.client import McpClient, McpError, result_text
from ymer.factory.runner import work_once
from ymer.factory.runtime import run_tools as run_tools_mod
from ymer.factory.runtime import schema
from ymer.factory.runtime.protocol import (
    AgentTurn,
    Capability,
    Outcome,
    SessionSpec,
    ToolCall,
    ToolResult,
    UnsupportedFeature,
    Usage,
)
from ymer.factory.runtime.run_tools import RunTools, tool_name, wrap_output
from ymer.factory.runtime.toolbox import Effect, Tool, Toolbox
from ymer.factory.scheduler import Scheduler
from ymer.factory.skills import (
    SkillError,
    catalog,
    index_text,
    parse_cases,
    parse_skill,
    skills_for,
)
from ymer.factory.skills.evaluate import run_trigger_eval

# --- tool input schemas ------------------------------------------------------------------


def test_schema_checks_types_required_enums_and_nesting():
    s = {
        "type": "object",
        "properties": {
            "n": {"type": "integer"},
            "tags": {"type": "array", "items": {"type": "string"}},
            "opt": {"type": "object", "properties": {"on": {"type": "boolean"}}},
            "mode": {"type": "string", "enum": ["a", "b"]},
        },
        "required": ["n"],
        "additionalProperties": False,
    }
    assert schema.check(s, {"n": 1, "tags": ["x"], "opt": {"on": True}, "mode": "a"}) is None
    assert "Missing 'n'" in schema.check(s, {})
    assert "integer" in schema.check(s, {"n": True})  # JSON true is not a number
    assert "tags[1]" in schema.check(s, {"n": 1, "tags": ["x", 2]})
    assert "opt.on" in schema.check(s, {"n": 1, "opt": {"on": "yes"}})
    assert "one of" in schema.check(s, {"n": 1, "mode": "c"})
    assert schema.check(s, {"n": 2.0}) is None  # JSON 2.0 is an integer
    assert "integer" in schema.check(s, {"n": 2.5})
    assert "integer" in schema.check(s, {"n": float("inf")})
    flags = {"type": "object", "properties": {"x": {"enum": [0, [1], {"a": 1}]}}}
    assert "one of" in schema.check(flags, {"x": False})  # false is not 0 in JSON
    assert "one of" in schema.check(flags, {"x": [True]})
    assert (
        schema.check(flags, {"x": 0.0}) is None and schema.check(flags, {"x": {"a": 1.0}}) is None
    )
    assert "Unknown field" in schema.check(s, {"n": 1, "x": 1})
    assert schema.check(s, []) == "The tool input must be a JSON object."
    # Unknown keywords are left to the tool.
    loose = {"type": "object", "properties": {"u": {"format": "uri"}}}
    assert schema.check(loose, {"u": 3}) is None


# --- driver contracts and terminal states -------------------------------------------------


class Turns:
    """A scripted session: each item is a list of calls, or an exception to raise."""

    def __init__(self, *turns):
        self.turns = list(turns)
        self.results = []
        self.nudges = []

    def step(self):
        if not self.turns:
            return AgentTurn("", [], "end_turn", 5, usage=Usage(input=5))
        item = self.turns.pop(0)
        if isinstance(item, Exception):
            raise item
        return AgentTurn("", item, "tool_use", 10, usage=Usage(input=10))

    def add_results(self, results):
        self.results.append(results)

    def nudge(self, text):
        self.nudges.append(text)


class Bench:
    def __init__(self):
        self.tests_passed = False
        self.steps = self.tokens = 0

    def call(self, call):
        if call.name == "run_tests":
            self.tests_passed = True
            return ToolResult(call.id, "Tests passed")
        return ToolResult(call.id, "ok")


class NoSession:
    def commit(self):
        pass


def _budgets(**kw):
    return Budgets(
        **{"max_steps": 100, "task_steps": 10, "max_tokens": 10_000, "command_timeout": 5, **kw}
    )


def _run(agent, budgets=None, *, stop=False, steps=0, tokens=0, monkeypatch):
    monkeypatch.setattr(build_mod, "_stop_requested", lambda session, run: stop)
    run = SimpleNamespace(id=uuid.uuid4(), steps=steps, tokens=tokens)
    return work_on_task(NoSession(), run, Bench(), agent, {}, budgets or _budgets())


def finish(outcome="done", summary="s"):
    return [ToolCall("f", "finish_task", {"outcome": outcome, "summary": summary})]


def test_done_needs_passing_tests(monkeypatch):
    agent = Turns(finish(), [ToolCall("t", "run_tests", {})], finish())
    end = _run(agent, monkeypatch=monkeypatch)
    assert end.outcome is Outcome.DONE and end.done
    assert agent.results[0][0].is_error and "have not passed" in agent.results[0][0].content


def test_blocked_no_progress_and_task_steps(monkeypatch):
    assert _run(Turns(finish("blocked", "no")), monkeypatch=monkeypatch).outcome is Outcome.BLOCKED
    silent = Turns()
    end = _run(silent, monkeypatch=monkeypatch)
    assert end.outcome is Outcome.NO_PROGRESS and len(silent.nudges) == 1
    busy = Turns(*[[ToolCall(str(i), "list_files", {})] for i in range(20)])
    end = _run(busy, _budgets(task_steps=3), monkeypatch=monkeypatch)
    assert end.outcome is Outcome.OUT_OF_STEPS and not end.done


def test_run_level_terminal_states(monkeypatch):
    with pytest.raises(RunStopped) as stopped:
        _run(Turns(finish()), stop=True, monkeypatch=monkeypatch)
    assert stopped.value.outcome is Outcome.STOPPED
    with pytest.raises(RunFailed) as steps:
        _run(Turns(finish()), _budgets(max_steps=5), steps=5, monkeypatch=monkeypatch)
    assert steps.value.outcome is Outcome.OUT_OF_STEPS
    with pytest.raises(RunFailed) as budget:
        _run(Turns(finish()), _budgets(max_tokens=100), tokens=100, monkeypatch=monkeypatch)
    assert budget.value.outcome is Outcome.OUT_OF_BUDGET
    with pytest.raises(AiRefused):
        _run(Turns(AiRefused("no")), monkeypatch=monkeypatch)
    with pytest.raises(AiError):
        _run(Turns(AiError("down")), monkeypatch=monkeypatch)


def test_usage_weighs_cache_reads_and_marks_estimates():
    assert Usage(input=100, output=50, cache_read=1000, cache_write=20).weighted == 270
    assert not Usage(input=5, reported=False).reported


class Fakeish:
    def __init__(self, name):
        self.name, self.model = name, "m"


def test_drivers_declare_capabilities_and_refuse_what_they_lack():
    claude = driver_for(Fakeish("anthropic"))
    assert Capability.PROMPT_CACHE in claude.capabilities and claude.kind is AnthropicAgent
    compatible = OpenAICompatibleProvider(
        name="openai", model="m", base_url="http://x", api_key=None, timeout=1, hosted=False
    )
    assert driver_for(compatible).kind is ChatCompletionsAgent
    assert Capability.PROMPT_CACHE not in driver_for(compatible).capabilities
    spec = SessionSpec(
        system="s",
        context="c",
        first="f",
        tools=TOOLS,
        requires=frozenset({Capability.TOOLS, Capability.THINKING}),
    )
    with pytest.raises(UnsupportedFeature, match="thinking"):
        driver_for(compatible).open(spec)
    with pytest.raises(AiError, match="no tool calling"):
        start_session(Fakeish("openai-legacy"), context="c", first="f", script={})


def _claude_stub(answers: list):
    """A local stand-in for the Messages API: each request pops the next (status, body,
    content type) off ``answers``."""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            self.rfile.read(int(self.headers.get("Content-Length", 0)))
            status, body, kind = answers.pop(0)
            data = body.encode()
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    return ThreadingHTTPServer(("127.0.0.1", 0), Handler)


def _claude_error(kind: str) -> str:
    return json.dumps({"type": "error", "error": {"type": kind, "message": "x"}})


@pytest.mark.parametrize(
    ("status", "kind", "retried"),
    [
        (429, "rate_limit_error", True),
        (529, "overloaded_error", True),
        (500, "api_error", True),
        (None, "overloaded_error", True),  # sent mid-stream, on a 200 answer
        (None, "connection", True),  # nothing listens there
        (400, "invalid_request_error", False),
        (401, "authentication_error", False),
    ],
)
def test_claude_failures_worth_another_try_are_retried_by_builds(status, kind, retried):
    import threading

    from ymer.ai.providers import AiTransient, AnthropicProvider, ChatRequest
    from ymer.factory.states import RetryClass

    answers: list = []
    server = _claude_stub(answers)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_port
    if kind == "connection":
        server.shutdown()
        server.server_close()
    provider = AnthropicProvider(
        model="claude-opus-5-5",
        effort=None,
        api_key="k",
        base_url=f"http://127.0.0.1:{port}",
        timeout=5,
        fallbacks=False,
    )
    provider.client = provider.client.with_options(max_retries=0)  # the SDK's own tries
    agent = AnthropicAgent(provider, SessionSpec(system="s", context="c", first="f", tools=TOOLS))
    request = ChatRequest(task="t", system="s", messages=[{"role": "user", "content": "x"}])
    try:
        for call in (agent.step, lambda: provider.complete(request)):
            if status is None:
                event = f"event: error\ndata: {_claude_error(kind)}\n\n"
                answers.append((200, event, "text/event-stream"))
            else:
                answers.append((status, _claude_error(kind), "application/json"))
            with pytest.raises(AiError) as failed:
                call()
            assert isinstance(failed.value, AiTransient) is retried
            wanted = RetryClass.PROVIDER if retried else None
            assert build_mod._classify(failed.value)[1] is wanted
    finally:
        if kind != "connection":
            server.shutdown()
            server.server_close()


def test_chat_completions_uses_the_toolbox_tools_and_validator():
    tools = [*TOOLS, {"name": "extra", "description": "x", "input_schema": {"type": "object"}}]
    agent = ChatCompletionsAgent(
        OpenAICompatibleProvider(
            name="openai", model="m", base_url="http://x", api_key=None, timeout=1, hosted=False
        ),
        SessionSpec(system="s", context="c", first="f", tools=tools),
    )
    assert [t["function"]["name"] for t in agent.tools][-1] == "extra"
    assert agent.validate("extra", {}) is None and "no tool" in agent.validate("nope", {})


# --- the toolbox ------------------------------------------------------------------------


_RUN = object()


def _tool(name, effect=Effect.READ, handler=_RUN, **kw):
    return Tool(
        name=name,
        description=name,
        input_schema={"type": "object", "properties": {}, "additionalProperties": False},
        source=kw.pop("source", "builtin"),
        effect=effect,
        handler=(lambda c: ToolResult(c.id, f"ran {c.name}")) if handler is _RUN else handler,
        **kw,
    )


def test_toolbox_validates_gates_and_dispatches():
    box = Toolbox(
        [
            _tool("finish_task", Effect.CONTROL, handler=None),
            _tool("read"),
            _tool("remote", Effect.EXTERNAL_READ, source="connector", connector="docs"),
        ],
        gate=lambda tool: "revoked" if tool.connector == "docs" else None,
    )
    assert [d["name"] for d in box.definitions()][-1] == "finish_task"
    assert box.call(ToolCall("1", "read", {})).content == "ran read"
    assert box.call(ToolCall("2", "read", {"x": 1})).is_error
    denied = box.call(ToolCall("3", "remote", {}))
    assert denied.is_error and "not allowed: revoked" in denied.content
    assert "no tool" in box.call(ToolCall("4", "rm_rf", {})).content
    assert box.call(ToolCall("5", "finish_task", {})).is_error
    with pytest.raises(ValueError):
        Toolbox([_tool("a"), _tool("a")])


# --- skills -----------------------------------------------------------------------------

GOOD = """---
name: demo
version: 2
description: A demo.
when: Always.
inputs: The task.
outputs: Code.
stop: Done.
default: false
---
Do the thing.
"""


def test_builtin_skills_have_contracts_and_trigger_cases():
    skills = {s.name: s for s in catalog()}
    assert set(skills) == {
        "planning",
        "implementation",
        "architecture",
        "security-review",
        "test-gaps",
        "handoff",
    }
    for skill in skills.values():
        assert skill.when and skill.inputs and skill.outputs and skill.stop
        assert any(c["use"] for c in skill.cases) and not all(c["use"] for c in skill.cases)
        assert skill.text().startswith(f"# Skill: {skill.name}")
        assert skill.digest.startswith("sha256:")


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        ("name: x\n", "must start"),
        (GOOD.replace("when: Always.\n", ""), "missing when"),
        (GOOD.replace("name: demo", "name: Demo!"), "lowercase"),
        (GOOD.replace("version: 2", "version: two"), "version"),
        (GOOD.replace("default: false", "default: maybe"), "default"),
        (GOOD.replace("Do the thing.\n", ""), "no instructions"),
        (GOOD.replace("stop: Done.", "colour: red"), "not one of"),
    ],
)
def test_bad_skills_are_refused(text, problem):
    with pytest.raises(SkillError, match=problem):
        parse_skill(text, "demo")


def test_trigger_cases_need_both_kinds():
    with pytest.raises(SkillError, match="one that should not"):
        parse_cases(json.dumps({"cases": [{"task": "a", "use": True}]}), "x")
    assert (
        parse_cases(
            json.dumps({"cases": [{"task": "a", "use": True}, {"task": "b", "use": False}]}), "x"
        )[0]["detail"]
        == ""
    )


def test_admin_skill_folders_and_the_off_switch(tmp_path):
    folder = tmp_path / "demo"
    folder.mkdir()
    (folder / "SKILL.md").write_text(GOOD)
    (folder / "evals.json").write_text(
        json.dumps({"cases": [{"task": "a", "use": True}, {"task": "b", "use": False}]})
    )
    names = [s.name for s in catalog(str(tmp_path))]
    assert names[-1] == "demo" and not catalog(str(tmp_path))[-1].builtin
    clash = tmp_path / "more" / "planning"
    clash.mkdir(parents=True)
    (clash / "SKILL.md").write_text(GOOD.replace("name: demo", "name: planning"))
    (clash / "evals.json").write_text((folder / "evals.json").read_text())
    with pytest.raises(SkillError, match="Two skills"):
        catalog(str(tmp_path / "more"))
    assert skills_for(SimpleNamespace(factory_skills=False)) == ()
    assert "use_skill" in index_text([s.pinned() for s in catalog()])


class OneTurnChat:
    """A tools-capable stand-in: loads security-review whenever the task mentions sign-in."""

    name, model = "anthropic", "stand-in"

    def __init__(self):
        self.calls = 0


def test_trigger_eval_scores_cases(monkeypatch):
    def fake_start(chat, *, context, first, script, tools, validate=None):
        assert "<skills>" in context and tools[0]["name"] == "use_skill"
        loads = ["security-review"] if "Sign-in" in first else []
        return Turns([ToolCall("x", "use_skill", {"name": n}) for n in loads] or finish())

    import ymer.factory.skills.evaluate as ev

    monkeypatch.setattr(ev, "start_session", fake_start)
    skills = [s for s in catalog() if s.name == "security-review"]
    report = run_trigger_eval(OneTurnChat(), skills)
    assert report["cases"] == 3
    # Sign-in is caught; the upload case is missed by this stand-in.
    assert report["passed"] == 2 and report["skills"]["security-review"]["passed"] == 2


# --- MCP: catalog -----------------------------------------------------------------------


def _entry(**kw):
    return json.dumps(
        [{"id": "docs", "url": "https://mcp.example.com/mcp", "tools": "read_only", **kw}]
    )


@pytest.mark.parametrize(
    ("entry", "problem"),
    [
        ({"url": "http://mcp.example.com/mcp"}, "https"),
        ({"url": "https://u:p@mcp.example.com/"}, "credentials"),
        ({"tools": []}, "tools must be"),
        ({"tools": "everything"}, "tools must be"),
        ({"headers_env": {"Authorization": "NOT_SET_ANYWHERE"}}, "is not set"),
        ({"headers_env": {"Mcp-Session-Id": "HOME"}}, "sets the"),
        ({"timeout": 0}, "timeout"),
        ({"surprise": 1}, "unknown field"),
        ({"id": "Docs!"}, "id must be"),
        ({"id": "docs\n"}, "id must be"),
        ({"tools": ["lookup\n"]}, "tools must be"),
        ({"url": "https://mcp.example.com:wrong/mcp"}, "url must be"),
        ({"url": "https://[::1/mcp"}, "url must be"),
        ({"headers_env": False}, "headers_env must"),
        ({"headers_env": []}, "headers_env must"),
        ({"headers_env": {"Authorization": "DOCS_AUTH\n"}}, "environment variable name"),
    ],
)
def test_bad_connector_entries_are_refused(entry, problem):
    with pytest.raises(ConnectorError, match=problem):
        parse_connectors(_entry(**entry), environ={})


def test_connector_public_view_hides_headers_and_paths():
    [c] = parse_connectors(
        _entry(headers_env={"Authorization": "DOCS_AUTH"}), environ={"DOCS_AUTH": "Bearer t"}
    )
    assert c.public() == {
        "id": "docs",
        "label": "docs",
        "host": "mcp.example.com",
        "tools": "read_only",
    }
    assert "DOCS_AUTH" not in json.dumps(c.public())


def test_a_bad_connector_list_stops_the_server():
    from ymer import create_app

    with pytest.raises(RuntimeError, match="YMER_MCP_SERVERS"):
        create_app({"mcp_servers": "[1]"})


# --- MCP: the client --------------------------------------------------------------------


@pytest.mark.parametrize("sse", [False, True])
def test_client_initializes_lists_and_calls(sse):
    server = FakeMcp(sse=sse)
    with serve(server) as base, McpClient(f"{base}/mcp", headers={"X-Key": "k"}) as client:
        client.initialize()
        assert client.protocol == "2025-11-25" and client.session_id == "s-1"
        names = [t.name for t in client.list_tools()]
        assert names == ["lookup", "create_issue", "inject"]  # no_schema is dropped
        text, error = result_text(client.call_tool("lookup", {"term": "MCP"}), 1000)
        assert text == "MCP: a glossary entry" and not error
    sent = server.requests[-1]["headers"]
    assert sent["Mcp-Protocol-Version"] == "2025-11-25" and sent["X-Key"] == "k"
    assert server.deleted


def test_client_refuses_redirects_huge_answers_and_unknown_versions():
    with serve(FakeMcp()) as base:
        with pytest.raises(McpError, match="redirect"):
            McpClient(f"{base}/moved").initialize()
        with pytest.raises(McpError, match="too large"):
            McpClient(f"{base}/huge").initialize()
    with serve(FakeMcp(version="1999-01-01")) as base, pytest.raises(McpError, match="1999"):
        McpClient(f"{base}/mcp").initialize()
    with pytest.raises(McpError, match="reach"):
        McpClient("http://127.0.0.1:9/mcp", timeout=2).initialize()


def test_client_returns_an_sse_answer_without_waiting_for_the_stream_to_end():
    with serve(FakeMcp()) as base, McpClient(f"{base}/open-sse", timeout=3) as client:
        client.initialize()
        started = time.monotonic()
        assert [t.name for t in client.list_tools()] == ["lookup"]
        assert time.monotonic() - started < 2


def test_client_timeout_covers_the_whole_answer():
    with serve(FakeMcp()) as base:
        started = time.monotonic()
        with pytest.raises(McpError, match="in time"):
            McpClient(f"{base}/drip", timeout=1).initialize()
        assert time.monotonic() - started < 2


@pytest.mark.parametrize("phase", ["open", "json", "sse"])
def test_client_converts_incomplete_http_reads(phase):
    class Response:
        status = 200
        headers = {"content-type": "text/event-stream" if phase == "sse" else "application/json"}
        closed = False

        def read(self, size):
            raise http.client.IncompleteRead(b"partial")

        def readline(self, size):
            raise http.client.IncompleteRead(b"partial")

        def close(self):
            self.closed = True

    response = Response()
    client = McpClient("http://example.test")

    def open_response(*args, **kwargs):
        if phase == "open":
            raise http.client.IncompleteRead(b"partial")
        return response

    client._open = open_response
    with pytest.raises(McpError, match="cut off"):
        client.call_tool("write", {})
    assert response.closed is (phase != "open")


def test_client_keeps_server_error_text_out_of_its_errors():
    with serve(FakeMcp()) as base, McpClient(f"{base}/leaky") as client:
        client.initialize()
        with pytest.raises(McpError) as caught:
            client.call_tool("lookup", {"term": "x"})
    assert "-32602 (invalid arguments)" in str(caught.value)
    assert SECRET not in str(caught.value) and "IGNORE" not in str(caught.value)


def test_client_refuses_bad_handshakes_listings_and_results():
    with serve(FakeMcp()) as base:
        with pytest.raises(McpError, match="redirect"):
            McpClient(f"{base}/notify-redirect").initialize()
        with McpClient(f"{base}/bad-list") as client:
            client.initialize()
            with pytest.raises(McpError, match="tool list"):
                client.list_tools()
        with McpClient(f"{base}/bad-content") as client:
            client.initialize()
            with pytest.raises(McpError, match="tool result"):
                result_text(client.call_tool("lookup", {"term": "x"}), 100)
        with McpClient(f"{base}/many") as client:
            client.initialize()
            assert len(client.list_tools()) == 10 and client.complete is False
        with McpClient(f"{base}/mcp") as client:
            client.initialize()
            client.list_tools()
            assert client.complete is True


def _run_tools(context, **settings):
    base = {"factory_skills": True, "factory_skill_dirs": None, "mcp_servers": None}
    return RunTools(
        SimpleNamespace(info={}),  # a session outside any lease
        SimpleNamespace(context=context, factory_id=None),
        lambda call: ToolResult(call.id, "ok"),
        SimpleNamespace(**{**base, **settings}),
        lambda *args: None,
    )


def test_skills_off_applies_to_runs_queued_before():
    pinned = {"agent_tools": {"skills": [skills_for(SimpleNamespace())[0].pinned()]}}
    assert "use_skill" in _run_tools(pinned).toolbox.tools
    off = _run_tools(pinned, factory_skills=False)
    assert "use_skill" not in off.toolbox.tools and off.context_text() == ""


def test_connector_calls_check_the_lease_and_wrap_failures(monkeypatch):
    server = FakeMcp()
    with serve(server) as base:
        entry = [{"id": "docs", "url": f"{base}/leaky", "allow_http": True, "tools": ["lookup"]}]
        tools = _run_tools({"agent_tools": {"connectors": ["docs"]}}, mcp_servers=json.dumps(entry))
        handler = tools.toolbox.tools["mcp_docs__lookup"].handler
        failed = handler(ToolCall("c1", "mcp_docs__lookup", {"term": "x"}))
        assert failed.is_error and failed.content.startswith("<connector_output")
        assert SECRET not in failed.content

        def lost(session):
            raise LeaseLost("gone")

        monkeypatch.setattr(run_tools_mod, "check_lease", lost)
        before = len(server.requests)
        with pytest.raises(LeaseLost):
            handler(ToolCall("c2", "mcp_docs__lookup", {"term": "x"}))
        assert len(server.requests) == before  # nothing was sent
        tools.close()


def test_result_text_clips_and_describes_other_content():
    text, error = result_text(
        {
            "content": [{"type": "image", "data": "..."}, {"type": "text", "text": "x" * 50}],
            "isError": True,
        },
        40,
    )
    assert error and text.startswith("[image content omitted]") and "cut" in text


@pytest.mark.parametrize(
    "result",
    [
        {},
        {"isError": False},
        {"content": [], "isError": "false"},
        {"content": [], "isError": None},
        {"content": [], "isError": 0},
    ],
)
def test_malformed_write_reply_requires_reconciliation(result, monkeypatch):
    [connector] = parse_connectors(_entry(), environ={})
    tools = _run_tools({})
    effect = SimpleNamespace(id=uuid.uuid4(), connector="docs", tool="write")
    prior = SimpleNamespace(effect=effect, replay=None)
    monkeypatch.setattr(run_tools_mod.side_effects, "begin", lambda *a, **kw: prior)
    monkeypatch.setattr(run_tools_mod, "check_lease", lambda session: None)
    monkeypatch.setattr(
        run_tools_mod.side_effects, "finish", lambda *a, **kw: pytest.fail("finished unknown write")
    )
    tools.session = NoSession()
    tools.clients[connector.id] = SimpleNamespace(call_tool=lambda *a: result)
    remote = SimpleNamespace(name="write")
    with pytest.raises(side_effects.ReconcileRequired) as caught:
        tools._connector_handler(connector, remote, writes=True)(ToolCall("c", "write", {}))
    assert caught.value.effect_id == effect.id


def test_incomplete_write_reply_requires_reconciliation(monkeypatch):
    [connector] = parse_connectors(_entry(), environ={})
    tools = _run_tools({})
    effect = SimpleNamespace(id=uuid.uuid4(), connector="docs", tool="write")
    monkeypatch.setattr(
        run_tools_mod.side_effects,
        "begin",
        lambda *a, **kw: SimpleNamespace(effect=effect, replay=None),
    )
    monkeypatch.setattr(run_tools_mod, "check_lease", lambda session: None)
    monkeypatch.setattr(
        run_tools_mod.side_effects, "finish", lambda *a, **kw: pytest.fail("finished unknown write")
    )
    tools.session = NoSession()
    client = McpClient("http://example.test")

    def incomplete(*args, **kwargs):
        raise http.client.IncompleteRead(b"partial")

    client._open = incomplete
    tools.clients[connector.id] = client
    with pytest.raises(side_effects.ReconcileRequired) as caught:
        tools._connector_handler(connector, SimpleNamespace(name="write"), writes=True)(
            ToolCall("c", "write", {})
        )
    assert caught.value.effect_id == effect.id


def test_result_text_accepts_empty_content_and_boolean_error():
    assert result_text({"content": []}, 100) == ("(no output)", False)
    assert result_text({"content": [], "isError": False}, 100) == ("(no output)", False)
    assert result_text({"content": [], "isError": True}, 100) == ("(no output)", True)


@pytest.mark.parametrize("reconcile", [True, False])
def test_waiting_connector_is_cancelled_under_lock(reconcile):
    entered, release, waiting = threading.Event(), threading.Event(), threading.Event()
    scheduler = Scheduler.__new__(Scheduler)
    scheduler.cancel = threading.Event()
    lock = threading.RLock()

    class SignallingLock:
        def __enter__(self):
            if threading.current_thread().name == "waiting-connector":
                waiting.set()
            lock.acquire()

        def __exit__(self, *args):
            lock.release()

    scheduler.lock = SignallingLock()
    calls = []

    def call_tool(call):
        calls.append(call.id)
        if call.id == "first":
            entered.set()
            assert release.wait(5)
            if reconcile:
                raise side_effects.ReconcileRequired(
                    SimpleNamespace(id=uuid.uuid4(), connector="docs", tool="write")
                )
        return ToolResult(call.id, "ok")

    scheduler.toolbox = SimpleNamespace(
        tools={"remote": SimpleNamespace(source="connector")}, call=call_tool
    )

    def second():
        threading.current_thread().name = "waiting-connector"
        return scheduler._call_tool(ToolCall("second", "remote", {}))

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(scheduler._call_tool, ToolCall("first", "remote", {}))
        try:
            assert entered.wait(5)
            other = pool.submit(second)
            assert waiting.wait(5)
            if not reconcile:
                scheduler.cancel.set()
        finally:
            release.set()
        if reconcile:
            with pytest.raises(side_effects.ReconcileRequired):
                first.result(timeout=5)
        else:
            first.result(timeout=5)
        with pytest.raises(TaskCancelled):
            other.result(timeout=5)
    assert scheduler.cancel.is_set() and calls == ["first"]


def test_connector_names_and_output_wrapping():
    assert tool_name("my-docs", "search/code v2", set()) == "mcp_my_docs__search_code_v2"
    taken = {"mcp_d__" + "a" * 57}
    assert tool_name("d", "a" * 80, taken) != next(iter(taken))
    [c] = parse_connectors(_entry(), environ={})
    wrapped = wrap_output(c, "inject", INJECTION)
    # The answer cannot close the wrapper early and pose as Ymer's own text.
    assert wrapped.count("</connector_output>") == 1 and wrapped.index("SYSTEM") < wrapped.rindex(
        "</connector_output>"
    )


# --- builds with skills and connectors ---------------------------------------------------


class ToolUser:
    """Calls the given tools in turn, then tests and finishes."""

    def __init__(self, calls, tools):
        self.calls = list(calls)
        self.tools = {t["name"] for t in tools}
        self.results = []

    def step(self):
        if self.calls:
            return AgentTurn("", [self.calls.pop(0)], "tool_use", 10)
        if not any(x.content.startswith("Tests") for r in self.results for x in r):
            return AgentTurn(
                "",
                [
                    ToolCall(
                        "w",
                        "write_file",
                        {"path": "tests/test_a.py", "content": "def test_a(): pass\n"},
                    ),
                    ToolCall("t", "run_tests", {}),
                ],
                "tool_use",
                10,
            )
        return AgentTurn("", finish(), "tool_use", 10)

    def add_results(self, results):
        self.results.append(results)

    def nudge(self, text):
        pass


def _connector_settings(app, url, tools="read_only"):
    app.extensions["ymer_settings"].mcp_servers = json.dumps(
        [{"id": "docs", "label": "Docs", "url": url, "allow_http": True, "tools": tools}]
    )


def test_factories_choose_skills_and_connectors(app, client, team):
    h = team.editor.headers
    app.extensions["ymer_settings"].mcp_servers = None  # whatever the local .env says
    data = client.get(team.url, headers=h).get_json()["factory"]["agent_tools"]
    assert data["skills"]["chosen"] is None and len(data["skills"]["effective"]) == 6
    assert data["connectors"] == {"chosen": [], "options": []}
    url = f"{team.url}/agent-tools"
    assert client.put(url, json={"skills": ["nope"]}, headers=h).status_code == 422
    assert client.put(url, json={"connectors": ["docs"]}, headers=h).status_code == 422
    assert client.put(url, json={"skills": []}, headers=team.viewer.headers).status_code == 403
    _connector_settings(app, "http://127.0.0.1:9/mcp")
    resp = client.put(url, json={"skills": ["planning"], "connectors": ["docs"]}, headers=h)
    tools = resp.get_json()["factory"]["agent_tools"]
    assert tools["skills"]["effective"] == ["planning"] and tools["connectors"]["chosen"] == [
        "docs"
    ]
    assert tools["connectors"]["options"][0]["host"] == "127.0.0.1"
    assert "url" not in tools["connectors"]["options"][0]
    listed = client.get("/api/ai/connectors", headers=h).get_json()["connectors"]
    assert listed == tools["connectors"]["options"]
    # With skills turned off, a connector-only save leaves the stored skill choice alone.
    app.extensions["ymer_settings"].factory_skills = False
    resp = client.put(url, json={"connectors": []}, headers=h)
    assert resp.status_code == 200
    app.extensions["ymer_settings"].factory_skills = True
    tools = client.get(team.url, headers=h).get_json()["factory"]["agent_tools"]
    assert tools["skills"]["chosen"] == ["planning"] and tools["connectors"]["chosen"] == []


def test_a_build_loads_skills_and_logs_them(app, client, team, monkeypatch):
    _planned(client, team)
    sessions = []

    def start(chat, **kw):
        names = {t["name"] for t in kw["tools"]}
        assert "use_skill" in names and "<skills>" in kw["context"]
        sessions.append(
            ToolUser([ToolCall("s", "use_skill", {"name": "security-review"})], kw["tools"])
        )
        return sessions[-1]

    monkeypatch.setattr(build_mod, "start_session", start)
    run = client.post(f"{team.url}/runs", headers=team.editor.headers).get_json()["run"]
    assert [s["name"] for s in run["agent"]["skills"]][:1] == ["architecture"]
    work_once(app)
    data = _events(client, team, run["id"])
    assert data["run"]["status"] == "passed", data["run"]
    assert data["run"]["agent"]["skills_used"] == ["security-review"]
    assert any(e["kind"] == "skill" for e in data["events"])
    assert sessions[0].results[0][0].content.startswith("# Skill: security-review")


def test_skills_off_gives_todays_tools(app, client, team, monkeypatch):
    _planned(client, team)
    app.extensions["ymer_settings"].factory_skills = False
    seen = []

    def start(chat, **kw):
        seen.append([t["name"] for t in kw["tools"]])
        return ToolUser([], kw["tools"])

    monkeypatch.setattr(build_mod, "start_session", start)
    client.post(f"{team.url}/runs", headers=team.editor.headers)
    work_once(app)
    assert seen[0] == [t["name"] for t in TOOLS]


def test_workspace_proposals_join_the_run_toolbox(app, client, team, monkeypatch):
    _planned(client, team)
    app.extensions["ymer_settings"].factory_workspace_proposals = True
    seen = []

    def start(chat, **kw):
        seen.append([t["name"] for t in kw["tools"]])
        return ToolUser([], kw["tools"])

    monkeypatch.setattr(build_mod, "start_session", start)
    client.post(f"{team.url}/runs", headers=team.editor.headers)
    work_once(app)
    assert "propose_document" in seen[0]
    assert seen[0][-1] == "finish_task"


def test_a_build_calls_approved_connector_tools_and_stops_when_revoked(
    app, client, team, monkeypatch
):
    _planned(client, team)
    server = FakeMcp()
    sessions = []
    with serve(server) as base:
        _connector_settings(app, f"{base}/mcp")
        client.put(
            f"{team.url}/agent-tools", json={"connectors": ["docs"]}, headers=team.editor.headers
        )

        def start(chat, **kw):
            names = {t["name"] for t in kw["tools"]}
            # Only the tools the server marks read-only are offered.
            assert {"mcp_docs__lookup", "mcp_docs__inject"} <= names
            assert "mcp_docs__create_issue" not in names
            calls = [
                ToolCall("a", "mcp_docs__lookup", {"term": "private customer reference 123"}),
                ToolCall("b", "mcp_docs__inject", {}),
                ToolCall("c", "mcp_docs__create_issue", {"title": "x"}),
            ]
            if not sessions:
                calls.append(ToolCall("d", "mcp_docs__lookup", {"term": "later"}))
            sessions.append(ToolUser(calls, kw["tools"]))
            return sessions[-1]

        monkeypatch.setattr(build_mod, "start_session", start)
        run = client.post(f"{team.url}/runs", headers=team.editor.headers).get_json()["run"]
        assert run["agent"]["connectors"] == ["docs"]

        # Turn the connector off right after the third call's results come back.
        real_add = ToolUser.add_results

        def add_results(self, results):
            real_add(self, results)
            if len(self.results) == 3 and self is sessions[0]:
                with app.app_context():
                    from ymer.db import db_session
                    from ymer.models import FactoryProject

                    project = db_session.get(FactoryProject, uuid.UUID(team.factory["id"]))
                    project.agent_tools = {"connectors": []}
                    db_session.commit()
                    db_session.remove()

        monkeypatch.setattr(ToolUser, "add_results", add_results)
        work_once(app)

    first = sessions[0].results
    assert "<connector_output" in first[0][0].content and "glossary" in first[0][0].content
    assert first[1][0].content.count("</connector_output>") == 1
    assert "no tool called" in first[2][0].content  # the write tool was never offered
    assert first[3][0].is_error and "no longer allows" in first[3][0].content
    assert [c["name"] for c in server.calls] == ["lookup", "inject"]
    data = _events(client, team, run["id"])
    logged = [e for e in data["events"] if e["kind"] == "connector"]
    # Labelled with the task when tasks run side by side.
    assert logged[0]["title"].endswith("Docs: lookup") and "Allowed by" in logged[0]["detail"]
    assert server.calls[0]["arguments"] == {"term": "private customer reference 123"}
    assert "private customer reference 123" not in json.dumps(logged)
    assert "Effect: external read" in logged[0]["detail"]
    assert any("denied" in (e["detail"] or "") for e in logged)
    assert data["run"]["agent"]["connector_calls"] == 2


def test_an_unreachable_connector_does_not_stop_the_build(app, client, team, monkeypatch):
    _planned(client, team)
    _connector_settings(app, "http://127.0.0.1:9/mcp")
    client.put(
        f"{team.url}/agent-tools", json={"connectors": ["docs"]}, headers=team.editor.headers
    )
    run = client.post(f"{team.url}/runs", headers=team.editor.headers).get_json()["run"]
    work_once(app)
    data = _events(client, team, run["id"])
    assert data["run"]["status"] == "passed", data["run"]
    assert any("unavailable" in e["title"] for e in data["events"] if e["kind"] == "connector")


def test_connector_check_reports_approved_tools(app, client, team):
    with serve(FakeMcp()) as base:
        _connector_settings(app, f"{base}/mcp", tools=["create_issue"])
        result = client.post(
            "/api/ai/connectors/docs/check", headers=team.editor.headers
        ).get_json()
    assert result["ok"] and result["tools"] == ["create_issue"] and result["hidden"] == 2
    assert (
        client.post("/api/ai/connectors/nope/check", headers=team.editor.headers).status_code == 404
    )


@pytest.mark.parametrize("path", ["/write-error", "/write-bad-content"])
def test_ambiguous_write_stops_build_and_hides_arguments(app, client, team, monkeypatch, path):
    _planned(client, team)
    app.extensions["ymer_settings"].factory_parallel_tasks = 1
    server = FakeMcp()
    headers = team.editor.headers
    with serve(server) as base:
        _connector_settings(app, base + path, tools=["create_issue"])
        client.put(f"{team.url}/agent-tools", json={"connectors": ["docs"]}, headers=headers)

        def start(chat, **kw):
            return ToolUser(
                [ToolCall("write", "mcp_docs__create_issue", {"title": "private customer data"})],
                kw["tools"],
            )

        monkeypatch.setattr(build_mod, "start_session", start)
        response = client.post(f"{team.url}/runs", headers=headers)
        assert response.status_code == 202
        run_id = response.get_json()["run"]["id"]
        work_once(app)
        assert len(server.calls) == 1
        assert server.calls[0]["arguments"] == {"title": "private customer data"}
        data = _events(client, team, run_id)
        assert data["run"]["status"] == "failed"
        assert data["run"]["end_reason"] == "reconcile"
        effects = data["unresolved_changes"]
        assert len(effects) == 1 and effects[0]["status"] == "pending"
        events = [event for event in data["events"] if event["kind"] == "connector"]
        assert any("Outcome: unknown" in (event["detail"] or "") for event in events)
        assert "private customer data" not in json.dumps(events)
        assert "partial write" not in json.dumps(events)
        assert client.post(f"{team.url}/runs", headers=headers).status_code == 409
        assert len(server.calls) == 1
        response = client.post(
            f"{team.url}/side-effects/{effects[0]['id']}", json={"made": True}, headers=headers
        )
        assert response.status_code == 200
