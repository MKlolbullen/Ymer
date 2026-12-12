"""Recovery and scaling of parallel builds (roadmap YM-07-06), under real concurrency.

Unlike most tests, these do not share one rolled-back connection: each worker thread
has its own database connection, as separate worker processes would, so the claims,
row locks and lease fences are exercised for real. Everything is committed in throwaway
workspaces that are deleted afterwards.
"""

import secrets
import threading
import time
import uuid
from collections import Counter

import pytest
from sqlalchemy import func, select, update

from ymer.db import SessionLocal, db_session, get_engine
from ymer.factory import fake_agent
from ymer.factory.bench import _plan_factory, _queue, measure, peak_overlap, run_bench
from ymer.factory.evals import load_ideas
from ymer.factory.recovery import LOST_BUILD
from ymer.factory.runner import work_once
from ymer.models import (
    AuditEvent,
    CiTrigger,
    FactoryCiRun,
    FactoryRelease,
    FactoryRun,
    FactoryTaskAttempt,
    Role,
    User,
    Workspace,
    WorkspaceMember,
)

pytestmark = pytest.mark.db


@pytest.fixture
def live(app, migrated_database):
    """The app on the real engine (no shared test transaction)."""
    from ymer.db import SessionLocal as Local

    Local.configure(bind=get_engine(app), join_transaction_mode="conditional_savepoint")
    settings = app.extensions["ymer_settings"]
    settings.factory_lease_seconds = 600  # the heartbeat stays quiet during a test
    return app


@pytest.fixture
def owner(live):
    """A throwaway user and workspace, committed, deleted afterwards."""
    from ymer.auth import hash_password, issue_token_pair

    with live.app_context():
        user = User(
            email=f"scale-{uuid.uuid4().hex[:8]}@test.invalid",
            password_hash=hash_password(secrets.token_urlsafe(16)),
            display_name="Scale test",
        )
        db_session.add(user)
        db_session.flush()
        ws = Workspace(name="Scale", created_by_id=user.id, factory_monthly_tokens=0)
        ws.members.append(WorkspaceMember(user_id=user.id, role=Role.OWNER))
        db_session.add(ws)
        db_session.commit()
        ids = (user.id, ws.id)
        token = issue_token_pair(user.id, user.token_version)["access_token"]
        db_session.remove()
    yield type(
        "Owner",
        (),
        {"user_id": ids[0], "ws_id": ids[1], "headers": {"Authorization": f"Bearer {token}"}},
    )
    with live.app_context():
        db_session.query(AuditEvent).filter(AuditEvent.workspace_id == ids[1]).delete()
        db_session.commit()
        for model, key in ((Workspace, ids[1]), (User, ids[0])):
            row = db_session.get(model, key)
            if row is not None:
                db_session.delete(row)
                db_session.commit()
        db_session.remove()


@pytest.fixture
def slow_model(monkeypatch):
    """Model turns that take a moment, so workers and tasks really overlap."""
    original = fake_agent.FakeAgent.step

    def step(self):
        time.sleep(0.05)
        return original(self)

    monkeypatch.setattr(fake_agent.FakeAgent, "step", step)


def _factory(live, owner, idea="bill-splitter") -> tuple[str, uuid.UUID]:
    found = next(i for i in load_ideas() if i.id == idea)
    url = _plan_factory(live, found, owner.ws_id, owner.user_id)
    return url, uuid.UUID(url.rsplit("/", 1)[-1])


def _workers(live, n: int, until) -> list[str]:
    errors: list[str] = []
    done = threading.Event()

    def loop():
        while not done.is_set():
            try:
                if not work_once(live):
                    time.sleep(0.05)
            except Exception as exc:  # noqa: BLE001
                errors.append(repr(exc))

    threads = [threading.Thread(target=loop) for _ in range(n)]
    for t in threads:
        t.start()
    clock = time.monotonic()
    try:
        while not until() and time.monotonic() - clock < 120:
            time.sleep(0.1)
    finally:
        done.set()
        for t in threads:
            t.join(30)
    return errors


def _idle(live, factory_ids):
    from ymer.factory.bench import _active

    return lambda: _active(live, factory_ids) == 0


def test_peak_overlap_counts_intervals_open_at_once():
    assert peak_overlap([(1, 3), (2, 4), (3, 5), (6, 7)]) == 2
    assert peak_overlap([]) == 0


def test_concurrent_workers_build_check_and_review_everything_once(live, owner, slow_model):
    live.extensions["ymer_settings"].factory_parallel_tasks = 2
    factories = [_factory(live, owner, i) for i in ("bill-splitter", "folder-tidy", "changelog")]
    ids = [f for _, f in factories]
    for url, _ in factories:
        _queue(live, url, owner.user_id)
    errors = _workers(live, 3, _idle(live, ids))
    assert errors == []

    m = measure(live, ids)
    assert m["builds"]["by_status"] == {"passed": 3}
    assert m["checks"]["by_status"] == {"passed": 3}
    assert m["integrity"] == {
        "tasks_merged_twice": 0,
        "builds_checked_twice": 0,
        "attempts_left_running": 0,
    }
    assert m["attempts"]["peak_parallel_overall"] >= 2  # workers and tasks overlapped
    with live.app_context():
        for _, fid in factories:
            runs = db_session.scalars(select(FactoryRun).where(FactoryRun.factory_id == fid)).all()
            assert len(runs) == 1 and runs[0].tasks_done == runs[0].tasks_total
            merged = Counter(
                a.task_key
                for a in db_session.scalars(
                    select(FactoryTaskAttempt).where(
                        FactoryTaskAttempt.run_id == runs[0].id,
                        FactoryTaskAttempt.status == "merged",
                    )
                )
            )
            assert set(merged.values()) == {1} and len(merged) == runs[0].tasks_total
        db_session.remove()


def test_the_database_refuses_a_second_merge_of_one_task(live, owner):
    url, fid = _factory(live, owner)
    _queue(live, url, owner.user_id)
    _workers(live, 1, _idle(live, [fid]))
    with live.app_context():
        merged = db_session.scalars(
            select(FactoryTaskAttempt)
            .where(FactoryTaskAttempt.status == "merged")
            .join(FactoryRun, FactoryRun.id == FactoryTaskAttempt.run_id)
            .where(FactoryRun.factory_id == fid)
        ).first()
        twin = FactoryTaskAttempt(
            id=uuid.uuid4(),
            run_id=merged.run_id,
            workspace_id=merged.workspace_id,
            plan_id=merged.plan_id,
            task_key=merged.task_key,
            number=merged.number + 1,
            status="merged",
            base_digest=merged.base_digest,
        )
        db_session.add(twin)
        from sqlalchemy.exc import IntegrityError

        with pytest.raises(IntegrityError, match="uq_factory_task_attempts_merged"):
            db_session.commit()
        db_session.rollback()
        db_session.remove()


def test_two_editors_releasing_at_once_make_one_release(live, owner):
    url, fid = _factory(live, owner)
    _queue(live, url, owner.user_id)
    _workers(live, 1, _idle(live, [fid]))
    statuses: list[int] = []
    barrier = threading.Barrier(2)

    def release():
        client = live.test_client()
        barrier.wait()
        statuses.append(client.post(f"{url}/releases", json={}, headers=owner.headers).status_code)

    threads = [threading.Thread(target=release) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert sorted(statuses) == [201, 409]
    with live.app_context():
        assert (
            db_session.scalar(
                select(func.count())
                .select_from(FactoryRelease)
                .where(FactoryRelease.factory_id == fid)
            )
            == 1
        )
        db_session.remove()


@pytest.mark.parametrize("built_before", [False, True])
def test_two_editors_starting_a_build_at_once_queue_one_build(
    live, owner, monkeypatch, built_before
):
    from ymer.api import factory as factory_api

    url, fid = _factory(live, owner)
    if built_before:  # a frozen plan already exists, so nothing else stops the second
        run_id = _queue(live, url, owner.user_id)
        stop = live.test_client().post(f"{url}/runs/{run_id}/stop", headers=owner.headers)
        assert stop.status_code == 200
    queue_run = factory_api.queue_run

    def slow_queue_run(*args, **kwargs):
        time.sleep(0.3)  # both requests are past the "already running" check by now
        return queue_run(*args, **kwargs)

    monkeypatch.setattr(factory_api, "queue_run", slow_queue_run)
    statuses: list[int] = []
    barrier = threading.Barrier(2)

    def start():
        client = live.test_client()
        barrier.wait()
        statuses.append(client.post(f"{url}/runs", headers=owner.headers).status_code)

    threads = [threading.Thread(target=start) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert sorted(statuses) == [202, 409]
    with live.app_context():
        queued = db_session.scalar(
            select(func.count())
            .select_from(FactoryRun)
            .where(FactoryRun.factory_id == fid, FactoryRun.status == "queued")
        )
        db_session.remove()
    assert queued == 1


def test_an_auto_fix_waits_for_a_build_being_started_and_then_stands_down(live, owner, monkeypatch):
    from ymer.api import factory as factory_api
    from ymer.factory.ci import auto_fix, queue_ci
    from ymer.models import FactoryProject

    url, fid = _factory(live, owner)
    first = _queue(live, url, owner.user_id)  # the build an auto-fix copies its setup from
    stop = live.test_client().post(f"{url}/runs/{first}/stop", headers=owner.headers)
    assert stop.status_code == 200
    with live.app_context():
        project = db_session.get(FactoryProject, fid)
        project.ci_auto_fix = True
        ci = queue_ci(db_session, project, trigger=CiTrigger.MANUAL)
        ci.status = "failed"
        db_session.commit()
        ci_id = ci.id
        db_session.remove()
    queue_run = factory_api.queue_run
    starting = threading.Event()

    def slow_queue_run(*args, **kwargs):
        starting.set()  # past the "already running" check, not yet committed
        time.sleep(0.5)
        return queue_run(*args, **kwargs)

    monkeypatch.setattr(factory_api, "queue_run", slow_queue_run)
    statuses: list[int] = []

    def start():
        statuses.append(live.test_client().post(f"{url}/runs", headers=owner.headers).status_code)

    thread = threading.Thread(target=start)
    thread.start()
    assert starting.wait(30)
    with live.app_context():
        project = db_session.get(FactoryProject, fid)
        failed = db_session.get(FactoryCiRun, ci_id)
        fix = auto_fix(db_session, project, failed, live.extensions["ymer_settings"])
        db_session.commit()
        db_session.remove()
    thread.join(30)
    assert statuses == [202]
    assert fix is None
    with live.app_context():
        active = db_session.scalar(
            select(func.count())
            .select_from(FactoryRun)
            .where(FactoryRun.factory_id == fid, FactoryRun.status.in_(["queued", "running"]))
        )
        db_session.remove()
    assert active == 1


def test_a_stop_during_a_parallel_build_ends_every_attempt(live, owner, slow_model):
    live.extensions["ymer_settings"].factory_parallel_tasks = 3
    url, fid = _factory(live, owner, "changelog")
    run_id = _queue(live, url, owner.user_id)

    def stop_once_parallel():
        with SessionLocal() as s:
            running = s.scalar(
                select(func.count()).where(
                    FactoryTaskAttempt.run_id == run_id, FactoryTaskAttempt.status == "running"
                )
            )
            merged = s.scalar(
                select(func.count()).where(
                    FactoryTaskAttempt.run_id == run_id, FactoryTaskAttempt.status == "merged"
                )
            )
        return running >= 2 or merged >= 2

    worker = threading.Thread(target=work_once, args=(live,))
    worker.start()
    clock = time.monotonic()
    while not stop_once_parallel() and time.monotonic() - clock < 60:
        time.sleep(0.02)
    resp = live.test_client().post(f"{url}/runs/{run_id}/stop", headers=owner.headers)
    assert resp.status_code == 200, resp.get_json()
    worker.join(60)

    with live.app_context():
        run = db_session.get(FactoryRun, run_id)
        assert run.status == "stopped"
        attempts = db_session.scalars(
            select(FactoryTaskAttempt).where(FactoryTaskAttempt.run_id == run_id)
        ).all()
        assert attempts and all(a.status != "running" for a in attempts)
        assert run.tasks_done < run.tasks_total
        # A stopped build is not checked, reviewed or released.
        assert db_session.scalar(select(func.count()).where(FactoryCiRun.factory_id == fid)) == 0
        db_session.remove()


def test_a_build_taken_from_a_stalled_worker_is_finished_once_by_another(live, owner, monkeypatch):
    """Worker A stalls mid-build (its lease runs out); worker B recovers the build, and
    its retry builds what A had not merged. A's late work is fenced out: no task is merged
    twice, and only the retry is checked."""
    live.extensions["ymer_settings"].factory_parallel_tasks = 2
    url, fid = _factory(live, owner, "changelog")
    run_id = _queue(live, url, owner.user_id)
    stalled, resume = threading.Event(), threading.Event()
    original = fake_agent.FakeAgent.step
    # Worker A's own thread, and the task threads of the build it runs.
    mine = ("worker-a", f"factory-{run_id.hex[:8]}")

    def step(self):
        # Worker A stalls once a task of its build has been merged.
        name = threading.current_thread().name
        if not resume.is_set() and name.startswith(mine) and _merged(run_id) >= 1:
            stalled.set()
            resume.wait(30)
        return original(self)

    monkeypatch.setattr(fake_agent.FakeAgent, "step", step)
    a = threading.Thread(target=work_once, args=(live,), name="worker-a")
    a.start()
    assert stalled.wait(60)
    # A's lease runs out (no heartbeat news); B comes along. A's other task thread may
    # still commit (and so renew the lease) before it too reaches the stall: expire the
    # lease until it stays expired.
    for _ in range(40):
        with SessionLocal() as s:
            s.execute(
                update(FactoryRun)
                .where(FactoryRun.id == run_id)
                .values(lease_expires_at=func.clock_timestamp())
            )
            s.commit()
        time.sleep(0.25)
        with SessionLocal() as s:
            expires = s.scalar(
                select(FactoryRun.lease_expires_at > func.clock_timestamp()).where(
                    FactoryRun.id == run_id
                )
            )
        if not expires:
            break
    done_by_a = _merged_titles(run_id)
    b = threading.Thread(target=lambda: [work_once(live) for _ in range(3)], name="worker-b")
    b.start()
    b.join(120)
    resume.set()  # A wakes up, and finds its build taken away
    a.join(60)

    with live.app_context():
        first = db_session.get(FactoryRun, run_id)
        assert first.status == "failed" and first.error.startswith(LOST_BUILD)
        retry = db_session.scalars(select(FactoryRun).where(FactoryRun.retry_of_id == run_id)).one()
        assert retry.status == "passed", retry.error
        db_session.remove()
    # A merged nothing after the takeover, and the retry did not redo A's tasks.
    assert _merged_titles(run_id) == done_by_a
    again = _merged_titles(retry.id)
    assert done_by_a and not (set(done_by_a) & set(again))
    with SessionLocal() as s:
        checked = s.scalars(
            select(FactoryCiRun.run_id).where(
                FactoryCiRun.factory_id == fid, FactoryCiRun.trigger == CiTrigger.BUILD.value
            )
        ).all()
    assert checked == [retry.id]


def _merged(run_id) -> int:
    with SessionLocal() as s:
        return s.scalar(
            select(func.count()).where(
                FactoryTaskAttempt.run_id == run_id, FactoryTaskAttempt.status == "merged"
            )
        )


def _merged_titles(run_id) -> list[int]:
    with SessionLocal() as s:
        return sorted(
            s.scalars(
                select(FactoryTaskAttempt.task_key).where(
                    FactoryTaskAttempt.run_id == run_id, FactoryTaskAttempt.status == "merged"
                )
            )
        )


def test_the_bench_reports_latency_size_and_failure_rates(live):
    report = run_bench(live, builds=2, workers=2, parallel_tasks=2, model_latency=0.01)
    m = report["metrics"]
    assert m["builds"]["count"] == 2 and m["builds"]["failure_rate"] == 0.0
    assert m["builds"]["queue_latency_seconds"]["n"] == 2
    assert m["attempts"]["copy_bytes"]["max"] > 0 and m["attempts"]["patch_bytes"]["n"] > 0
    assert not any(m["integrity"].values())
    assert report["temporal"]["warranted"] is False
    assert report["worker_errors"] == []
    with live.app_context():  # the bench cleaned up after itself
        assert (
            db_session.scalar(
                select(func.count()).select_from(User).where(User.email.like("factory-bench-%"))
            )
            == 0
        )
        db_session.remove()
