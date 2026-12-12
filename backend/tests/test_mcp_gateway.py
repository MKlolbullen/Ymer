# ruff: noqa: F811  (the team fixture is imported from test_factory)
"""Ymer's read-only MCP gateway (roadmap YM-06-03): scoped tokens, the same access
rules as the UI, guessed ids learn nothing, secrets stay out, revocation is immediate."""

import json
import threading
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from werkzeug.serving import make_server

from tests.factories import make_page, make_user, make_workspace
from tests.test_factory import _approved_brief, team  # noqa: F401 (fixture)
from tests.test_factory_scaling import _factory, live, owner  # noqa: F401 (fixtures)
from ymer.app import settings_for
from ymer.db import db_session
from ymer.factory.mcp.client import McpClient, McpError
from ymer.mcp import hash_token
from ymer.models import AuditEvent, McpToken

pytestmark = pytest.mark.db

SECRET = "ghp_" + "A1b2C3d4E5" * 4


def _token(client, team, actor=None, **body) -> tuple[str, dict]:
    actor = actor or team.viewer
    resp = client.post(
        f"/api/workspaces/{team.ws.id}/mcp-tokens",
        json={"name": "Claude Code", **body},
        headers=actor.headers,
    )
    assert resp.status_code == 201, resp.get_json()
    data = resp.get_json()
    return data["secret"], data["token"]


def _rpc(client, token, method, params=None, *, msg_id=1, headers=None):
    message = {"jsonrpc": "2.0", "method": method}
    if msg_id is not None:
        message["id"] = msg_id
    if params is not None:
        message["params"] = params
    return client.post(
        "/api/mcp",
        data=json.dumps(message),
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "Authorization": f"Bearer {token}",
            **(headers or {}),
        },
    )


def _call(client, token, tool, **args):
    resp = _rpc(client, token, "tools/call", {"name": tool, "arguments": args})
    assert resp.status_code == 200, resp.get_data(as_text=True)
    return resp.get_json()


def _ok(answer) -> dict:
    assert "result" in answer and not answer["result"]["isError"], answer
    return answer["result"]["structuredContent"]


def _error_text(answer) -> str:
    assert answer["result"]["isError"], answer
    return answer["result"]["content"][0]["text"]


def _planned(client, team) -> None:
    h = team.editor.headers
    _approved_brief(client, team)
    resp = client.post(f"{team.url}/architecture", json={"stack": "static-web"}, headers=h)
    assert resp.status_code in (200, 201), resp.get_json()


def test_a_token_is_shown_once_and_stored_hashed(client, team):
    secret, token = _token(client, team)
    assert secret.startswith("ymr_") and token["prefix"] == secret[:10]
    row = db_session.get(McpToken, uuid.UUID(token["id"]))
    assert row.token_hash == hash_token(secret) and secret not in json.dumps(token)
    listed = client.get(
        f"/api/workspaces/{team.ws.id}/mcp-tokens", headers=team.viewer.headers
    ).get_json()
    assert [t["id"] for t in listed["tokens"]] == [token["id"]]
    assert secret not in json.dumps(listed)
    # Someone else's tokens are not theirs to see; the owner sees all.
    other = client.get(f"/api/workspaces/{team.ws.id}/mcp-tokens", headers=team.editor.headers)
    assert other.get_json()["tokens"] == []
    owner = client.get(f"/api/workspaces/{team.ws.id}/mcp-tokens", headers=team.owner.headers)
    assert [t["mine"] for t in owner.get_json()["tokens"]] == [False]
    assert db_session.query(AuditEvent).filter_by(action="mcp.token_create").count() == 1


def test_the_handshake_and_the_tool_list(client, team):
    secret, _ = _token(client, team)
    init = _rpc(client, secret, "initialize", {"protocolVersion": "2025-06-18"}).get_json()
    assert init["result"]["protocolVersion"] == "2025-06-18"
    assert init["result"]["capabilities"] == {"tools": {"listChanged": False}}
    newest = _rpc(client, secret, "initialize", {"protocolVersion": "1999-01-01"}).get_json()
    assert newest["result"]["protocolVersion"] == "2025-11-25"
    assert _rpc(client, secret, "notifications/initialized", msg_id=None).status_code == 202
    tools = _rpc(client, secret, "tools/list").get_json()["result"]["tools"]
    assert {t["name"] for t in tools} == {
        "list_projects",
        "get_project",
        "get_brief",
        "get_architecture",
        "list_tasks",
        "get_request",
    }
    assert all(t["annotations"]["readOnlyHint"] for t in tools)
    assert _rpc(client, secret, "resources/list").get_json()["error"]["code"] == -32601
    bad = _rpc(client, secret, "tools/call", {"name": "delete_everything", "arguments": {}})
    assert bad.get_json()["error"]["code"] == -32602
    extra = _rpc(client, secret, "tools/call", {"name": "list_projects", "arguments": {"sql": "1"}})
    assert extra.get_json()["error"]["code"] == -32602
    assert client.get("/api/mcp").status_code == 405
    batch = client.post(
        "/api/mcp",
        json=[{"jsonrpc": "2.0", "id": 1, "method": "ping"}],
        headers={"Authorization": f"Bearer {secret}"},
    )
    assert batch.status_code == 400
    wrong = _rpc(client, secret, "ping", headers={"MCP-Protocol-Version": "2020-01-01"})
    assert wrong.status_code == 400


def test_calls_without_a_valid_token_are_refused(client, team):
    for header in ({}, {"Authorization": "Bearer nope"}, {"Authorization": "Bearer ymr_nope"}):
        resp = client.post(
            "/api/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"}, headers=header
        )
        assert resp.status_code == 401
        assert resp.headers["WWW-Authenticate"].startswith("Bearer")
    # A normal sign-in token is not an MCP token.
    resp = client.post(
        "/api/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"}, headers=team.owner.headers
    )
    assert resp.status_code == 401


def test_a_person_reads_what_they_can_read(client, team):
    secret, _ = _token(client, team)
    projects = _ok(_call(client, secret, "list_projects"))["projects"]
    assert [p["id"] for p in projects] == [team.factory["id"]]
    assert projects[0]["brief_approved"] is False
    refused = _error_text(_call(client, secret, "get_brief", project_id=team.factory["id"]))
    assert "not approved" in refused
    _planned(client, team)
    brief = _ok(_call(client, secret, "get_brief", project_id=team.factory["id"]))
    assert brief["brief"] and brief["approved_at"]
    arch = _ok(_call(client, secret, "get_architecture", project_id=team.factory["id"]))
    assert arch["stack"] == "static-web" and arch["architecture"]
    tasks = _ok(_call(client, secret, "list_tasks", project_id=team.factory["id"]))["tasks"]
    assert tasks and all(t["status"] for t in tasks)
    todo = _ok(_call(client, secret, "list_tasks", project_id=team.factory["id"], status="to do"))
    assert len(todo["tasks"]) == len(tasks)
    project = _ok(_call(client, secret, "get_project", project_id=team.factory["id"]))
    assert project["has_brief"] and project["tasks"] == {"To do": len(tasks)}
    # Nothing sensitive in the project summary.
    assert not {"customer", "budget", "delivery", "agent_tools"} & set(project)
    calls = db_session.query(AuditEvent).filter_by(action="mcp.tool_call").count()
    assert calls >= 7


def test_other_workspaces_and_guessed_ids_answer_not_found(client, app, team):
    stranger = make_user(app, "stranger")
    theirs = make_workspace(stranger)
    their_factory = client.post(
        f"/api/workspaces/{theirs.id}/pages",
        json={"type": "factory", "title": "Secret app"},
        headers=stranger.headers,
    ).get_json()["page"]
    plain = make_page(team.ws, "Just a page")
    secret, _ = _token(client, team)
    answers = {
        _error_text(_call(client, secret, "get_project", project_id=pid))
        for pid in (their_factory["id"], str(uuid.uuid4()), str(plain.id), "not-a-uuid")
    }
    assert answers == {"Project not found."}
    names = [p["title"] for p in _ok(_call(client, secret, "list_projects"))["projects"]]
    assert "Secret app" not in names
    # A token cannot be made for a project one cannot see, or for another workspace.
    resp = client.post(
        f"/api/workspaces/{team.ws.id}/mcp-tokens",
        json={"name": "x", "factory_ids": [their_factory["id"]]},
        headers=team.viewer.headers,
    )
    assert resp.status_code == 404
    resp = client.post(
        f"/api/workspaces/{theirs.id}/mcp-tokens", json={"name": "x"}, headers=team.viewer.headers
    )
    assert resp.status_code == 404


def test_a_token_narrowed_to_one_project_sees_only_that_one(client, team):
    second = client.post(
        f"/api/workspaces/{team.ws.id}/pages",
        json={"type": "factory", "title": "Second app"},
        headers=team.editor.headers,
    ).get_json()["page"]
    secret, token = _token(client, team, factory_ids=[team.factory["id"]])
    assert token["factory_ids"] == [team.factory["id"]]
    projects = _ok(_call(client, secret, "list_projects"))["projects"]
    assert [p["id"] for p in projects] == [team.factory["id"]]
    assert _error_text(_call(client, secret, "get_project", project_id=second["id"])) == (
        "Project not found."
    )
    wide, _ = _token(client, team)
    assert len(_ok(_call(client, wide, "list_projects"))["projects"]) == 2


def test_revoking_leaving_or_expiry_ends_access_at_once(client, team):
    secret, token = _token(client, team)
    assert _rpc(client, secret, "ping").status_code == 200
    # Another member cannot revoke it; the owner can.
    url = f"/api/workspaces/{team.ws.id}/mcp-tokens/{token['id']}"
    assert client.delete(url, headers=team.editor.headers).status_code == 404
    assert client.delete(url, headers=team.owner.headers).status_code == 200
    assert _rpc(client, secret, "ping").status_code == 401

    secret, token = _token(client, team)
    row = db_session.get(McpToken, uuid.UUID(token["id"]))
    row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    db_session.commit()
    assert _rpc(client, secret, "ping").status_code == 401

    secret, _ = _token(client, team)
    resp = client.delete(
        f"/api/workspaces/{team.ws.id}/members/{team.viewer.user.id}", headers=team.owner.headers
    )
    assert resp.status_code in (200, 204)
    assert _rpc(client, secret, "ping").status_code == 401


def test_secrets_in_project_text_are_redacted(client, team):
    h = team.editor.headers
    client.put(f"{team.url}/sources", json={"page_ids": [str(team.spec.id)]}, headers=h)
    data = client.post(f"{team.url}/brief", headers=h).get_json()["factory"]
    assert data["questions"], "the demo model asks questions"
    first, *rest = data["questions"]
    client.patch(
        f"{team.url}/questions/{first['id']}",
        json={"answer": f"Use the key {SECRET} for the bank API."},
        headers=h,
    )
    for q in rest:
        client.patch(f"{team.url}/questions/{q['id']}", json={"status": "dismissed"}, headers=h)
    assert client.post(f"{team.url}/approve", headers=h).status_code == 200
    secret, _ = _token(client, team)
    answer = _call(client, secret, "get_brief", project_id=team.factory["id"])
    text = json.dumps(answer)
    assert SECRET not in text and "[redacted]" in text


def test_browser_origins_other_than_ymer_are_refused(client, team):
    secret, _ = _token(client, team)
    evil = _rpc(client, secret, "ping", headers={"Origin": "https://evil.example"})
    assert evil.status_code == 403
    own = settings_for(client.application).cors_origins[0]
    assert _rpc(client, secret, "ping", headers={"Origin": own}).status_code == 200


def test_the_gateway_can_be_turned_off(client, team):
    secret, _ = _token(client, team)
    settings = settings_for(client.application)
    settings.mcp_gateway = False
    try:
        assert _rpc(client, secret, "ping").status_code == 404
        resp = client.post(
            f"/api/workspaces/{team.ws.id}/mcp-tokens",
            json={"name": "x"},
            headers=team.viewer.headers,
        )
        assert resp.status_code == 404
    finally:
        settings.mcp_gateway = True


def test_an_mcp_client_reads_a_planned_project_over_http(live, owner):
    """End to end over real HTTP, with Ymer's own MCP client (as a build uses it)."""
    from ymer.mcp import issue
    from ymer.models import User

    url, factory_id = _factory(live, owner)
    with live.app_context():
        user = db_session.get(User, owner.user_id)
        _row, secret = issue(db_session, user=user, workspace_id=owner.ws_id, name="e2e", days=1)
        db_session.commit()
        db_session.remove()
    server = make_server("127.0.0.1", 0, live, threaded=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    endpoint = f"http://127.0.0.1:{server.server_port}/api/mcp"
    try:
        with McpClient(endpoint, headers={"Authorization": f"Bearer {secret}"}) as mcp:
            info = mcp.initialize()
            assert info["serverInfo"]["name"] == "ymer"
            names = {t.name for t in mcp.list_tools()}
            assert {"list_projects", "list_tasks"} <= names
            listed = mcp.call_tool("list_projects", {})["structuredContent"]["projects"]
            assert [p["id"] for p in listed] == [str(factory_id)]
            tasks = mcp.call_tool("list_tasks", {"project_id": str(factory_id)})
            assert tasks["structuredContent"]["tasks"]
        with (
            pytest.raises(McpError),
            McpClient(endpoint, headers={"Authorization": "Bearer ymr_wrong"}) as bad,
        ):
            bad.initialize()
    finally:
        server.shutdown()
        with live.app_context():
            db_session.query(McpToken).filter(McpToken.workspace_id == owner.ws_id).delete()
            db_session.commit()
            db_session.remove()
