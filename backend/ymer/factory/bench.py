"""Benchmarking parallel builds under concurrent workers (roadmap YM-07-06).

``flask --app wsgi factory-bench`` plans several factories from the eval ideas
(``ymer.factory.evals``), queues one build for each at the same moment, and lets several
workers (threads, each with its own database connection, exactly like separate
``factory-worker`` processes) work the queue until it is empty: builds, their checks and
the review roles. Then it measures, from what the database recorded:

- **queue latency**: from a build (or check run) being queued to a worker starting it;
- **build and attempt durations**, and how many task attempts of one build really ran at
  the same time;
- **attempt size** ("worktree size"): each attempt works on its own copy of the app's
  files, so the copy's size times the attempts running at once is the memory parallel
  builds cost; and the size of what each attempt changed (its patch);
- **failure rates**: builds, attempts (merged, retried, conflict, blocked, stopped) and
  check runs by outcome;
- **integrity**: a task merged twice in one build, or a build whose checks were queued
  twice, is counted (and should always be zero: the database refuses the first, the
  dispatch guards the second).

The demo model answers instantly, so ``--model-latency`` and ``--sandbox-latency`` add a
delay per model turn and per sandbox command, to see how the scheduler behaves when the
slow parts are slow. Everything is created in a throwaway workspace that is deleted
afterwards (unless ``--keep``).
"""

import logging
import secrets
import statistics
import threading
import time
import uuid
from collections import Counter
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any

from flask import Flask

log = logging.getLogger(__name__)

REPORT_VERSION = 1
# Thresholds for the question the roadmap asks: does the Factory need a workflow engine
# such as Temporal? Only when the database queue measurably stops coping.
TEMPORAL_QUEUE_P95_SECONDS = 30.0
TEMPORAL_INFRA_FAILURE_RATE = 0.02


def _pct(values: list[float], pct: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    k = max(0, min(len(ordered) - 1, round(pct / 100 * (len(ordered) - 1))))
    return round(ordered[k], 3)


def _spread(values: list[float]) -> dict[str, float | None]:
    return {
        "n": len(values),
        "p50": _pct(values, 50),
        "p95": _pct(values, 95),
        "max": round(max(values), 3) if values else None,
        "mean": round(statistics.fmean(values), 3) if values else None,
    }


def _seconds(start: datetime | None, end: datetime | None) -> float | None:
    if start is None or end is None:
        return None
    return max(0.0, (end - start).total_seconds())


def peak_overlap(intervals: list[tuple[datetime, datetime]]) -> int:
    """The most intervals open at one moment."""
    points = [(s, 1) for s, _ in intervals] + [(e, -1) for _, e in intervals]
    best = now = 0
    for _, step in sorted(points, key=lambda p: (p[0], p[1])):
        now += step
        best = max(best, now)
    return best


@contextmanager
def _latency(app: Flask, model: float, sandbox: float):
    """Slow the demo model's turns and the sandbox's commands down (process-wide, undone
    on exit)."""
    from ymer.factory import fake_agent
    from ymer.factory.runner import sandbox_for

    saved_steps = (fake_agent.FakeAgent.step, fake_agent.FakeReviewer.step)
    saved_box = app.extensions.get("ymer_factory_sandbox")
    if model > 0:

        def slow(original):
            def step(self):
                time.sleep(model)
                return original(self)

            return step

        fake_agent.FakeAgent.step = slow(saved_steps[0])
        fake_agent.FakeReviewer.step = slow(saved_steps[1])
    if sandbox > 0:
        inner = sandbox_for(app)

        class Slow:
            name = inner.name if inner is not None else "off"

            def run(self, files, command, *, image, timeout):
                time.sleep(sandbox)
                return inner.run(files, command, image=image, timeout=timeout)

        app.extensions["ymer_factory_sandbox"] = Slow() if inner is not None else None
    try:
        yield
    finally:
        fake_agent.FakeAgent.step, fake_agent.FakeReviewer.step = saved_steps
        if sandbox > 0:
            if saved_box is None:
                app.extensions.pop("ymer_factory_sandbox", None)
            else:
                app.extensions["ymer_factory_sandbox"] = saved_box


def _plan_factory(app: Flask, idea: Any, workspace_id: uuid.UUID, user_id: uuid.UUID) -> str:
    """Take one idea through brief, architecture and plan; returns the factory's URL."""
    from ymer.app import settings_for
    from ymer.factory.evals import IdeaResult, _Client, _Stop
    from ymer.importing.markdown import markdown_to_state, prepare

    c = _Client(app, user_id, IdeaResult(id=idea.id, title=idea.title, expected_stack=idea.stack))
    base = f"/api/workspaces/{workspace_id}"
    spec = c.call(
        "setup", "POST", f"{base}/pages", (201,), json={"type": "document", "title": idea.title}
    )["page"]
    state = markdown_to_state(prepare(idea.text).text).state
    secret = {"X-Ymer-Collab-Secret": settings_for(app).collab_secret}
    if (
        c.http.put(
            f"/internal/collab/documents/{spec['id']}", data=state, headers=secret
        ).status_code
        != 204
    ):
        raise _Stop("setup", "Could not store the spec.")
    factory = c.call(
        "setup", "POST", f"{base}/pages", (201,), json={"type": "factory", "title": idea.title}
    )["page"]
    url = f"{base}/factories/{factory['id']}"
    c.call("setup", "PUT", f"{url}/sources", (200,), json={"page_ids": [spec["id"]]})
    data = c.call("brief", "POST", f"{url}/brief", (200, 201))["factory"]
    for q in data.get("questions", []):
        if q["status"] == "open":
            c.call(
                "brief", "PATCH", f"{url}/questions/{q['id']}", (200,), json={"status": "dismissed"}
            )
    c.call("brief", "POST", f"{url}/approve", (200,))
    c.call("architecture", "POST", f"{url}/architecture", (201,), json={"stack": idea.stack})
    c.call("plan", "POST", f"{url}/approve-plan", (200,))
    return url


def _queue(app: Flask, url: str, user_id: uuid.UUID) -> uuid.UUID:
    from ymer.factory.evals import IdeaResult, _Client

    c = _Client(app, user_id, IdeaResult(id="", title="", expected_stack=""))
    run = c.call("build", "POST", f"{url}/runs", (202,))["run"]
    return uuid.UUID(run["id"])


def _worker(app: Flask, done: threading.Event, errors: list[str], stats: Counter) -> None:
    from ymer.factory.runner import work_once

    while not done.is_set():
        try:
            if work_once(app):
                stats["jobs"] += 1
                continue
        except Exception as exc:  # noqa: BLE001 - a crash is a result, not the end
            log.exception("Bench worker crashed")
            errors.append(f"{type(exc).__name__}: {exc}"[:300])
        stats["idle_polls"] += 1
        time.sleep(0.05)


def _active(app: Flask, factory_ids: list[uuid.UUID]) -> int:
    from sqlalchemy import func, select

    from ymer.db import db_session
    from ymer.models import ACTIVE_RUN_STATUSES, CiStatus, FactoryCiRun, FactoryRun

    with app.app_context():
        try:
            runs = db_session.scalar(
                select(func.count()).where(
                    FactoryRun.factory_id.in_(factory_ids),
                    FactoryRun.status.in_(ACTIVE_RUN_STATUSES),
                )
            )
            checks = db_session.scalar(
                select(func.count()).where(
                    FactoryCiRun.factory_id.in_(factory_ids),
                    FactoryCiRun.status.in_((CiStatus.QUEUED.value, CiStatus.RUNNING.value)),
                )
            )
            return int(runs or 0) + int(checks or 0)
        finally:
            db_session.remove()


def measure(app: Flask, factory_ids: list[uuid.UUID]) -> dict:
    """What the database recorded about these factories' builds, checks and attempts."""
    from sqlalchemy import func, select

    from ymer.db import db_session
    from ymer.models import (
        CiTrigger,
        FactoryCiRun,
        FactoryFile,
        FactoryRun,
        FactoryTaskAttempt,
    )

    with app.app_context():
        try:
            runs = list(
                db_session.scalars(select(FactoryRun).where(FactoryRun.factory_id.in_(factory_ids)))
            )
            run_ids = [r.id for r in runs]
            attempts = (
                list(
                    db_session.scalars(
                        select(FactoryTaskAttempt).where(FactoryTaskAttempt.run_id.in_(run_ids))
                    )
                )
                if run_ids
                else []
            )
            checks = list(
                db_session.scalars(
                    select(FactoryCiRun).where(FactoryCiRun.factory_id.in_(factory_ids))
                )
            )
            tree = {
                fid: int(size or 0)
                for fid, size in db_session.execute(
                    select(FactoryFile.factory_id, func.sum(func.length(FactoryFile.content)))
                    .where(FactoryFile.factory_id.in_(factory_ids))
                    .group_by(FactoryFile.factory_id)
                )
            }

            build_wait = [_seconds(r.created_at, r.started_at) for r in runs]
            build_time = [_seconds(r.started_at, r.finished_at) for r in runs]
            check_wait = [_seconds(c.created_at, c.started_at) for c in checks]
            attempt_time = [_seconds(a.started_at, a.finished_at) for a in attempts]
            patch = [sum(len(v or "") for v in (a.patch or {}).values()) for a in attempts]
            per_run_peak = []
            by_run: dict[uuid.UUID, list] = {}
            for a in attempts:
                if a.finished_at is not None:
                    by_run.setdefault(a.run_id, []).append((a.started_at, a.finished_at))
            for intervals in by_run.values():
                per_run_peak.append(peak_overlap(intervals))
            all_intervals = [i for v in by_run.values() for i in v]
            factory_of = {r.id: r.factory_id for r in runs}
            copy_sizes = [tree.get(factory_of[a.run_id], 0) for a in attempts]

            merged = Counter((a.run_id, a.task_key) for a in attempts if a.status == "merged")
            build_checks = Counter(
                c.run_id for c in checks if c.trigger == CiTrigger.BUILD.value and c.run_id
            )
            run_status = Counter(r.status for r in runs)
            infra = sum(
                1
                for r in runs
                if r.status == "failed"
                and any(
                    w in (r.error or "")
                    for w in ("stopped responding", "crashed", "lease", "worker")
                )
            )
            return {
                "builds": {
                    "count": len(runs),
                    "by_status": dict(run_status),
                    "failure_rate": round(1 - run_status.get("passed", 0) / len(runs), 3)
                    if runs
                    else None,
                    "infrastructure_failures": infra,
                    "retries": sum(1 for r in runs if r.retry_of_id is not None),
                    "queue_latency_seconds": _spread([v for v in build_wait if v is not None]),
                    "duration_seconds": _spread([v for v in build_time if v is not None]),
                    "tokens": sum(r.tokens for r in runs),
                },
                "attempts": {
                    "count": len(attempts),
                    "by_status": dict(Counter(a.status for a in attempts)),
                    "merge_retries": sum(1 for a in attempts if a.status == "retried"),
                    "duration_seconds": _spread([v for v in attempt_time if v is not None]),
                    "peak_parallel_in_one_build": max(per_run_peak, default=0),
                    "peak_parallel_overall": peak_overlap(all_intervals),
                    "copy_bytes": _spread([float(v) for v in copy_sizes]),
                    "patch_bytes": _spread([float(v) for v in patch]),
                    # The memory the attempts' copies took at the busiest moment.
                    "peak_copy_bytes": peak_overlap(all_intervals) * max(copy_sizes, default=0),
                },
                "checks": {
                    "count": len(checks),
                    "by_status": dict(Counter(c.status for c in checks)),
                    "queue_latency_seconds": _spread([v for v in check_wait if v is not None]),
                    "review_tokens": sum(c.tokens or 0 for c in checks),
                },
                "integrity": {
                    "tasks_merged_twice": sum(1 for n in merged.values() if n > 1),
                    "builds_checked_twice": sum(1 for n in build_checks.values() if n > 1),
                    "attempts_left_running": sum(1 for a in attempts if a.status == "running"),
                },
            }
        finally:
            db_session.remove()


def temporal_verdict(report: dict) -> dict:
    """Whether the measurements point at a workflow engine (they rarely should)."""
    builds = report["metrics"]["builds"]
    p95 = builds["queue_latency_seconds"]["p95"] or 0.0
    infra = builds["infrastructure_failures"] / builds["count"] if builds["count"] else 0.0
    integrity = report["metrics"]["integrity"]
    reasons = []
    if p95 > TEMPORAL_QUEUE_P95_SECONDS:
        reasons.append(f"build queue p95 {p95:.1f}s is over {TEMPORAL_QUEUE_P95_SECONDS:.0f}s")
    if infra > TEMPORAL_INFRA_FAILURE_RATE:
        reasons.append(f"{infra:.0%} of builds were lost to workers, over 2%")
    if any(integrity.values()):
        reasons.append("duplicated or orphaned work was found")
    return {
        "warranted": bool(reasons),
        "reasons": reasons,
        "thresholds": {
            "queue_p95_seconds": TEMPORAL_QUEUE_P95_SECONDS,
            "infrastructure_failure_rate": TEMPORAL_INFRA_FAILURE_RATE,
        },
    }


def run_bench(
    app: Flask,
    *,
    builds: int = 4,
    workers: int = 3,
    parallel_tasks: int | None = None,
    model_latency: float = 0.0,
    sandbox_latency: float = 0.0,
    ideas: list[str] | None = None,
    keep: bool = False,
    timeout: float = 900.0,
    progress: Any = None,
) -> dict:
    from ymer.app import settings_for
    from ymer.auth import hash_password
    from ymer.db import db_session
    from ymer.factory.evals import load_ideas
    from ymer.models import AuditEvent, Role, User, Workspace, WorkspaceMember

    settings = settings_for(app)
    saved_parallel = settings.factory_parallel_tasks
    if parallel_tasks is not None:
        settings.factory_parallel_tasks = parallel_tasks
    pool = load_ideas(only=ideas)
    chosen = [pool[i % len(pool)] for i in range(builds)]
    tag = uuid.uuid4().hex[:8]
    with app.app_context():
        user = User(
            email=f"factory-bench-{tag}@bench.invalid",
            password_hash=hash_password(secrets.token_urlsafe(32)),
            display_name="Factory bench",
        )
        db_session.add(user)
        db_session.flush()
        workspace = Workspace(
            name=f"Factory bench {tag}", created_by_id=user.id, factory_monthly_tokens=0
        )
        workspace.members.append(WorkspaceMember(user_id=user.id, role=Role.OWNER))
        db_session.add(workspace)
        db_session.commit()
        user_id, workspace_id = user.id, workspace.id
        db_session.remove()

    started_at = datetime.now(UTC)
    errors: list[str] = []
    stats: Counter = Counter()
    factory_ids: list[uuid.UUID] = []
    wall = None
    try:
        urls = []
        for idea in chosen:
            urls.append(_plan_factory(app, idea, workspace_id, user_id))
            factory_ids.append(uuid.UUID(urls[-1].rsplit("/", 1)[-1]))
            if progress:
                progress(f"Planned {idea.title}")
        with _latency(app, model_latency, sandbox_latency):
            for url in urls:  # queued together, as a busy morning would
                _queue(app, url, user_id)
            done = threading.Event()
            threads = [
                threading.Thread(
                    target=_worker, args=(app, done, errors, stats), name=f"bench-worker-{n}"
                )
                for n in range(workers)
            ]
            clock = time.monotonic()
            for t in threads:
                t.start()
            try:
                while time.monotonic() - clock < timeout:
                    time.sleep(0.2)
                    if _active(app, factory_ids) == 0:
                        break
                else:
                    errors.append(f"Timed out after {timeout:.0f}s with work left.")
            finally:
                done.set()
                for t in threads:
                    t.join(timeout=60)
            wall = round(time.monotonic() - clock, 3)
        metrics = measure(app, factory_ids)
    finally:
        settings.factory_parallel_tasks = saved_parallel
        if not keep:
            with app.app_context():
                db_session.query(AuditEvent).filter(
                    AuditEvent.workspace_id == workspace_id
                ).delete()
                db_session.commit()
                for model, key in ((Workspace, workspace_id), (User, user_id)):
                    row = db_session.get(model, key)
                    if row is not None:
                        db_session.delete(row)
                        db_session.commit()
                db_session.remove()

    report = {
        "version": REPORT_VERSION,
        "started_at": started_at.isoformat(timespec="seconds"),
        "config": {
            "builds": builds,
            "workers": workers,
            "parallel_tasks": parallel_tasks or saved_parallel,
            "workspace_parallel_tasks": settings.factory_workspace_parallel_tasks,
            "model_latency": model_latency,
            "sandbox_latency": sandbox_latency,
            "sandbox": settings.factory_sandbox,
            "model": settings.ai_provider,
            "review": settings.factory_review,
            "ideas": [i.id for i in chosen],
        },
        "wall_seconds": wall,
        "jobs": stats["jobs"],
        "worker_errors": errors,
        "metrics": metrics,
        "workspace_kept": str(workspace_id) if keep else None,
    }
    report["temporal"] = temporal_verdict(report)
    return report


def markdown_report(report: dict) -> str:
    m, cfg = report["metrics"], report["config"]
    b, a, c, i = m["builds"], m["attempts"], m["checks"], m["integrity"]

    def s(d: dict, unit: str = "s") -> str:
        if not d.get("n"):
            return "n/a"
        return f"p50 {d['p50']}{unit}, p95 {d['p95']}{unit}, max {d['max']}{unit}"

    t = report["temporal"]
    lines = [
        "# Factory parallel-build benchmark",
        "",
        f"{cfg['builds']} builds, {cfg['workers']} workers, up to {cfg['parallel_tasks']} "
        f"tasks per build; model {cfg['model']}, sandbox {cfg['sandbox']}; added latency "
        f"{cfg['model_latency']}s per model turn, {cfg['sandbox_latency']}s per command. "
        f"Wall time {report['wall_seconds']}s, {report['jobs']} jobs.",
        "",
        "| | |",
        "|---|---|",
        f"| Builds | {b['count']} ({b['by_status']}), failure rate {b['failure_rate']}, "
        f"{b['retries']} retries |",
        f"| Build queue latency | {s(b['queue_latency_seconds'])} |",
        f"| Build duration | {s(b['duration_seconds'])} |",
        f"| Task attempts | {a['count']} ({a['by_status']}), {a['merge_retries']} merge retries |",
        f"| Attempt duration | {s(a['duration_seconds'])} |",
        f"| Attempts at once | {a['peak_parallel_in_one_build']} in one build, "
        f"{a['peak_parallel_overall']} overall |",
        f"| Attempt copy size | {s(a['copy_bytes'], ' B')}; peak {a['peak_copy_bytes']} B |",
        f"| Attempt patch size | {s(a['patch_bytes'], ' B')} |",
        f"| Check runs | {c['count']} ({c['by_status']}), review tokens {c['review_tokens']} |",
        f"| Checks queue latency | {s(c['queue_latency_seconds'])} |",
        f"| Integrity | {i['tasks_merged_twice']} tasks merged twice, "
        f"{i['builds_checked_twice']} builds checked twice, "
        f"{i['attempts_left_running']} attempts left running |",
        "",
        "Workflow engine (Temporal): "
        + (
            "worth evaluating: " + "; ".join(t["reasons"])
            if t["warranted"]
            else "not warranted by these measurements."
        ),
    ]
    if report["worker_errors"]:
        lines += ["", "Worker errors:", *[f"- {e}" for e in report["worker_errors"]]]
    return "\n".join(lines) + "\n"
