# ruff: noqa: F811  (the team fixture is imported from test_factory)
"""Leases and crash recovery for Factory builds and checks.

A crashed worker is simulated by claiming a run (which takes a lease) and then moving the
lease's expiry into the past, as if no heartbeat had come for a whole lease. A worker that
only stalled is simulated by a sandbox that lets its lease be taken away mid-command.
"""

import time
import uuid
from datetime import timedelta

import pytest
from sqlalchemy import func, select, update

from tests.test_factory import _approved_brief, team  # noqa: F401 (fixture)
from ymer.app import settings_for
from ymer.db import SessionLocal, db_session, get_engine
from ymer.factory.build import claim_next_run, read_tasks
from ymer.factory.ci import claim_next_ci
from ymer.factory.lease import Heartbeat, LeaseLost, holding, take_lease
from ymer.factory.recovery import LOST_BUILD, LOST_CHECKS, recover_stale
from ymer.factory.runner import work_once
from ymer.factory.sandbox.fake import FakeSandbox
from ymer.models import FactoryCiRun, FactoryFile, FactoryRun, FactoryRunEvent


def _planned(client, team):
    h = team.editor.headers
    _approved_brief(client, team)
    client.post(f"{team.url}/architecture", json={"stack": "python-cli"}, headers=h)
    return client.post(f"{team.url}/approve-plan", headers=h).get_json()["factory"]


def _start(client, team) -> uuid.UUID:
    resp = client.post(f"{team.url}/runs", headers=team.editor.headers)
    assert resp.status_code == 202, resp.get_json()
    return uuid.UUID(resp.get_json()["run"]["id"])


def _expire(model, row_id) -> None:
    """The worker died: no heartbeat came for longer than the lease. (A session of its
    own, so it never disturbs a build running in this thread.)"""
    with SessionLocal() as session:
        session.execute(
            update(model)
            .where(model.id == row_id)
            .values(lease_expires_at=func.clock_timestamp() - timedelta(seconds=5))
        )
        session.commit()


def _crash_while_building(app, tasks_page_id: uuid.UUID) -> uuid.UUID:
    """Claim the queued build (the oldest), put its first task In progress, and die."""
    from ymer.factory.build import IN_PROGRESS, set_task_status

    with app.app_context():
        run_id = claim_next_run(db_session)
        assert run_id is not None
        first = read_tasks(db_session, tasks_page_id)[0]
        set_task_status(db_session, tasks_page_id, first["row_id"], IN_PROGRESS)
        db_session.commit()
        db_session.remove()
    _expire(FactoryRun, run_id)
    return run_id


def _run(app, run_id) -> FactoryRun:
    with app.app_context():
        run = db_session.get(FactoryRun, run_id)
        db_session.expunge(run)
        db_session.remove()
        return run


def _events(app, run_id) -> list[tuple[str, str, str | None]]:
    with app.app_context():
        rows = db_session.scalars(
            select(FactoryRunEvent)
            .where(FactoryRunEvent.run_id == run_id)
            .order_by(FactoryRunEvent.seq)
        )
        out = [(e.kind, e.title, e.detail) for e in rows]
        db_session.remove()
        return out


# --- claiming ----------------------------------------------------------------------------


def test_claiming_a_build_takes_a_lease(app, client, team):
    _planned(client, team)
    run_id = _start(client, team)
    with app.app_context():
        assert claim_next_run(db_session) == run_id
        run = db_session.get(FactoryRun, run_id)
        db_session.refresh(run)
        assert run.status == "running" and run.lease_token == 1 and run.attempt == 1
        assert run.lease_owner and run.heartbeat_at is not None
        assert run.lease_expires_at > run.heartbeat_at
        db_session.remove()
    # A live lease is left alone.
    assert not recover_stale(settings_for(app))
    assert _run(app, run_id).status == "running"


# --- builds ------------------------------------------------------------------------------


def test_a_crashed_build_is_failed_requeued_and_finished_by_the_next_worker(app, client, team):
    planned = _planned(client, team)
    tasks_page = uuid.UUID(planned["tasks"]["id"])
    _start(client, team)
    crashed = _crash_while_building(app, tasks_page)

    # Opening the page notices the dead build and queues it again at once.
    data = client.get(team.url, headers=team.viewer.headers).get_json()["factory"]
    assert data["build"]["latest_run"]["status"] == "queued"

    old = _run(app, crashed)
    assert old.status == "failed" and old.error.startswith(LOST_BUILD)
    assert "started again" in old.error and old.finished_at is not None
    assert old.lease_owner is None and old.lease_token == 2  # the dead worker is fenced out
    assert ("finish", "Build failed", old.error) in _events(app, crashed)
    with app.app_context():
        assert {t["status"] for t in read_tasks(db_session, tasks_page)} == {"To do"}
        retry = db_session.scalars(
            select(FactoryRun).where(FactoryRun.retry_of_id == crashed)
        ).one()
        retry_id = retry.id
        assert retry.status == "queued" and retry.attempt == 2
        assert retry.context["stack"] == "python-cli"
        db_session.remove()
    runs = client.get(f"{team.url}/runs", headers=team.viewer.headers).get_json()["runs"]
    assert runs[0]["id"] == str(retry_id) and runs[0]["attempt"] == 2
    assert runs[0]["retry_of"] == str(crashed)

    # The next worker picks the retry up and the build finishes.
    assert work_once(app) is True
    done = _run(app, retry_id)
    assert done.status == "passed", done.error
    assert _run(app, crashed).status == "failed"


def test_a_worker_poll_recovers_crashed_builds(app, client, team):
    planned = _planned(client, team)
    _start(client, team)
    crashed = _crash_while_building(app, uuid.UUID(planned["tasks"]["id"]))
    # No one opened the page: the worker's own loop finds the dead build.
    assert work_once(app) is True
    assert _run(app, crashed).status == "failed"
    with app.app_context():
        retry = db_session.scalars(
            select(FactoryRun).where(FactoryRun.retry_of_id == crashed)
        ).one()
        assert retry.status == "passed", retry.error
        db_session.remove()


def test_retries_stop_after_the_limit_and_the_project_is_free_again(app, client, team):
    planned = _planned(client, team)
    tasks_page = uuid.UUID(planned["tasks"]["id"])
    _start(client, team)
    first = _crash_while_building(app, tasks_page)
    found = recover_stale(settings_for(app))
    assert found.builds == [first] and len(found.build_retries) == 1
    second = _crash_while_building(app, tasks_page)  # the retry dies too
    assert second == found.build_retries[0]
    found = recover_stale(settings_for(app))
    assert found.builds == [second] and found.build_retries == []
    run = _run(app, second)
    assert run.status == "failed" and run.error == LOST_BUILD and run.attempt == 2
    # Nothing is running any more, so a person can start a new build.
    _start(client, team)


def test_a_dead_build_that_was_asked_to_stop_is_stopped_not_retried(app, client, team):
    _planned(client, team)
    crashed = _start(client, team)
    with app.app_context():
        claim_next_run(db_session)
        db_session.remove()
    stop = client.post(f"{team.url}/runs/{crashed}/stop", headers=team.editor.headers)
    assert stop.get_json()["run"]["status"] == "stopping"
    _expire(FactoryRun, crashed)  # and then the worker died
    found = recover_stale(settings_for(app))
    assert found.builds == [crashed] and found.build_retries == []
    run = _run(app, crashed)
    assert run.status == "stopped" and "stopped responding" in run.summary


def test_runs_from_before_leases_are_recovered_after_a_lease_without_news(app, client, team):
    planned = _planned(client, team)
    run_id = _start(client, team)
    with app.app_context():
        # Marked running with no lease and no heartbeat, long ago.
        db_session.execute(
            update(FactoryRun)
            .where(FactoryRun.id == run_id)
            .values(status="running", started_at=func.now() - timedelta(hours=1))
        )
        db_session.commit()
        db_session.remove()
    assert recover_stale(settings_for(app)).builds == [run_id]
    assert planned["tasks"]["count"] > 0


# --- fencing -----------------------------------------------------------------------------


class StallingSandbox(FakeSandbox):
    """Stalls on its first command long enough to lose the lease, the way a hung worker
    would, while another worker's recovery takes the run away."""

    def __init__(self, app):
        super().__init__()
        self.app = app
        self.stalled = False

    def run(self, files, command, *, image, timeout):
        if not self.stalled:
            self.stalled = True
            # The build had nothing unsaved when it hung (tests share one connection, so
            # this keeps the build's own rollback from undoing recovery's work).
            db_session.commit()
            with SessionLocal() as session:
                run_id = session.scalar(select(FactoryRun.id).where(FactoryRun.status == "running"))
                self.files_at_stall = session.scalar(select(func.count()).select_from(FactoryFile))
            _expire(FactoryRun, run_id)
            found = recover_stale(settings_for(self.app))
            assert found.builds == [run_id]
            # The worker wakes up and writes a file, as its next tool call would.
            factory_id = db_session.get(FactoryRun, run_id).factory_id
            db_session.add(FactoryFile(factory_id=factory_id, path="late.txt", content="x"))
        return super().run(files, command, image=image, timeout=timeout)


def test_a_stalled_worker_cannot_write_after_its_build_was_taken_away(app, client, team):
    _planned(client, team)
    sandbox = StallingSandbox(app)
    app.extensions["ymer_factory_sandbox"] = sandbox
    run_id = _start(client, team)
    assert work_once(app) is True  # claims, stalls, loses the lease, gives up quietly

    run = _run(app, run_id)
    # The stalled worker did not overwrite recovery's verdict with its own.
    assert run.status == "failed" and run.error.startswith(LOST_BUILD)
    titles = [title for _kind, title, _detail in _events(app, run_id)]
    assert "Build passed" not in titles and titles[-1] == "Build failed"
    with app.app_context():
        # Nothing it wrote after the stall was saved.
        files_now = db_session.scalar(select(func.count()).select_from(FactoryFile))
        assert files_now == sandbox.files_at_stall
        late = select(FactoryFile).where(FactoryFile.path == "late.txt")
        assert db_session.scalar(late) is None
        retry = db_session.scalars(select(FactoryRun).where(FactoryRun.retry_of_id == run_id)).one()
        # Waiting out its backoff (none in tests): the next worker poll claims it.
        assert retry.status == "retry_wait" and retry.retry_class == "lost_worker"
        db_session.remove()


def test_a_fenced_commit_raises_and_keeps_raising(app, client, team):
    _planned(client, team)
    run_id = _start(client, team)
    with app.app_context():
        claim_next_run(db_session)
        with pytest.raises(LeaseLost), holding(db_session, FactoryRun, run_id, 1, seconds=60):
            # Someone else takes the run (recovery, or a forced stop).
            with SessionLocal() as other:
                other.execute(
                    update(FactoryRun)
                    .where(FactoryRun.id == run_id)
                    .values(lease_token=FactoryRun.lease_token + 1)
                )
                other.commit()
            db_session.get(FactoryRun, run_id).summary = "stale write"
            try:
                db_session.commit()
            finally:
                db_session.rollback()
                # Still fenced: a second try fails too.
                db_session.get(FactoryRun, run_id).summary = "stale write"
                with pytest.raises(LeaseLost):
                    db_session.commit()
                db_session.rollback()
            raise AssertionError("unreachable")
        db_session.remove()
    assert _run(app, run_id).summary is None


def test_the_heartbeat_renews_the_lease_until_it_is_taken(app, database_available):
    """The heartbeat thread on a real, committed row (the db fixture's shared connection
    would hide rows from the heartbeat's own connection)."""
    if not database_available:
        pytest.skip("Postgres not reachable")
    from sqlalchemy import Column, DateTime, Integer, MetaData, Table, Uuid

    engine = get_engine(app)
    probe = Table(
        f"lease_probe_{uuid.uuid4().hex[:8]}",
        MetaData(),
        Column("id", Uuid, primary_key=True),
        Column("lease_token", Integer, nullable=False),
        Column("lease_expires_at", DateTime(timezone=True)),
        Column("heartbeat_at", DateTime(timezone=True)),
    )
    probe.create(engine)
    row_id = uuid.uuid4()
    try:
        with engine.begin() as conn:
            conn.execute(probe.insert().values(id=row_id, lease_token=3))
        beat = Heartbeat(engine, probe, row_id, token=3, seconds=1)
        beat.start()
        time.sleep(1.5)  # longer than the lease: only renewals keep it alive
        with engine.connect() as conn:
            alive = conn.scalar(
                select(probe.c.lease_expires_at > func.clock_timestamp()).where(
                    probe.c.id == row_id
                )
            )
        assert alive is True and beat.is_alive()
        with engine.begin() as conn:  # taken away
            conn.execute(probe.update().values(lease_token=4))
        assert beat.lost.wait(3)
        beat.stop()
        assert not beat.is_alive()
    finally:
        probe.drop(engine)


def test_forcing_a_stop_fences_out_the_stuck_worker(app, client, team):
    _planned(client, team)
    run_id = _start(client, team)
    with app.app_context():
        claim_next_run(db_session)
        token = db_session.scalar(select(FactoryRun.lease_token).where(FactoryRun.id == run_id))
        db_session.remove()
    url = f"{team.url}/runs/{run_id}/stop"
    client.post(url, headers=team.editor.headers)
    assert client.post(url, headers=team.editor.headers).get_json()["run"]["status"] == "stopped"
    run = _run(app, run_id)
    assert run.lease_token == token + 1 and run.lease_owner is None


# --- checks ------------------------------------------------------------------------------


def test_crashed_checks_are_marked_and_run_again(app, client, team):
    _planned(client, team)
    _start(client, team)
    assert work_once(app) is True  # the build passes and its checks pass
    resp = client.post(f"{team.url}/checks", headers=team.editor.headers)
    assert resp.status_code == 202, resp.get_json()
    with app.app_context():
        ci_id = claim_next_ci(db_session)
        assert ci_id is not None
        db_session.remove()
    _expire(FactoryCiRun, ci_id)

    found = recover_stale(settings_for(app))
    assert found.checks == [ci_id] and len(found.check_retries) == 1
    with app.app_context():
        dead = db_session.get(FactoryCiRun, ci_id)
        assert dead.status == "error" and dead.summary.startswith(LOST_CHECKS)
        retry = db_session.get(FactoryCiRun, found.check_retries[0])
        assert retry.status == "queued" and retry.attempt == 2 and retry.retry_of_id == ci_id
        assert retry.trigger == "manual" and retry.number == dead.number + 1
        db_session.remove()
    assert work_once(app) is True
    with app.app_context():
        assert db_session.get(FactoryCiRun, found.check_retries[0]).status == "passed"
        db_session.remove()


def test_take_lease_bumps_the_token_every_claim(app, client, team):
    _planned(client, team)
    run_id = _start(client, team)
    with app.app_context():
        run = db_session.get(FactoryRun, run_id)
        take_lease(run, 30)
        db_session.commit()
        take_lease(run, 30)
        db_session.commit()
        assert run.lease_token == 2
        db_session.remove()


def test_a_worker_that_lost_the_run_before_starting_does_not_adopt_the_new_lease(app, client, team):
    _planned(client, team)
    run_id = _start(client, team)
    with app.app_context():
        claim_next_run(db_session)
        db_session.remove()
    # Before the worker gets going, its lease runs out and recovery takes the run.
    _expire(FactoryRun, run_id)
    assert recover_stale(settings_for(app)).builds == [run_id]
    with app.app_context():
        with pytest.raises(LeaseLost), holding(db_session, FactoryRun, run_id, 1, seconds=60):
            raise AssertionError("must not run")
        db_session.rollback()
        db_session.remove()


def test_inline_mode_starts_queued_runs_whose_thread_never_ran(app, client, team, monkeypatch):
    from ymer.factory import runner

    _planned(client, team)
    run_id = _start(client, team)
    with SessionLocal() as session:  # queued long ago, and its thread is gone
        session.execute(
            update(FactoryRun)
            .where(FactoryRun.id == run_id)
            .values(created_at=func.now() - timedelta(minutes=10))
        )
        session.commit()
    started = []
    monkeypatch.setattr(runner, "start_inline", lambda _app, rid: started.append(rid))
    settings_for(app).factory_run_inline = True
    client.get(team.url, headers=team.viewer.headers)
    assert started == [run_id]
    settings_for(app).factory_run_inline = False
    started.clear()
    client.get(team.url, headers=team.viewer.headers)
    assert started == []  # workers claim queued runs themselves


def test_the_heartbeat_stops_renewing_when_the_worker_makes_no_progress(app, database_available):
    if not database_available:
        pytest.skip("Postgres not reachable")
    beat = Heartbeat(get_engine(app), FactoryRun.__table__, uuid.uuid4(), 1, 1, stall_seconds=0.1)
    beat.start()
    assert beat.stalled.wait(3)
    beat.stop()
    assert not beat.lost.is_set()


def test_lease_settings_must_be_positive():
    from pydantic import ValidationError

    from ymer.config import Settings

    with pytest.raises(ValidationError):
        Settings(factory_lease_seconds=0)


def test_stopping_a_dead_build_stops_it_instead_of_starting_it_again(app, client, team):
    planned = _planned(client, team)
    _start(client, team)
    crashed = _crash_while_building(app, uuid.UUID(planned["tasks"]["id"]))  # lease expired
    stop = client.post(f"{team.url}/runs/{crashed}/stop", headers=team.editor.headers)
    assert stop.get_json()["run"]["status"] == "stopping"
    client.get(team.url, headers=team.viewer.headers)  # recovery runs
    assert _run(app, crashed).status == "stopped"
    with app.app_context():
        assert (
            db_session.scalars(select(FactoryRun).where(FactoryRun.retry_of_id == crashed)).first()
            is None
        )
        db_session.remove()


def test_forcing_a_stop_puts_the_task_back(app, client, team):
    from ymer.factory.build import IN_PROGRESS, set_task_status

    planned = _planned(client, team)
    tasks_page = uuid.UUID(planned["tasks"]["id"])
    run_id = _start(client, team)
    with app.app_context():
        claim_next_run(db_session)
        first = read_tasks(db_session, tasks_page)[0]
        set_task_status(db_session, tasks_page, first["row_id"], IN_PROGRESS)
        db_session.commit()
        db_session.remove()
    url = f"{team.url}/runs/{run_id}/stop"
    client.post(url, headers=team.editor.headers)
    assert client.post(url, headers=team.editor.headers).get_json()["run"]["status"] == "stopped"
    with app.app_context():
        assert {t["status"] for t in read_tasks(db_session, tasks_page)} == {"To do"}
        db_session.remove()


def test_a_worker_never_runs_a_build_it_does_not_hold(app, client, team):
    from ymer.factory.build import execute_run
    from ymer.factory.lease import WORKER_ID

    _planned(client, team)
    run_id = _start(client, team)
    with app.app_context():
        claim_next_run(db_session)
        db_session.remove()
    # Recovery took the run between the claim and the start (owner cleared, token bumped)
    # and the row was marked running again; or another worker holds it.
    for owner in (None, "other-host:1:abcd"):
        with SessionLocal() as session:
            session.execute(
                update(FactoryRun)
                .where(FactoryRun.id == run_id)
                .values(status="running", lease_owner=owner, lease_token=FactoryRun.lease_token + 1)
            )
            session.commit()
        assert owner != WORKER_ID
        with app.app_context():
            execute_run(
                db_session,
                run_id,
                chat=None,
                sandbox=None,
                settings=settings_for(app),
            )
            db_session.remove()
        assert _events(app, run_id) == []  # it never started


class NoSandbox:
    """A sandbox a worker that does not hold the run must never touch."""

    def run(self, *args, **kwargs):
        raise AssertionError("ran a command for a run this worker does not hold")


def _queued_checks(app, client, team) -> uuid.UUID:
    _planned(client, team)
    _start(client, team)
    assert work_once(app) is True  # the build passes and its checks pass
    resp = client.post(f"{team.url}/checks", headers=team.editor.headers)
    assert resp.status_code == 202, resp.get_json()
    with app.app_context():
        ci_id = claim_next_ci(db_session)
        assert ci_id is not None
        db_session.remove()
    return ci_id


def test_a_worker_never_runs_checks_it_does_not_hold(app, client, team):
    from ymer.factory.ci import execute_ci
    from ymer.factory.lease import WORKER_ID

    ci_id = _queued_checks(app, client, team)
    for owner in (None, "other-host:1:abcd"):
        with SessionLocal() as session:
            session.execute(
                update(FactoryCiRun)
                .where(FactoryCiRun.id == ci_id)
                .values(lease_owner=owner, lease_token=FactoryCiRun.lease_token + 1)
            )
            session.commit()
            before = session.get(FactoryCiRun, ci_id)
            status, steps, summary = before.status, list(before.steps), before.summary
            history = session.scalar(select(func.count()).select_from(FactoryCiRun))
        assert owner != WORKER_ID
        with app.app_context():
            fix = execute_ci(db_session, ci_id, sandbox=NoSandbox(), settings=settings_for(app))
            db_session.remove()
        assert fix is None
        with SessionLocal() as session:
            after = session.get(FactoryCiRun, ci_id)
            assert (after.status, after.steps, after.summary) == (status, steps, summary)
            assert after.status == "running"
            assert session.scalar(select(func.count()).select_from(FactoryCiRun)) == history


def test_a_build_dispatched_twice_in_one_process_runs_once(app, client, team):
    """Threads of one process share its worker name, so the lease alone cannot stop a
    second thread from running a build or checks the first is already running."""
    from ymer.factory.build import execute_run
    from ymer.factory.lease import executing_here

    _planned(client, team)
    run_id = _start(client, team)
    with app.app_context():
        claim_next_run(db_session)
        db_session.remove()
    with executing_here(FactoryRun, run_id) as first:
        assert first
        with app.app_context():
            execute_run(
                db_session, run_id, chat=None, sandbox=NoSandbox(), settings=settings_for(app)
            )
            db_session.remove()
        assert _events(app, run_id) == []  # the second dispatch did nothing
    with executing_here(FactoryRun, run_id) as again:
        assert again  # released when the first one finished


def test_checks_dispatched_twice_in_one_process_run_once(app, client, team):
    from ymer.factory.ci import execute_ci
    from ymer.factory.lease import executing_here

    ci_id = _queued_checks(app, client, team)
    with executing_here(FactoryCiRun, ci_id) as first:
        assert first
        with app.app_context():
            fix = execute_ci(db_session, ci_id, sandbox=NoSandbox(), settings=settings_for(app))
            db_session.remove()
        assert fix is None
        with SessionLocal() as session:
            ci = session.get(FactoryCiRun, ci_id)
            assert ci.status == "running" and ci.steps == []


def test_a_late_duplicate_dispatch_does_not_queue_checks_again(app, client, team):
    """A second dispatch of a build that returns once the first has passed it must not
    queue another set of checks for the same build."""
    from ymer.factory.runner import run_now

    _planned(client, team)
    run_id = _start(client, team)
    assert work_once(app) is True  # the build passes and its checks run
    with SessionLocal() as session:
        assert session.get(FactoryRun, run_id).status == "passed"
        checks = session.scalar(select(func.count()).select_from(FactoryCiRun))
    assert checks == 1
    run_now(app, run_id)
    with SessionLocal() as session:
        assert session.scalar(select(func.count()).select_from(FactoryCiRun)) == checks
