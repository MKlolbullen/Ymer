# ruff: noqa: F811  (the team fixture is imported from test_factory)
"""Durable builds (roadmap YM-02-01, 03, 04, 05, 06): the run state contract, retries
with backoff and checkpoints, the side-effect ledger, cancellation and time limits, the
sandbox boundary, and the append-only, redacted, replayable log."""

import io
import tarfile
import threading
import time
import uuid
from datetime import timedelta

import pytest
from sqlalchemy import func, select, text, update
from sqlalchemy.exc import DBAPIError

from tests.test_factory import _approved_brief, team  # noqa: F401 (fixture)
from tests.test_factory_scaling import live, owner  # noqa: F401 (fixtures)
from ymer.ai.providers import AiError, AiTransient
from ymer.config import Settings
from ymer.db import SessionLocal, db_session
from ymer.factory import build as build_mod
from ymer.factory import side_effects
from ymer.factory.agent import AgentTurn, ToolCall
from ymer.factory.build import claim_next_run
from ymer.factory.events import add_event, prune
from ymer.factory.recovery import release_due_retries
from ymer.factory.redact import MASK, redact
from ymer.factory.runner import run_now, work_once
from ymer.factory.sandbox import CANCELLED, ExecResult, run_in
from ymer.factory.sandbox.docker import DockerSandbox, tar_bytes
from ymer.factory.sandbox.fake import FakeSandbox
from ymer.factory.sandbox.probe import PROBE_FILE, inside_checks, preview_check
from ymer.factory.states import InvalidTransition, backoff, can_move, move
from ymer.models import (
    FactoryRun,
    FactoryRunEvent,
    FactorySideEffect,
    FactoryTaskAttempt,
    RunStatus,
)

pytestmark = pytest.mark.db


def _planned(client, team):
    h = team.editor.headers
    _approved_brief(client, team)
    client.post(f"{team.url}/architecture", json={"stack": "python-cli"}, headers=h)
    return client.post(f"{team.url}/approve-plan", headers=h).get_json()["factory"]


def _start(client, team) -> uuid.UUID:
    resp = client.post(f"{team.url}/runs", headers=team.editor.headers)
    assert resp.status_code == 202, resp.get_json()
    return uuid.UUID(resp.get_json()["run"]["id"])


def _get(client, team, run_id, after=0):
    return client.get(f"{team.url}/runs/{run_id}?after={after}", headers=team.viewer.headers)


def _run(app, run_id) -> FactoryRun:
    with app.app_context():
        run = db_session.get(FactoryRun, run_id)
        db_session.expunge(run)
        db_session.remove()
        return run


def _settings(app):
    return app.extensions["ymer_settings"]


class FailingAgent:
    """Fails at its first step the way ``error`` says."""

    def __init__(self, error: Exception):
        self.error = error

    def step(self):
        raise self.error

    def add_results(self, results):
        pass

    def nudge(self, text):
        pass


class SandboxAgent:
    """Runs one long command, then finishes (if it is still allowed to)."""

    def __init__(self):
        self.turns = [
            [ToolCall("1", "run_command", {"command": "sleep 60"})],
            [ToolCall("2", "run_tests", {})],
            [ToolCall("3", "finish_task", {"outcome": "done", "summary": "ok"})],
        ]

    def step(self):
        return AgentTurn("", self.turns.pop(0), "tool_use", 10)

    def add_results(self, results):
        pass

    def nudge(self, text):
        pass


class WaitingSandbox(FakeSandbox):
    """Blocks a command until the run is cancelled (or 30 seconds pass)."""

    name = "waiting"

    def __init__(self):
        self.started = threading.Event()
        self.cancelled = threading.Event()

    def run(self, files, command, *, image, timeout, cancel=None):
        if command.startswith("sleep"):
            self.started.set()
            if cancel is not None and cancel.wait(30):
                self.cancelled.set()
                return CANCELLED
            return ExecResult(0, "slept")
        return super().run(files, command, image=image, timeout=timeout, cancel=cancel)


# --- YM-02-01: the state contract ----------------------------------------------------


def test_the_contract_allows_only_its_edges():
    assert can_move("queued", "running") and can_move("retry_wait", "queued")
    assert can_move("running", "stopping") and can_move("stopping", "passed")
    for old, new in [
        ("queued", "passed"),
        ("queued", "stopping"),
        ("retry_wait", "running"),
        ("passed", "failed"),
        ("failed", "queued"),
        ("stopped", "running"),
    ]:
        assert not can_move(old, new), (old, new)

    class Row:
        status = "passed"

    with pytest.raises(InvalidTransition):
        move(Row(), RunStatus.RUNNING)


def test_the_database_refuses_bad_transitions_and_frozen_results(app, client, team):
    _planned(client, team)
    run_id = _start(client, team)
    with SessionLocal() as s:
        with pytest.raises(DBAPIError, match="cannot go from queued to passed"):
            s.execute(update(FactoryRun).where(FactoryRun.id == run_id).values(status="passed"))
        s.rollback()
    work_once(app)
    assert _run(app, run_id).status == "passed"
    with SessionLocal() as s:
        for values in ({"status": "failed"}, {"summary": "rewritten"}, {"tokens": 1}):
            with pytest.raises(DBAPIError, match="cannot change"):
                s.execute(update(FactoryRun).where(FactoryRun.id == run_id).values(**values))
            s.rollback()
        # What is not part of the result may still change (the log counter, a lease).
        s.execute(update(FactoryRun).where(FactoryRun.id == run_id).values(lease_owner=None))
        s.commit()
    run = _run(app, run_id)
    assert run.end_reason == "passed" and run.input_digest and len(run.input_digest) == 64


def test_backoff_doubles_up_to_the_cap():
    assert backoff(2, 30, 900) == timedelta(seconds=30)
    assert backoff(3, 30, 900) == timedelta(seconds=60)
    assert backoff(4, 30, 900) == timedelta(seconds=120)
    assert backoff(10, 30, 900) == timedelta(seconds=900)
    assert backoff(5, 0, 900) == timedelta(0)


# --- YM-02-03: retries, backoff, checkpoints ------------------------------------------


def test_a_provider_outage_is_retried_after_its_backoff(app, client, team, monkeypatch):
    _planned(client, team)
    calls = {"n": 0}
    real = build_mod.start_session

    def start(chat, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            return FailingAgent(AiTransient("The AI provider is rate limiting requests."))
        return real(chat, **kwargs)

    monkeypatch.setattr(build_mod, "start_session", start)
    _settings(app).factory_retry_base_seconds = 60
    run_id = _start(client, team)
    assert work_once(app) is True
    first = _run(app, run_id)
    assert first.status == "failed" and first.end_reason == "provider"
    assert "tried again automatically" in first.error
    with app.app_context():
        retry = db_session.scalars(select(FactoryRun).where(FactoryRun.retry_of_id == run_id)).one()
        retry_id = retry.id
        assert retry.status == "retry_wait" and retry.retry_class == "provider"
        assert retry.attempt == 2 and retry.context["root_run"] == str(run_id)
        db_session.remove()
    # Not due yet: no worker claims it, and releasing leaves it waiting.
    assert release_due_retries() == []
    with app.app_context():
        assert claim_next_run(db_session) is None
        db_session.remove()
    page = _get(client, team, retry_id).get_json()
    assert page["run"]["status"] == "retry_wait" and page["run"]["retry_at"]
    assert page["run"]["retry_class"] == "provider"
    # The backoff passes (moved back here instead of waiting a minute).
    with SessionLocal() as s:
        s.execute(
            update(FactoryRun)
            .where(FactoryRun.id == retry_id)
            .values(retry_at=func.clock_timestamp() - timedelta(seconds=1))
        )
        s.commit()
    assert work_once(app) is True
    done = _run(app, retry_id)
    assert done.status == "passed", done.error
    kinds = [e["kind"] for e in _get(client, team, retry_id).get_json()["events"]]
    assert kinds[0] == "retry" and "finish" in kinds
    assert done.checkpoint and done.checkpoint["tasks"] and len(done.checkpoint["files"]) == 64


def test_a_permanent_provider_error_is_not_retried(app, client, team, monkeypatch):
    _planned(client, team)
    monkeypatch.setattr(
        build_mod, "start_session", lambda chat, **kw: FailingAgent(AiError("bad key"))
    )
    run_id = _start(client, team)
    work_once(app)
    run = _run(app, run_id)
    assert run.status == "failed" and run.end_reason == "provider"
    with app.app_context():
        assert db_session.scalar(select(func.count()).where(FactoryRun.retry_of_id == run_id)) == 0
        db_session.remove()


def test_a_waiting_retry_can_be_stopped(app, client, team, monkeypatch):
    _planned(client, team)
    monkeypatch.setattr(
        build_mod,
        "start_session",
        lambda chat, **kw: FailingAgent(AiTransient("Could not reach the AI provider.")),
    )
    _settings(app).factory_retry_base_seconds = 600
    run_id = _start(client, team)
    work_once(app)
    with app.app_context():
        retry_id = db_session.scalar(select(FactoryRun.id).where(FactoryRun.retry_of_id == run_id))
        db_session.remove()
    # A new build cannot start while a retry waits.
    assert client.post(f"{team.url}/runs", headers=team.editor.headers).status_code == 409
    resp = client.post(f"{team.url}/runs/{retry_id}/stop", headers=team.editor.headers)
    body = resp.get_json()["run"]
    assert body["status"] == "stopped" and body["end_reason"] == "stopped"
    assert "waited to be tried again" in body["summary"]
    assert client.post(f"{team.url}/runs", headers=team.editor.headers).status_code == 202


def test_a_crashed_worker_s_retry_starts_after_its_backoff(app, client, team):
    from ymer.factory.recovery import recover_stale

    _planned(client, team)
    run_id = _start(client, team)
    _settings(app).factory_retry_base_seconds = 120
    with app.app_context():
        assert claim_next_run(db_session) == run_id
        db_session.remove()
    with SessionLocal() as s:
        s.execute(
            update(FactoryRun)
            .where(FactoryRun.id == run_id)
            .values(lease_expires_at=func.clock_timestamp() - timedelta(seconds=5))
        )
        s.commit()
    found = recover_stale(_settings(app))
    assert found.builds == [run_id]
    retry = _run(app, found.build_retries[0])
    assert retry.status == "retry_wait" and retry.retry_class == "lost_worker"
    with SessionLocal() as s:
        wait = s.scalar(
            select(FactoryRun.retry_at - func.clock_timestamp()).where(FactoryRun.id == retry.id)
        )
    assert timedelta(seconds=100) < wait <= timedelta(seconds=120)
    assert _run(app, run_id).end_reason == "lost_worker"


# --- YM-02-03: outside changes are made once ------------------------------------------


def _effect_run(app, client, team) -> uuid.UUID:
    _planned(client, team)
    return _start(client, team)


def test_factory_build_lists_all_unresolved_changes_without_payloads(app, client, team):
    run_id = _effect_run(app, client, team)
    with app.app_context():
        run = db_session.get(FactoryRun, run_id)
        db_session.add_all(
            FactorySideEffect(
                factory_id=run.factory_id,
                root_run_id=run.id,
                run_id=run.id,
                key=f"test-key-{index}",
                task_key=index,
                connector="gh",
                tool="create_issue",
                input_digest="d" * 64,
                status="pending",
                result="private result",
            )
            for index in range(101)
        )
        db_session.commit()
        db_session.remove()

    factory = client.get(team.url, headers=team.viewer.headers).get_json()["factory"]
    effects = factory["build"]["unresolved_changes"]
    assert len(effects) == 101
    assert all(effect["status"] == "pending" for effect in effects)
    assert all("result" not in effect and "input_digest" not in effect for effect in effects)


def test_a_retry_never_repeats_an_outside_change(app, client, team):
    run_id = _effect_run(app, client, team)
    with app.app_context():
        run = db_session.get(FactoryRun, run_id)
        prior = side_effects.begin(
            db_session, run, task_key=0, connector="gh", tool="create_issue", arguments={"t": 1}
        )
        assert prior.replay is None and prior.effect.status == "pending"
        side_effects.finish(db_session, prior.effect, ok=True, result="issue #7 opened")
        # The retry (same chain) asks for the same change: it is answered, not sent.
        retry = FactoryRun(
            factory_id=run.factory_id,
            status="queued",
            context={**run.context, "root_run": str(run.id)},
            attempt=2,
            retry_of_id=run.id,
        )
        db_session.add(retry)
        db_session.flush()
        again = side_effects.begin(
            db_session, retry, task_key=0, connector="gh", tool="create_issue", arguments={"t": 1}
        )
        assert again.replay == "issue #7 opened"
        # Another input is another change.
        other = side_effects.begin(
            db_session, retry, task_key=0, connector="gh", tool="create_issue", arguments={"t": 2}
        )
        assert other.replay is None
        db_session.rollback()
        db_session.remove()


@pytest.mark.parametrize("legacy_failed", [False, True])
def test_an_unanswered_change_stops_the_retry_until_a_person_checks(
    app, client, team, legacy_failed
):
    run_id = _effect_run(app, client, team)
    with app.app_context():
        run = db_session.get(FactoryRun, run_id)
        prior = side_effects.begin(
            db_session, run, task_key=1, connector="gh", tool="merge_pr", arguments={"n": 3}
        )
        effect_id = prior.effect.id  # the worker died before the service answered
        if legacy_failed:
            prior.effect.status = "failed"
            prior.effect.result = "An old ambiguous error"
            db_session.commit()
        else:
            side_effects.finish(db_session, prior.effect, ok=False, result="Partial mutation")
            assert prior.effect.status == "pending" and prior.effect.result is None
        with pytest.raises(side_effects.ReconcileRequired, match="does not know"):
            side_effects.begin(
                db_session, run, task_key=1, connector="gh", tool="merge_pr", arguments={"n": 3}
            )
        db_session.rollback()
        db_session.remove()
    # The build page lists it; an editor checks the service and says what happened.
    work_once(app)  # (the build itself, which made no outside call, passes)
    page = _get(client, team, run_id).get_json()
    assert [c["id"] for c in page["unresolved_changes"]] == [str(effect_id)]
    factory = client.get(team.url, headers=team.viewer.headers).get_json()["factory"]
    unresolved = factory["build"]["unresolved_changes"]
    assert [c["id"] for c in unresolved] == [str(effect_id)]
    effect = unresolved[0]
    assert effect["status"] == "pending"
    assert effect["run_id"] == str(run_id)
    assert effect["task_key"] == 1
    assert effect["created_at"]
    assert "result" not in effect and "input_digest" not in effect
    assert client.post(f"{team.url}/runs", headers=team.editor.headers).status_code == 409
    url = f"{team.url}/side-effects/{effect_id}"
    assert client.post(url, json={"made": True}, headers=team.viewer.headers).status_code == 403
    resp = client.post(url, json={"made": True}, headers=team.editor.headers)
    assert resp.status_code == 200 and resp.get_json()["side_effect"]["status"] == "confirmed"
    assert client.post(url, json={"made": False}, headers=team.editor.headers).status_code == 409
    with app.app_context():
        run = db_session.get(FactoryRun, run_id)
        replay = side_effects.begin(
            db_session, run, task_key=1, connector="gh", tool="merge_pr", arguments={"n": 3}
        )
        assert replay.replay == "A person confirmed this change was made."
        db_session.rollback()
        db_session.remove()
    listed = client.get(f"{team.url}/side-effects", headers=team.viewer.headers).get_json()
    assert listed["side_effects"][0]["status"] == "confirmed"
    assert (
        client.get(team.url, headers=team.viewer.headers).get_json()["factory"]["build"][
            "unresolved_changes"
        ]
        == []
    )


@pytest.mark.parametrize("status", ["pending", "failed", "confirmed", "not_done"])
def test_retry_checks_its_chain_before_starting_agent(app, client, team, monkeypatch, status):
    _planned(client, team)
    calls = []
    real = build_mod.start_session

    def start(chat, **kwargs):
        calls.append(True)
        if len(calls) == 1:
            return FailingAgent(AiTransient("Provider unavailable"))
        return real(chat, **kwargs)

    monkeypatch.setattr(build_mod, "start_session", start)
    _settings(app).factory_retry_base_seconds = 0
    run_id = _start(client, team)
    assert work_once(app)
    with app.app_context():
        run = db_session.get(FactoryRun, run_id)
        retry = db_session.scalars(select(FactoryRun).where(FactoryRun.retry_of_id == run_id)).one()
        retry_id = retry.id
        effect = side_effects.begin(
            db_session, run, task_key=0, connector="gh", tool="write", arguments={}
        ).effect
        effect.status = status
        unrelated = FactoryRun(factory_id=run.factory_id, status="failed", context={})
        db_session.add(unrelated)
        db_session.flush()
        side_effects.begin(
            db_session, unrelated, task_key=0, connector="gh", tool="write", arguments={}
        )
        db_session.commit()
        db_session.remove()
    release_due_retries()
    assert work_once(app)
    retry = _run(app, retry_id)
    if status in ("pending", "failed"):
        assert retry.status == "failed" and retry.end_reason == "reconcile"
        assert "does not know" in retry.error
        assert len(calls) == 1
        with app.app_context():
            assert (
                db_session.scalar(
                    select(func.count())
                    .select_from(FactoryRun)
                    .where(FactoryRun.retry_of_id == retry_id)
                )
                == 0
            )
            db_session.remove()
    else:
        assert retry.status == "passed" and len(calls) > 1


# --- YM-02-04: cancellation and budgets -----------------------------------------------


# These run on the real engine (committed rows in a throwaway workspace), because the
# heartbeat that carries a stop to a running command has a connection of its own.


def _live_run(live, owner, monkeypatch, sandbox, **settings):
    """A build of a fresh factory, claimed, running a long command in another thread."""
    from tests.test_factory_scaling import _factory
    from ymer.factory.bench import _queue

    for key, value in {"factory_lease_seconds": 3, **settings}.items():
        setattr(live.extensions["ymer_settings"], key, value)
    live.extensions["ymer_factory_sandbox"] = sandbox
    monkeypatch.setattr(build_mod, "start_session", lambda chat, **kw: SandboxAgent())
    url, _fid = _factory(live, owner)
    run_id = _queue(live, url, owner.user_id)
    with live.app_context():
        assert claim_next_run(db_session, 3) == run_id
        db_session.remove()
    thread = threading.Thread(target=run_now, args=(live, run_id), daemon=True)
    thread.start()
    return run_id, thread


def test_stop_kills_the_running_sandbox_command(live, owner, monkeypatch):
    sandbox = WaitingSandbox()
    run_id, thread = _live_run(live, owner, monkeypatch, sandbox)
    assert sandbox.started.wait(20)
    began = time.monotonic()
    with SessionLocal() as s:  # what POST /runs/<id>/stop does to a running build
        s.execute(update(FactoryRun).where(FactoryRun.id == run_id).values(status="stopping"))
        s.commit()
    thread.join(30)
    assert not thread.is_alive()
    assert sandbox.cancelled.is_set() and time.monotonic() - began < 15
    run = _run(live, run_id)
    assert run.status == "stopped" and run.end_reason == "stopped"
    with live.app_context():
        attempts = db_session.scalars(
            select(FactoryTaskAttempt).where(FactoryTaskAttempt.run_id == run_id)
        ).all()
        # Finalized only after clean-up: no attempt is left running.
        assert attempts and all(a.status != "running" for a in attempts)
        db_session.remove()


def test_the_time_limit_cancels_a_long_command(live, owner, monkeypatch):
    sandbox = WaitingSandbox()
    run_id, thread = _live_run(live, owner, monkeypatch, sandbox, factory_max_run_seconds=3)
    thread.join(30)
    assert not thread.is_alive() and sandbox.cancelled.is_set()
    run = _run(live, run_id)
    assert run.status == "failed" and run.end_reason == "out_of_time"
    assert "ran out of time" in run.error


def test_a_cancelled_run_starts_no_new_command():
    cancel = threading.Event()
    cancel.set()
    assert run_in(FakeSandbox(), {}, "pytest", image="i", timeout=5, cancel=cancel).cancelled

    class OldSandbox:  # a backend without cancel support still works
        name = "old"

        def run(self, files, command, *, image, timeout):
            return ExecResult(0, "ran")

    assert run_in(OldSandbox(), {}, "x", image="i", timeout=5, cancel=threading.Event()).ok


# --- YM-02-05: the sandbox boundary ---------------------------------------------------


def test_docker_limits_and_a_dedicated_host():
    local = DockerSandbox(pids=64, disk_mb=100, tmp_mb=32)
    line = local.command_line("/tmp/w", "img:1", "pytest", "n")
    assert line[line.index("--pids-limit") + 1] == "64"
    assert f"fsize={100 * 1024 * 1024}" in line and "nofile=1024:1024" in line
    assert "/tmp:rw,size=32m" in line and "--network" in line and "none" in line
    assert "/tmp/w:/work:rw" in line and "--interactive" not in line
    assert "DOCKER_HOST" not in local.env() or local.env()["DOCKER_HOST"] == __import__(
        "os"
    ).environ.get("DOCKER_HOST")

    remote = DockerSandbox(docker_host="ssh://builder@10.0.0.5", tls_dir="/certs", disk_mb=100)
    assert remote.remote
    line = remote.command_line(None, "img:1", "pytest -q", "n")
    assert "--volume" not in line and "--interactive" in line
    assert any(part.startswith("/work:rw,exec,size=100m,uid=65534") for part in line)
    assert line[-1] == "pytest -q"  # passed as an argument, never spliced into the script
    env = remote.env()
    assert env["DOCKER_HOST"] == "ssh://builder@10.0.0.5"
    assert env["DOCKER_TLS_VERIFY"] == "1" and env["DOCKER_CERT_PATH"] == "/certs"


def test_files_go_to_a_remote_host_as_a_checked_tar():
    data = tar_bytes({"src/app.py": "print(1)\n", "README.md": "hi"})
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        names = tar.getnames()
        assert {"src", "src/app.py", "README.md"} <= set(names)
        assert tar.extractfile("src/app.py").read() == b"print(1)\n"
    with pytest.raises(ValueError):
        tar_bytes({"../etc/passwd": "x"})


def test_the_boundary_probe_reads_its_report():
    good = {
        "egress": "blocked",
        "dns": "blocked",
        "docker_socket": [],
        "work": [PROBE_FILE],
        "uid": 65534,
        "cap_eff": "0000000000000000",
        "root_fs": "read-only",
        "foreign_mounts": [],
    }
    assert all(c.ok for c in inside_checks(good))
    bad = {**good, "egress": "open", "docker_socket": ["/var/run/docker.sock"], "uid": 0}
    failed = {c.name for c in inside_checks(bad) if not c.ok}
    assert failed == {"outgoing network", "Docker socket", "user"}


def test_previews_must_not_live_under_ymer_s_own_host():
    same = Settings(
        public_url="https://ymer.example.com", factory_preview_url="https://*.ymer.example.com"
    )
    assert preview_check(same).ok is False
    apart = Settings(
        public_url="https://ymer.example.com", factory_preview_url="https://*.apps.example.net"
    )
    assert preview_check(apart).ok is True
    assert preview_check(Settings(factory_preview_url=None, preview_domain=None)) is None


# --- YM-02-06: the log ----------------------------------------------------------------


def test_log_lines_are_numbered_append_only_and_carry_their_task(app, client, team):
    _planned(client, team)
    run_id = _start(client, team)
    work_once(app)
    events = _get(client, team, run_id).get_json()["events"]
    seqs = [e["seq"] for e in events]
    assert seqs == list(range(1, len(seqs) + 1))
    task_lines = [e for e in events if e["kind"] == "task"]
    assert task_lines and all(e["task_key"] is not None and e["attempt_id"] for e in task_lines)
    with SessionLocal() as s:
        with pytest.raises(DBAPIError, match="append-only"):
            s.execute(
                update(FactoryRunEvent)
                .where(FactoryRunEvent.run_id == run_id)
                .values(title="rewritten")
            )
        s.rollback()
        assert s.scalar(select(FactoryRun.event_seq).where(FactoryRun.id == run_id)) == seqs[-1]


def test_reconnecting_replays_missed_lines_in_order(app, client, team):
    _planned(client, team)
    run_id = _start(client, team)
    with app.app_context():
        for n in range(620):
            add_event(db_session, run_id, "note", f"line {n}")
        db_session.commit()
        db_session.remove()
    first = _get(client, team, run_id).get_json()
    assert len(first["events"]) == 500 and first["has_more"] is True
    # The page lost its connection after line 250: it asks from there.
    rest, after = [], 250
    while True:
        page = _get(client, team, run_id, after).get_json()
        rest += page["events"]
        if not page["has_more"]:
            break
        after = page["events"][-1]["seq"]
    assert [e["seq"] for e in rest] == list(range(251, 621))


def test_output_with_a_nul_character_is_logged_without_it(app, client, team):
    # What a command printed is text from outside: a test that dumps a binary file prints
    # NUL, which PostgreSQL cannot store (ymer.text). The line used to fail to save.
    _planned(client, team)
    run_id = _start(client, team)
    with app.app_context():
        add_event(db_session, run_id, "command", "$ cat app\x00.bin", "ELF\x00\x00 done\n")
        db_session.commit()
        db_session.remove()
    event = _get(client, team, run_id).get_json()["events"][-1]
    assert (event["title"], event["detail"]) == ("$ cat app.bin", "ELF done\n")


def test_a_secret_with_nul_between_its_letters_is_still_redacted(app, client, team):
    # Output in UTF-16 read as bytes has a NUL after every letter, and no pattern for a
    # secret matches that. The NULs have to be out before the line is redacted: taken
    # out afterwards, they left the secret in the log, readable.
    token = "ghp_" + "A1b2C3d4E5" * 4
    wide = f"token: {token}".encode("utf-16-le").decode("utf-8", "replace")
    assert "\x00" in wide and token not in wide
    _planned(client, team)
    run_id = _start(client, team)
    with app.app_context():
        add_event(db_session, run_id, "command", wide, wide + "\n")
        db_session.commit()
        db_session.remove()
    event = _get(client, team, run_id).get_json()["events"][-1]
    assert (event["title"], event["detail"]) == (f"token: {MASK}", f"token: {MASK}\n")


def test_secrets_never_reach_the_log(app, client, team):
    _settings(app).ai_api_key = "sk-ant-test-0123456789abcdefghij-secretvalue"
    _planned(client, team)
    run_id = _start(client, team)
    with app.app_context():
        add_event(
            db_session,
            run_id,
            "command",
            "$ env",
            "YMER_AI_API_KEY=sk-ant-test-0123456789abcdefghij-secretvalue\n"
            "GITHUB=ghp_abcdefghijklmnopqrstuvwxyz0123456789\n"
            "url=https://deploy:hunter2hunter2@git.example.com/x.git\n"
            "Authorization: Bearer abcdef0123456789abcdef\n",
        )
        db_session.commit()
        db_session.remove()
    detail = _get(client, team, run_id).get_json()["events"][-1]["detail"]
    for secret in (
        "secretvalue",
        "ghp_abcdefghijklmnopqrstuvwxyz0123456789",
        "hunter2hunter2",
        "abcdef0123456789abcdef",
    ):
        assert secret not in detail
    assert detail.count(MASK) >= 4


def test_redaction_patterns():
    assert redact("key sk-proj-abcdefghijklmnopqrstuvwxyz", secrets=()) == f"key {MASK}"
    assert (
        redact("AKIA" + "ABCDEFGHIJKLMNOP", secrets=()) == MASK
    )  # split: no real key in the source
    assert MASK in redact(
        "-----BEGIN RSA PRIVATE KEY-----\nabc\n-----END RSA PRIVATE KEY-----", secrets=()
    )
    assert redact("password = 'correcthorse'", secrets=()) == f"password = '{MASK}'"
    assert redact("my value here", secrets=["value here"]) == f"my {MASK}"
    assert redact("nothing to see", secrets=()) == "nothing to see"
    assert redact(None) is None


def test_retention_keeps_how_old_runs_started_and_ended(app, client, team):
    _planned(client, team)
    run_id = _start(client, team)
    work_once(app)
    before = _get(client, team, run_id).get_json()["events"]
    assert len(before) > 3
    with app.app_context():
        assert prune(db_session, 30) == 0  # it finished just now
        db_session.execute(text("ALTER TABLE factory_runs DISABLE TRIGGER factory_runs_transition"))
        db_session.execute(
            update(FactoryRun)
            .where(FactoryRun.id == run_id)
            .values(finished_at=func.now() - timedelta(days=40))
        )
        db_session.execute(text("ALTER TABLE factory_runs ENABLE TRIGGER factory_runs_transition"))
        db_session.commit()
        assert prune(db_session, 30) > 0
        assert prune(db_session, 0) == 0  # 0 keeps everything
        db_session.remove()
    after = _get(client, team, run_id).get_json()["events"]
    assert after[0]["seq"] == before[0]["seq"] and after[-1]["seq"] == before[-1]["seq"]
    assert {e["kind"] for e in after} <= {"start", "finish", "retry", "reconcile"} | {
        before[0]["kind"],
        before[-1]["kind"],
    }


def test_the_side_effect_ledger_is_scoped_to_its_factory(app, client, team):
    run_id = _effect_run(app, client, team)
    with app.app_context():
        run = db_session.get(FactoryRun, run_id)
        prior = side_effects.begin(
            db_session, run, task_key=None, connector="gh", tool="t", arguments={}
        )
        effect_id = prior.effect.id
        db_session.remove()
    other = f"{team.base}/factories/{uuid.uuid4()}/side-effects/{effect_id}"
    assert client.post(other, json={"made": True}, headers=team.editor.headers).status_code in (
        403,
        404,
    )
    with app.app_context():
        assert db_session.get(FactorySideEffect, effect_id).status == "pending"
        db_session.remove()
