# ruff: noqa: F811  (the team fixture is imported from test_factory)
"""Parallel builds (roadmap YM-07): frozen task plans, isolated task attempts, merging
their changes, and the scheduler that builds independent tasks side by side."""

import threading
import time
import uuid

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError, IntegrityError

from tests.test_factory import team  # noqa: F401 (fixture)
from tests.test_factory_build import _events, _planned
from ymer.db import db_session
from ymer.factory import build as build_mod
from ymer.factory.agent import AgentTurn, ToolCall
from ymer.factory.build import _props, read_tasks
from ymer.factory.merge import diff, merge, tree_digest
from ymer.factory.plan import PlanError, freeze, load, validate
from ymer.factory.runner import work_once
from ymer.models import (
    DatabaseRow,
    FactoryFile,
    FactoryPlan,
    FactoryPlanEdge,
    FactoryRun,
    FactoryTaskAttempt,
)

# --- the plan --------------------------------------------------------------------------


def _t(title, *needs, status="To do"):
    return {"title": title, "status": status, "depends_on": list(needs)}


def test_a_plan_resolves_dependencies_and_levels():
    dag = validate([_t("Setup"), _t("A", "setup"), _t("B", "Setup"), _t("C", "A", "B")])
    assert dag.needs == {1: [0], 2: [0], 3: [1, 2]}
    assert dag.levels() == [0, 1, 1, 2]
    assert dag.descendants(0) == [1, 2, 3] and dag.descendants(1) == [3]


@pytest.mark.parametrize(
    ("tasks", "words"),
    [
        ([_t("A", "Nope")], "no task has that name"),
        ([_t("A"), _t("A"), _t("B", "A")], "2 tasks have that name"),
        ([_t("A", "A")], "depends on itself"),
        ([_t("A", "C"), _t("B", "A"), _t("C", "B")], "in a circle: “A” → “C” → “B” → “A”"),
    ],
)
def test_a_plan_with_a_missing_dependency_or_a_cycle_is_refused(tasks, words):
    with pytest.raises(PlanError, match=words):
        validate(tasks)


@pytest.mark.db
def test_a_frozen_plan_is_versioned_and_cannot_change(app, client, team):
    planned = _planned(client, team)
    factory_id = uuid.UUID(team.factory["id"])
    with app.app_context():
        tasks = read_tasks(db_session, uuid.UUID(planned["tasks"]["id"]))
        first = freeze(db_session, factory_id, tasks)
        assert freeze(db_session, factory_id, tasks).id == first.id  # same plan, same version
        tasks[-1] = {**tasks[-1], "detail": "changed"}
        second = freeze(db_session, factory_id, tasks)
        assert (first.version, second.version) == (1, 2) and first.digest != second.digest
        dag = load(db_session, second.id)
        assert [t["title"] for t in dag.tasks] == [t["title"] for t in tasks]
        assert dag.tasks[-1]["detail"] == "changed"
        db_session.commit()

        # The database refuses to change a frozen plan.
        with pytest.raises(DBAPIError, match="frozen"), db_session.begin_nested():
            db_session.execute(
                text("UPDATE factory_plan_tasks SET title = 'x' WHERE plan_id = :p"),
                {"p": first.id},
            )
        # An edge cannot point at a task of another plan.
        with pytest.raises(IntegrityError), db_session.begin_nested():
            db_session.add(FactoryPlanEdge(plan_id=first.id, task_key=1, needs_key=999))
            db_session.flush()
        db_session.remove()


def _set_depends(app, planned, title, value):
    with app.app_context():
        page = uuid.UUID(planned["tasks"]["id"])
        prop = _props(db_session, page)["Depends on"]
        task = next(t for t in read_tasks(db_session, page) if t["title"] == title)
        row = db_session.get(DatabaseRow, uuid.UUID(task["row_id"]))
        row.values = {**row.values, str(prop.id): value}
        db_session.commit()
        db_session.remove()


@pytest.mark.db
def test_a_build_with_a_cycle_is_refused_when_queued(app, client, team):
    planned = _planned(client, team)
    with app.app_context():
        titles = [t["title"] for t in read_tasks(db_session, uuid.UUID(planned["tasks"]["id"]))]
        db_session.remove()
    _set_depends(app, planned, titles[0], titles[-1])  # the skeleton needs the last task
    resp = client.post(f"{team.url}/runs", headers=team.editor.headers)
    assert resp.status_code == 409 and "in a circle" in resp.get_json()["message"]
    _set_depends(app, planned, titles[0], "No such task")
    resp = client.post(f"{team.url}/runs", headers=team.editor.headers)
    assert resp.status_code == 409 and "no task has that name" in resp.get_json()["message"]


# --- merging ---------------------------------------------------------------------------


def test_edits_to_different_parts_of_a_file_merge():
    base = {"a.py": "one\ntwo\nthree\nfour\nfive\n", "b.py": "b\n"}
    ours = {**base, "a.py": "ONE\ntwo\nthree\nfour\nfive\n", "c.py": "c\n"}
    theirs = {**base, "a.py": "one\ntwo\nthree\nfour\nFIVE\n", "d.py": "d\n"}
    result = merge(base, ours, diff(base, theirs))
    assert result.clean and result.combined
    assert result.files["a.py"] == "ONE\ntwo\nthree\nfour\nFIVE\n"
    assert set(result.files) == {"a.py", "b.py", "c.py", "d.py"}
    assert set(result.changed) == {"a.py", "d.py"}


def test_overlapping_edits_and_delete_against_change_conflict():
    base = {"a.py": "x = 1\n", "b.py": "b\n"}
    ours = {"a.py": "x = 2\n", "b.py": "B\n"}
    theirs = {"a.py": "x = 3\n"}  # and b.py deleted
    result = merge(base, ours, diff(base, theirs))
    assert result.conflicts == ["a.py", "b.py"] and not result.clean
    assert result.files == ours  # nothing of the attempt was taken


def test_an_attempt_on_unchanged_files_is_taken_as_is():
    base = {"a.py": "1\n"}
    theirs = {"a.py": "2\n", "new.py": "n\n"}
    result = merge(base, dict(base), diff(base, theirs))
    assert result.clean and not result.combined and result.files == theirs
    assert tree_digest(result.files) == tree_digest(dict(theirs))


# --- the scheduler ---------------------------------------------------------------------


class Agent:
    """Writes the given files, runs the tests and finishes (or reports it is blocked)."""

    def __init__(self, files, *, blocked=False, before=None):
        writes = [
            ToolCall(f"w{i}", "write_file", {"path": p, "content": c})
            for i, (p, c) in enumerate(files.items())
        ]
        end = {"outcome": "blocked" if blocked else "done", "summary": "ok"}
        self.turns = [writes, [ToolCall("t", "run_tests", {})], [ToolCall("f", "finish_task", end)]]
        self.before = before

    def step(self):
        if self.before is not None:
            before, self.before = self.before, None
            before()
        return AgentTurn("", self.turns.pop(0), "tool_use", 10)

    def add_results(self, results):
        errors = [r.content for r in results if r.is_error or "failed" in r.content.lower()]
        assert not errors, errors

    def nudge(self, text):
        pass


def _titles(app, planned):
    with app.app_context():
        tasks = read_tasks(db_session, uuid.UUID(planned["tasks"]["id"]))
        db_session.remove()
    return tasks


def _module(name):
    return {f"src/app/{name}.py": "X = 1\n", f"tests/test_{name}.py": "def test_x():\n    pass\n"}


ROUTES = "".join(f"line_{i} = {i}\n" for i in range(20))


def _skeleton():
    return {
        "pyproject.toml": "[project]\nname = 'x'\n",
        "src/app/__init__.py": "",
        "src/app/routes.py": ROUTES,
        "tests/test_cli.py": "def test_cli():\n    pass\n",
    }


@pytest.mark.db
def test_independent_tasks_build_at_the_same_time(app, client, team, monkeypatch):
    planned = _planned(client, team)
    tasks = _titles(app, planned)
    setup = tasks[0]["title"]
    middle = [t for t in tasks[1:] if t["depends_on"] == [setup]]
    assert len(middle) >= 2, "the demo plan fans out after the skeleton"
    app.extensions["ymer_settings"].factory_parallel_tasks = 2
    # Two tasks must be inside their conversations at once to get past this.
    together = threading.Barrier(2, timeout=10)
    active, most, entered = [0], [0], []
    lock = threading.Lock()

    def enter():
        with lock:
            active[0] += 1
            most[0] = max(most[0], active[0])
            meet = entered.append(1) or len(entered) <= 2
        if meet:
            together.wait()  # the first two meet here, or time out (BrokenBarrierError)
        time.sleep(0.05)
        with lock:
            active[0] -= 1

    def start(chat, *, script, **kwargs):
        title = script["task"]["title"]
        if title == setup:
            return Agent(_skeleton())
        return Agent(_module(f"t{script['task']['key']}"), before=enter)

    monkeypatch.setattr(build_mod, "start_session", start)
    run = client.post(f"{team.url}/runs", headers=team.editor.headers).get_json()["run"]
    work_once(app)
    data = _events(client, team, run["id"])
    assert data["run"]["status"] == "passed", data["run"]["error"]
    assert most[0] == 2  # never more than the run's limit, and really side by side
    # A task waits for what it needs: the last task starts after its needs are Done.
    events = data["events"]
    last = tasks[-1]
    started = next(e["seq"] for e in events if e["kind"] == "task" and e["title"] == last["title"])
    for need in last["depends_on"]:
        assert next(e["seq"] for e in events if e["title"] == f"Done: {need}") < started
    with app.app_context():
        attempts = db_session.scalars(select(FactoryTaskAttempt)).all()
        assert {a.status for a in attempts} == {"merged"} and len(attempts) == len(tasks)
        files = {f.path for f in db_session.scalars(select(FactoryFile))}
        assert {p for t in middle for p in _module(f"t{tasks.index(t)}")} <= files
        run_row = db_session.get(FactoryRun, uuid.UUID(run["id"]))
        assert run_row.plan_id and db_session.get(FactoryPlan, run_row.plan_id).version == 1
        db_session.remove()


def _clashing(app, client, team, monkeypatch, retries):
    planned = _planned(client, team)
    tasks = _titles(app, planned)
    setup = tasks[0]["title"]
    middle = [t["title"] for t in tasks[1:] if t["depends_on"] == [setup]][:2]
    settings = app.extensions["ymer_settings"]
    settings.factory_parallel_tasks, settings.factory_merge_retries = 2, retries
    together = threading.Barrier(2, timeout=10)

    def start(chat, *, script, first, **kwargs):
        title = script["task"]["title"]
        if title == setup:
            return Agent(_skeleton())
        if title in middle:
            # Both rewrite the same line of routes.py.
            routes = ROUTES.replace("line_5 = 5", f"line_5 = {title!r}")
            retry = "earlier try" in first
            return Agent(
                {"src/app/routes.py": routes},
                before=None if retry else (lambda: together.wait()),
            )
        return Agent(_module(f"t{script['task']['key']}"))

    monkeypatch.setattr(build_mod, "start_session", start)
    run = client.post(f"{team.url}/runs", headers=team.editor.headers).get_json()["run"]
    work_once(app)
    return _events(client, team, run["id"]), middle


@pytest.mark.db
def test_a_clashing_task_starts_again_on_the_newer_files(app, client, team, monkeypatch):
    data, middle = _clashing(app, client, team, monkeypatch, retries=1)
    assert data["run"]["status"] == "passed", data["run"]["error"]
    assert any(e["kind"] == "conflict" for e in data["events"])
    with app.app_context():
        statuses = sorted(a.status for a in db_session.scalars(select(FactoryTaskAttempt)))
        assert statuses.count("retried") == 1
        retried = db_session.scalars(
            select(FactoryTaskAttempt).where(FactoryTaskAttempt.status == "retried")
        ).one()
        assert retried.conflicts == ["src/app/routes.py"]
        db_session.remove()


@pytest.mark.db
def test_a_clash_that_remains_stops_for_a_person(app, client, team, monkeypatch):
    data, middle = _clashing(app, client, team, monkeypatch, retries=0)
    assert data["run"]["status"] == "failed"
    assert "A person needs to resolve it" in data["run"]["error"]
    with app.app_context():
        conflict = db_session.scalars(
            select(FactoryTaskAttempt).where(FactoryTaskAttempt.status == "conflict")
        ).one()
        assert conflict.patch and conflict.conflicts == ["src/app/routes.py"]
        # Only one of the two reached the app's files.
        factory_id = uuid.UUID(team.factory["id"])
        routes = db_session.get(FactoryFile, (factory_id, "src/app/routes.py")).content
        assert sum(title in routes for title in middle) == 1
        db_session.remove()


@pytest.mark.db
def test_a_blocked_task_stops_only_what_needs_it(app, client, team, monkeypatch):
    planned = _planned(client, team)
    tasks = _titles(app, planned)
    setup = tasks[0]["title"]
    middle = [t["title"] for t in tasks[1:] if t["depends_on"] == [setup]]
    stuck = next(t for t in tasks if t["title"] in middle and t["title"] in tasks[-1]["depends_on"])
    app.extensions["ymer_settings"].factory_parallel_tasks = 3

    def start(chat, *, script, **kwargs):
        title = script["task"]["title"]
        if title == setup:
            return Agent(_skeleton())
        return Agent(_module(f"t{script['task']['key']}"), blocked=title == stuck["title"])

    monkeypatch.setattr(build_mod, "start_session", start)
    run = client.post(f"{team.url}/runs", headers=team.editor.headers).get_json()["run"]
    work_once(app)
    data = _events(client, team, run["id"])
    assert data["run"]["status"] == "failed"
    assert f"Stopped at “{stuck['title']}”" in data["run"]["error"]
    assert "were not started" in data["run"]["error"]
    # Every other middle task was still built.
    assert data["run"]["tasks_done"] == 1 + len(middle) - 1
    started = {e["title"] for e in data["events"] if e["kind"] == "task"}
    assert tasks[-1]["title"] not in started
    # The plan view says what is blocked, and what waits on it and why.
    view = {t["title"]: t for t in data["plan"]["tasks"]}
    assert data["plan"]["version"] == 1
    assert view[setup]["status"] == "done" and view[setup]["level"] == 0
    assert view[stuck["title"]]["status"] == "blocked" and view[stuck["title"]]["level"] == 1
    last = view[tasks[-1]["title"]]
    assert last["status"] == "waiting" and stuck["title"] in last["reason"]
    assert last["level"] == 2
    after = _titles(app, planned)
    assert {t["title"]: t["status"] for t in after}[stuck["title"]] == "To do"
    assert {t["status"] for t in after if t["title"] in middle and t is not stuck} >= {"Done"}


@pytest.mark.db
def test_a_busy_workspace_builds_one_task_at_a_time(app, client, team, monkeypatch):
    planned = _planned(client, team)
    tasks = _titles(app, planned)
    setup = tasks[0]["title"]
    settings = app.extensions["ymer_settings"]
    settings.factory_parallel_tasks, settings.factory_workspace_parallel_tasks = 3, 1
    active, most = [0], [0]
    lock = threading.Lock()

    def enter():
        with lock:
            active[0] += 1
            most[0] = max(most[0], active[0])
        time.sleep(0.05)
        with lock:
            active[0] -= 1

    def start(chat, *, script, **kwargs):
        if script["task"]["title"] == setup:
            return Agent(_skeleton())
        return Agent(_module(f"t{script['task']['key']}"), before=enter)

    monkeypatch.setattr(build_mod, "start_session", start)
    run = client.post(f"{team.url}/runs", headers=team.editor.headers).get_json()["run"]
    work_once(app)
    assert _events(client, team, run["id"])["run"]["status"] == "passed"
    assert most[0] == 1
