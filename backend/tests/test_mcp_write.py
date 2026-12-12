# ruff: noqa: F811  (the team fixture is imported from test_factory)
"""Governed write tools on Ymer's MCP gateway (roadmap YM-06-04): write tokens only ask,
a person applies; duplicate calls are safe; nothing releases or deploys."""

import uuid

import pytest

from tests.test_factory import team  # noqa: F401 (fixture)
from tests.test_factory_ci import _build
from tests.test_mcp_gateway import _call, _error_text, _ok, _rpc, _token
from ymer.db import db_session
from ymer.factory.build import read_tasks
from ymer.factory.releases import current_files
from ymer.factory.runner import work_once
from ymer.models import (
    AuditEvent,
    FactoryCiRun,
    FactoryDeployment,
    FactoryProject,
    FactoryRelease,
    McpRequest,
)

pytestmark = pytest.mark.db

WRITE_TOOLS = {"propose_task_update", "apply_patch_to_attempt", "run_check", "request_approval"}


def _fid(team) -> uuid.UUID:
    return uuid.UUID(team.factory["id"])


def _writer(client, team) -> str:
    secret, token = _token(client, team, actor=team.editor, scope="write")
    assert token["scope"] == "write"
    return secret


def _tasks(team) -> list[dict]:
    project = db_session.get(FactoryProject, _fid(team))
    db_session.expire_all()
    return read_tasks(db_session, project.tasks_page_id)


def _decide(client, team, request_id, decision="apply", actor=None, note=""):
    return client.post(
        f"/api/workspaces/{team.ws.id}/mcp-requests/{request_id}/decision",
        json={"decision": decision, "note": note},
        headers=(actor or team.editor).headers,
    )


def test_read_tokens_cannot_write_and_viewers_cannot_make_write_tokens(app, client, team):
    _build(app, client, team)
    resp = client.post(
        f"/api/workspaces/{team.ws.id}/mcp-tokens",
        json={"name": "x", "scope": "write"},
        headers=team.viewer.headers,
    )
    assert resp.status_code == 403
    reader, _ = _token(client, team, actor=team.editor)
    names = {t["name"] for t in _rpc(client, reader, "tools/list").get_json()["result"]["tools"]}
    assert not names & WRITE_TOOLS and "get_request" in names
    answer = _call(client, reader, "run_check", project_id=str(_fid(team)), idempotency_key="k" * 8)
    assert "can only read" in _error_text(answer)

    writer = _writer(client, team)
    tools = _rpc(client, writer, "tools/list").get_json()["result"]["tools"]
    by_name = {t["name"]: t for t in tools}
    assert set(by_name) >= WRITE_TOOLS
    assert by_name["run_check"]["annotations"]["readOnlyHint"] is False
    assert by_name["list_projects"]["annotations"]["readOnlyHint"] is True
    # No tool releases, publishes or deploys.
    assert not any(n.startswith(("release", "deploy", "publish")) for n in by_name)


def test_arguments_are_checked_strictly(app, client, team):
    _build(app, client, team)
    writer = _writer(client, team)
    fid = str(_fid(team))
    for args in (
        {"project_id": fid, "idempotency_key": "short"},  # pattern
        {"project_id": fid, "idempotency_key": "bad key with spaces"},
        {"project_id": 5, "idempotency_key": "key-00001"},  # type
        {"project_id": fid},  # missing key
        {"project_id": fid, "idempotency_key": "key-00001", "force": True},  # unknown
    ):
        resp = _rpc(client, writer, "tools/call", {"name": "run_check", "arguments": args})
        assert resp.get_json()["error"]["code"] == -32602, args
    resp = _rpc(
        client,
        writer,
        "tools/call",
        {
            "name": "request_approval",
            "arguments": {
                "project_id": fid,
                "action": "publish",
                "reason": "x",
                "idempotency_key": "key-00002",
            },
        },
    )
    assert "must be one of" in resp.get_json()["error"]["message"]
    assert db_session.query(McpRequest).count() == 0


def test_a_task_update_waits_for_a_person_and_duplicates_are_safe(app, client, team):
    _build(app, client, team)
    writer = _writer(client, team)
    fid = str(_fid(team))
    task = _tasks(team)[0]
    args = {
        "project_id": fid,
        "task_id": task["row_id"],
        "status": "In progress",
        "detail": "Redo the CLI flags.",
        "reason": "The flags are wrong.",
        "idempotency_key": "task-update-1",
    }
    first = _ok(_call(client, writer, "propose_task_update", **args))
    assert first["status"] == "pending" and first["kind"] == "task_update"
    again = _ok(_call(client, writer, "propose_task_update", **args))
    assert again["request_id"] == first["request_id"] and again["replayed"] is True
    assert db_session.query(McpRequest).count() == 1
    other = _call(client, writer, "propose_task_update", **{**args, "status": "Done"})
    assert "already used for a different call" in _error_text(other)
    unknown = _call(
        client,
        writer,
        "propose_task_update",
        **{**args, "status": "Shipped", "idempotency_key": "task-update-2"},
    )
    assert "Unknown status" in _error_text(unknown)
    # Nothing changed yet.
    assert _tasks(team)[0]["status"] == task["status"]

    listed = client.get(
        f"/api/workspaces/{team.ws.id}/mcp-requests?status=pending", headers=team.viewer.headers
    ).get_json()["requests"]
    assert [r["request_id"] for r in listed] == [first["request_id"]]
    assert (
        listed[0]["token_name"] == "Claude Code" and listed[0]["payload"]["status"] == "In progress"
    )
    assert _decide(client, team, first["request_id"], actor=team.viewer).status_code == 403
    resp = _decide(client, team, first["request_id"], note="ok")
    assert resp.status_code == 200 and resp.get_json()["request"]["status"] == "applied"
    now = _tasks(team)[0]
    assert now["status"] == "In progress" and now["detail"] == "Redo the CLI flags."
    assert _decide(client, team, first["request_id"]).status_code == 409
    polled = _ok(_call(client, writer, "get_request", request_id=first["request_id"]))
    assert polled["status"] == "applied" and polled["review_note"] == "ok"
    assert db_session.query(AuditEvent).filter_by(action="mcp.request_review").count() == 1

    # A person can say no.
    stale = _ok(
        _call(
            client,
            writer,
            "propose_task_update",
            **{**args, "status": "Done", "idempotency_key": "task-update-3"},
        )
    )
    assert _decide(client, team, stale["request_id"], decision="reject").status_code == 200
    # A request about a task that changed since it was asked is refused, not applied
    # over the newer change.
    second = _ok(
        _call(
            client,
            writer,
            "propose_task_update",
            project_id=fid,
            task_id=task["row_id"],
            status="Done",
            idempotency_key="task-update-5",
        )
    )
    first_of_two = _ok(
        _call(
            client,
            writer,
            "propose_task_update",
            project_id=fid,
            task_id=task["row_id"],
            status="To do",
            idempotency_key="task-update-6",
        )
    )
    assert _decide(client, team, first_of_two["request_id"]).status_code == 200
    resp = _decide(client, team, second["request_id"])
    assert resp.status_code == 409 and "changed since" in resp.get_json()["message"]
    assert _tasks(team)[0]["status"] == "To do"


def test_a_patch_is_held_apart_and_merged_only_when_applied(app, client, team):
    _build(app, client, team)
    writer = _writer(client, team)
    fid = str(_fid(team))
    files = current_files(db_session, _fid(team))
    path = sorted(p for p in files if p.endswith(".py"))[0]

    unsafe = _call(
        client,
        writer,
        "apply_patch_to_attempt",
        project_id=fid,
        files={"../etc/passwd": "x"},
        idempotency_key="patch-0001",
    )
    assert "safe relative path" in _error_text(unsafe)
    one = _ok(
        _call(
            client,
            writer,
            "apply_patch_to_attempt",
            project_id=fid,
            files={path: files[path] + "\n# first\n", "NOTES.md": "hello\n"},
            summary="Add notes",
            idempotency_key="patch-0002",
        )
    )
    assert one["status"] == "pending" and one["result"]["paths"] == sorted([path, "NOTES.md"])
    two = _ok(
        _call(
            client,
            writer,
            "apply_patch_to_attempt",
            project_id=fid,
            files={path: files[path] + "\n# second\n"},
            idempotency_key="patch-0003",
        )
    )
    db_session.expire_all()
    assert current_files(db_session, _fid(team)) == files  # nothing written yet

    applied = _decide(client, team, one["request_id"]).get_json()["request"]
    assert applied["status"] == "applied" and applied["result"]["conflicts"] == []
    db_session.expire_all()
    now = current_files(db_session, _fid(team))
    assert now["NOTES.md"] == "hello\n" and now[path].endswith("# first\n")
    # The second attempt edits the same lines the first one changed: a conflict, and
    # the working files stay as they are.
    clash = _decide(client, team, two["request_id"]).get_json()["request"]
    assert clash["status"] == "failed" and clash["result"]["conflicts"] == [path]
    db_session.expire_all()
    assert current_files(db_session, _fid(team)) == now


def test_run_check_queues_once_per_key_and_never_twice_at_a_time(app, client, team):
    _build(app, client, team)
    writer = _writer(client, team)
    fid = str(_fid(team))
    first = _ok(_call(client, writer, "run_check", project_id=fid, idempotency_key="check-001"))
    assert first["status"] == "done" and first["result"] == {"checks": 2, "already_running": False}
    again = _ok(_call(client, writer, "run_check", project_id=fid, idempotency_key="check-001"))
    assert again["request_id"] == first["request_id"]
    busy = _ok(_call(client, writer, "run_check", project_id=fid, idempotency_key="check-002"))
    assert busy["result"] == {"checks": 2, "already_running": True}
    assert db_session.query(FactoryCiRun).filter_by(factory_id=_fid(team)).count() == 2
    assert work_once(app) is True
    ci = db_session.query(FactoryCiRun).filter_by(factory_id=_fid(team), number=2).one()
    db_session.refresh(ci)
    assert ci.trigger == "mcp" and ci.status == "passed"


def test_approvals_record_a_yes_but_nothing_releases_or_deploys(app, client, team):
    _build(app, client, team)
    writer = _writer(client, team)
    fid = str(_fid(team))
    missing = _call(
        client,
        writer,
        "request_approval",
        project_id=fid,
        action="deploy",
        reason="Ship it",
        idempotency_key="approve-01",
    )
    assert "release_number" in _error_text(missing)
    asked = _ok(
        _call(
            client,
            writer,
            "request_approval",
            project_id=fid,
            action="release",
            reason="All checks pass.",
            idempotency_key="approve-02",
        )
    )
    assert asked["status"] == "pending"
    resp = _decide(client, team, asked["request_id"])
    assert resp.status_code == 200
    assert resp.get_json()["request"]["result"] == {"approved": True}
    db_session.expire_all()
    assert db_session.query(FactoryRelease).filter_by(factory_id=_fid(team)).count() == 0
    assert db_session.query(FactoryDeployment).count() == 0


def test_access_is_checked_on_every_call(app, client, team):
    _build(app, client, team)
    writer = _writer(client, team)
    fid = str(_fid(team))
    asked = _ok(
        _call(
            client,
            writer,
            "request_approval",
            project_id=fid,
            action="release",
            reason="x",
            idempotency_key="access-01",
        )
    )
    # Someone else's request id learns nothing.
    other, _ = _token(client, team, actor=team.owner, scope="write")
    assert "not found" in _error_text(
        _call(client, other, "get_request", request_id=asked["request_id"])
    )
    # A person who becomes a viewer keeps reading but can no longer ask for changes.
    resp = client.patch(
        f"/api/workspaces/{team.ws.id}/members/{team.editor.user.id}",
        json={"role": "viewer"},
        headers=team.owner.headers,
    )
    assert resp.status_code == 200, resp.get_json()
    refused = _call(client, writer, "run_check", project_id=fid, idempotency_key="access-02")
    assert "not change it" in _error_text(refused)
    assert _ok(_call(client, writer, "list_projects"))["projects"]


def test_odd_arguments_are_refused_cleanly(app, client, team):
    _build(app, client, team)
    writer = _writer(client, team)
    fid = str(_fid(team))
    bad = (
        ("apply_patch_to_attempt", {"project_id": fid, "files": {"a.txt": 17}}),
        ("request_approval", {"project_id": fid, "action": "release", "reason": "\ud800"}),
    )
    for tool, args in bad:
        resp = _rpc(
            client,
            writer,
            "tools/call",
            {"name": tool, "arguments": {**args, "idempotency_key": "odd-args-1"}},
        )
        assert resp.status_code == 200 and resp.get_json()["error"]["code"] == -32602, tool
    for path in (".", "./"):
        answer = _call(
            client,
            writer,
            "apply_patch_to_attempt",
            project_id=fid,
            files={path: "x"},
            idempotency_key="odd-args-2",
        )
        assert "safe relative path" in _error_text(answer)


def test_failed_checks_an_ai_tool_asked_for_only_report(app, client, team):
    from tests.test_factory_ci import FailingSmoke
    from ymer.models import FactoryChange

    _build(app, client, team)
    changes = db_session.query(FactoryChange).filter_by(factory_id=_fid(team)).count()
    app.extensions["ymer_factory_sandbox"] = FailingSmoke()
    writer = _writer(client, team)
    _ok(_call(client, writer, "run_check", project_id=str(_fid(team)), idempotency_key="check-f1"))
    assert work_once(app) is True
    db_session.expire_all()
    ci = db_session.query(FactoryCiRun).filter_by(factory_id=_fid(team), number=2).one()
    assert ci.status == "failed"
    # No fix task, no automatic rebuild: a person decides.
    assert db_session.query(FactoryChange).filter_by(factory_id=_fid(team)).count() == changes
    assert work_once(app) is False


def test_a_task_update_is_refused_when_its_target_is_gone(app, client, team):
    from ymer.models import DatabaseProperty

    _build(app, client, team)
    writer = _writer(client, team)
    task = _tasks(team)[0]
    asked = _ok(
        _call(
            client,
            writer,
            "propose_task_update",
            project_id=str(_fid(team)),
            task_id=task["row_id"],
            detail="New words",
            idempotency_key="gone-0001",
        )
    )
    project = db_session.get(FactoryProject, _fid(team))
    prop = (
        db_session.query(DatabaseProperty)
        .filter_by(database_id=project.tasks_page_id, name="Detail")
        .one()
    )
    db_session.delete(prop)
    db_session.commit()
    resp = _decide(client, team, asked["request_id"])
    assert resp.status_code == 409 and "Detail" in resp.get_json()["message"]
    assert db_session.get(McpRequest, uuid.UUID(asked["request_id"])).status == "pending"


def test_task_requests_follow_the_tasks_database_permissions(app, client, team):
    from ymer.models import PagePermission, Role

    _build(app, client, team)
    writer = _writer(client, team)
    task = _tasks(team)[0]
    asked = _ok(
        _call(
            client,
            writer,
            "propose_task_update",
            project_id=str(_fid(team)),
            task_id=task["row_id"],
            status="Done",
            idempotency_key="perm-0001",
        )
    )
    project = db_session.get(FactoryProject, _fid(team))
    # A nearer grant makes the editor a viewer of the Tasks database only.
    db_session.add(
        PagePermission(page_id=project.tasks_page_id, user_id=team.editor.user.id, role=Role.VIEWER)
    )
    db_session.commit()
    assert _decide(client, team, asked["request_id"]).status_code == 403
    assert _decide(client, team, asked["request_id"], decision="reject").status_code == 200
