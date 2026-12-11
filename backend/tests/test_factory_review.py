# ruff: noqa: F811  (the team fixture is imported from test_factory)
"""Review roles (roadmap YM-07-05): the builder, the test evaluator and the independent
reviewer, their tools, and the release gate that needs both judges' approval."""

import uuid

import pytest

from tests.test_factory import team  # noqa: F401 (fixture)
from tests.test_factory_ci import _build
from ymer.db import db_session
from ymer.factory import ci as ci_mod
from ymer.factory.budget import used_this_month
from ymer.factory.build import read_tasks
from ymer.factory.fake_agent import REJECT_MARKER
from ymer.factory.packs import pack_for
from ymer.factory.review import (
    ROLE_TOOLS,
    Role,
    RoleBench,
    allowed,
    changed_tests,
    clean_verdict,
    is_test_path,
    toolbox_for,
    unified_diff,
)
from ymer.factory.runner import work_once
from ymer.factory.runtime.protocol import ToolCall
from ymer.factory.runtime.run_tools import RunTools
from ymer.factory.sandbox.fake import FakeSandbox
from ymer.models import FactoryCiRun, FactoryFile, FactoryRun

# --- roles and their tools ------------------------------------------------------------


def test_each_role_has_its_own_tools():
    assert allowed(Role.BUILDER, "write_file") and allowed(Role.BUILDER, "mcp_docs__search")
    assert not allowed(Role.BUILDER, "submit_review")  # no self-approval
    for role in (Role.EVALUATOR, Role.REVIEWER):
        assert allowed(role, "submit_review") and allowed(role, "read_file")
        for tool in ("write_file", "delete_file", "finish_task", "propose_document", "use_skill"):
            assert not allowed(role, tool)
        assert not allowed(role, "mcp_docs__search")  # connectors are the builder's
    assert allowed(Role.EVALUATOR, "run_tests") and allowed(Role.EVALUATOR, "run_command")
    assert not allowed(Role.REVIEWER, "run_command") and not allowed(Role.REVIEWER, "run_tests")


def _bench(role):
    pack = pack_for(None, "python-cli")
    files = {"src/app/cli.py": "print('hi')\n", "tests/test_cli.py": "def test_x():\n    pass\n"}
    return RoleBench(role, files, FakeSandbox(), pack, 30), files


def test_a_judge_cannot_change_a_file_even_when_it_calls_the_tool():
    bench, files = _bench(Role.REVIEWER)
    box = toolbox_for(Role.REVIEWER, bench)
    assert {d["name"] for d in box.definitions()} == ROLE_TOOLS[Role.REVIEWER]
    # Not offered, and refused by the toolbox and by the bench itself.
    call = ToolCall("1", "write_file", {"path": "src/app/cli.py", "content": "x"})
    assert box.call(call).is_error
    refused = bench.call(call)
    assert refused.is_error and "cannot use write_file" in refused.content
    assert bench.call(ToolCall("2", "run_command", {"command": "ls"})).is_error
    assert bench.files == files
    assert (
        "print('hi')" in bench.call(ToolCall("3", "read_file", {"path": "src/app/cli.py"})).content
    )


def test_the_evaluator_runs_tests_in_a_throwaway_sandbox():
    bench, files = _bench(Role.EVALUATOR)
    result = bench.call(ToolCall("1", "run_tests", {}))
    assert result.content.startswith("Tests passed")
    bench.call(ToolCall("2", "run_command", {"command": "rm -rf src"}))
    assert bench.files == files  # whatever a command does stays in its sandbox


@pytest.mark.db
def test_the_builder_cannot_call_submit_review(app, client, team):
    """Even if a builder's tool list somehow offered it, the build's toolbox refuses it."""
    from tests.test_factory_build import _planned

    _planned(client, team)
    client.post(f"{team.url}/runs", headers=team.editor.headers)
    with app.app_context():
        run = db_session.query(FactoryRun).one()
        tools = RunTools(db_session, run, lambda c: None, app.extensions["ymer_settings"], print)
        assert "submit_review" not in tools.toolbox.tools
        assert "builder cannot review" in (
            tools._gate(type("T", (), {"name": "submit_review", "connector": None})()) or ""
        )


def test_a_verdict_is_made_consistent():
    v = clean_verdict(
        {
            "verdict": "approve",
            "summary": "Fine",
            "findings": [{"severity": "blocker", "path": "a.py", "line": 3, "message": "x"}],
        }
    )
    assert v.verdict == "reject" and v.findings[0]["line"] == 3
    bare = clean_verdict({"verdict": "reject", "summary": "Not ready.", "findings": []})
    assert bare.findings == [{"severity": "major", "path": "", "message": "Not ready."}]
    ok = clean_verdict(
        {"verdict": "approve", "summary": "", "findings": [{"severity": "note", "message": "y"}]}
    )
    assert ok.approved


def test_the_evaluator_is_told_which_tests_changed():
    before = {"tests/test_a.py": "1", "tests/test_b.py": "1", "src/a.py": "1"}
    after = {"tests/test_a.py": "2", "web/x.test.mjs": "1", "src/a.py": "2"}
    assert changed_tests(before, after) == [
        "changed: tests/test_a.py",
        "deleted: tests/test_b.py",
        "added: web/x.test.mjs",
    ]
    assert is_test_path("pkg/foo_test.go") and not is_test_path("src/testing_utils.py")
    diff = unified_diff({"a.py": "x\n"}, {"a.py": "y\n", "b.py": "z\n"})
    assert "-x" in diff and "+y" in diff and "b/b.py" in diff


# --- as checks, gating the release -------------------------------------------------------


def _latest(client, team):
    return client.get(f"{team.url}/checks", headers=team.editor.headers).get_json()["checks"]


def _plant_marker(app, team):
    with app.app_context():
        row = (
            db_session.query(FactoryFile)
            .filter(FactoryFile.factory_id == uuid.UUID(team.factory["id"]))
            .filter(FactoryFile.path.like("src/%"))
            .order_by(FactoryFile.path)
            .first()
        )
        row.content += f"\n# {REJECT_MARKER}\n"
        db_session.commit()
        return row.path


@pytest.mark.db
def test_both_roles_approve_a_good_build_and_record_who_judged(app, client, team):
    data = _build(app, client, team)
    latest = data["checks"]["latest"]
    evaluation, review = latest["steps"][-2:]
    assert (evaluation["key"], review["key"]) == ("evaluation", "review")
    with app.app_context():
        run = db_session.query(FactoryRun).one()
    for step, role in ((evaluation, "evaluator"), (review, "reviewer")):
        assert step["status"] == "passed" and step["verdict"] == "approve"
        who = step["role"]
        assert who["role"] == role and who["model"] and who["builder_runs"] == [str(run.id)]
        assert "write_file" not in who["tools"] and "submit_review" in who["tools"]
    assert evaluation["role"]["session"] != review["role"]["session"]
    assert latest["tokens"] > 0
    assert (
        client.post(f"{team.url}/releases", json={}, headers=team.editor.headers).status_code == 201
    )


@pytest.mark.db
def test_a_rejection_blocks_the_release_records_evidence_and_opens_a_repair_task(app, client, team):
    h = team.editor.headers
    _build(app, client, team)
    path = _plant_marker(app, team)
    assert client.post(f"{team.url}/checks", headers=h).status_code == 202
    work_once(app)

    checks = _latest(client, team)
    latest = checks["latest"]
    assert latest["status"] == "failed" and "Review" in latest["summary"]
    review = next(s for s in latest["steps"] if s["key"] == "review")
    assert review["verdict"] == "reject"
    assert review["findings"][0]["path"] == path and review["findings"][0]["severity"] == "major"
    assert path in review["output"]
    # The evaluator still approved (the tests pass): both verdicts are on record.
    assert next(s for s in latest["steps"] if s["key"] == "evaluation")["verdict"] == "approve"

    resp = client.post(f"{team.url}/releases", json={}, headers=h)
    assert resp.status_code == 409 and "Review" in resp.get_json()["message"]

    # The rejection is a repair task for the builder, carrying the findings.
    data = client.get(team.url, headers=h).get_json()["factory"]
    change = next(c for c in data["changes"] if c["origin"] == "ci")
    assert change["title"] == "Fix failing checks: Review" and change["status"] == "planned"
    with app.app_context():
        tasks = read_tasks(db_session, uuid.UUID(data["tasks"]["id"]))
    fix = next(t for t in tasks if t["title"] == change["tasks"][0])
    assert "independent reviewer rejected" in fix["detail"] and path in fix["detail"]

    # Once the problem is gone, the roles approve and the release goes through.
    with app.app_context():
        row = db_session.get(FactoryFile, (uuid.UUID(team.factory["id"]), path))
        row.content = row.content.replace(REJECT_MARKER, "ready")
        db_session.commit()
    client.post(f"{team.url}/checks", headers=h)
    work_once(app)
    assert _latest(client, team)["latest"]["status"] == "passed"
    assert client.post(f"{team.url}/releases", json={}, headers=h).status_code == 201


@pytest.mark.db
def test_checks_without_the_review_do_not_open_the_gate(app, client, team):
    settings = app.extensions["ymer_settings"]
    settings.factory_review = False  # checks made before the roles, or with them off
    _build(app, client, team)
    settings.factory_review = True
    checks = _latest(client, team)
    assert checks["latest"]["status"] == "passed"
    assert "no independent" in checks["release_blocker"]
    resp = client.post(f"{team.url}/releases", json={}, headers=team.editor.headers)
    assert resp.status_code == 409 and "Run the checks again" in resp.get_json()["message"]
    # Off is the rollback switch: the gate is the plain checks again.
    settings.factory_review = False
    assert (
        client.post(f"{team.url}/releases", json={}, headers=team.editor.headers).status_code == 201
    )


@pytest.mark.db
def test_without_a_model_there_is_no_verdict_and_no_release(app, client, team, monkeypatch):
    monkeypatch.setattr(ci_mod, "_server_chat", lambda: None)
    _build(app, client, team)
    latest = _latest(client, team)["latest"]
    assert latest["status"] == "error"
    assert [s["status"] for s in latest["steps"][-2:]] == ["error", "error"]
    assert "AI features are turned off" in latest["summary"]
    assert (
        client.post(f"{team.url}/releases", json={}, headers=team.editor.headers).status_code == 409
    )


@pytest.mark.db
def test_review_tokens_count_against_the_monthly_budget(app, client, team):
    _build(app, client, team)
    with app.app_context():
        ci = db_session.query(FactoryCiRun).one()
        run = db_session.query(FactoryRun).one()
        assert ci.tokens > 0
        assert used_this_month(db_session, team.ws.id) == run.tokens + ci.tokens


@pytest.mark.db
def test_four_eyes_releases_need_another_editor(app, client, team):
    app.extensions["ymer_settings"].factory_release_separate_approver = True
    _build(app, client, team)  # started by the editor
    resp = client.post(f"{team.url}/releases", json={}, headers=team.editor.headers)
    assert resp.status_code == 409 and "another editor" in resp.get_json()["message"]
    assert (
        client.post(f"{team.url}/releases", json={}, headers=team.owner.headers).status_code == 201
    )
