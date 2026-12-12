"""Building a run's tasks side by side, in the order their dependencies allow.

The scheduler works through a run's frozen plan (``ymer.factory.plan``):

- **Ready tasks.** A task is ready when every task it needs is Done. Ready tasks start in
  plan order, up to ``YMER_FACTORY_PARALLEL_TASKS`` at a time for the run, and while the
  workspace has fewer than ``YMER_FACTORY_WORKSPACE_PARALLEL_TASKS`` tasks building
  across all its runs (each run may always have one, so a busy workspace slows builds
  down but never stalls one). The slot is claimed in the same transaction that records
  the attempt, under a lock on the workspace row. Until the app has files of its own (its
  skeleton), one task builds at a time.
- **Isolated attempts.** Each attempt (``FactoryTaskAttempt``) gets its own copy of the
  app's files as they were when it started, and its own agent conversation in a thread.
  Its writes stay in that copy: two tasks never write over each other's files. Its log
  lines carry the task's name.
- **Merging.** When an attempt finishes with passing tests, its changes are merged into
  the app's files (``ymer.factory.merge``). If other tasks changed the files meanwhile,
  the merged files are tested again before anything is saved. A merge that clashes, or
  that fails those tests, starts the task again on the newer files (at most
  ``YMER_FACTORY_MERGE_RETRIES`` times); after that the task stops for a person, with the
  clashing paths recorded on the attempt. Nothing of an attempt reaches the app's files
  until its merge is clean and tested.
- **Failures.** A blocked task (or one out of steps, or in conflict) stops only the tasks
  that need it; the rest carry on, and the run fails at the end, naming what was not
  built and why. A stop, a run budget running out, a lost lease or a crash ends the whole
  run: the other attempts stop at their next step.

All threads share the run's database session (and so its lease fence), behind one lock;
model calls and sandbox commands, the slow parts, run outside it.
"""

import logging
import threading
import uuid
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from flask import current_app, has_app_context
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ymer.factory import build as build_mod
from ymer.factory.build import (
    DONE,
    IN_PROGRESS,
    TO_DO,
    RunFailed,
    RunStopped,
    TaskCancelled,
    TaskEnd,
    Workbench,
    log_event,
    set_task_status,
    task_message,
    work_on_task,
)
from ymer.factory.lease import LeaseLost
from ymer.factory.merge import diff, merge, tree_digest
from ymer.factory.plan import Dag, load
from ymer.factory.runtime.protocol import ToolCall, ToolResult
from ymer.factory.side_effects import ReconcileRequired
from ymer.models import (
    ACTIVE_RUN_STATUSES,
    AttemptStatus,
    FactoryPlanTask,
    FactoryProject,
    FactoryRun,
    FactoryTaskAttempt,
    Page,
    Workspace,
)

log = logging.getLogger(__name__)

# How often the scheduler looks again for a free workspace slot while it waits.
SLOT_POLL_SECONDS = 2.0
LABEL_CHARS = 40


def now() -> datetime:
    return datetime.now(UTC)


def _short(title: str) -> str:
    return title if len(title) <= LABEL_CHARS else title[: LABEL_CHARS - 1] + "…"


@dataclass
class Attempt:
    key: int
    number: int
    row: FactoryTaskAttempt
    base: dict[str, str]
    bench: Workbench
    alongside: list[str] = field(default_factory=list)


class Scheduler:
    def __init__(
        self,
        session: Session,
        run: FactoryRun,
        project: FactoryProject | None,
        bench: Workbench,
        plan_id: uuid.UUID,
        settings: Any,
    ) -> None:
        self.session = session
        self.run = run
        self.project = project
        self.bench = bench  # the app's files, as saved
        self.plan_id = plan_id
        self.settings = settings
        self.lock = threading.RLock()
        # Shared with the run's heartbeat (a stop, the time limit) and every attempt's
        # workbench, so setting it also kills the sandbox commands running then.
        self.cancel = bench.cancel if bench.cancel is not None else threading.Event()
        bench.cancel = self.cancel
        self.local = threading.local()
        self.parallel = max(1, int(getattr(settings, "factory_parallel_tasks", 1)))
        self.workspace_parallel = max(
            1, int(getattr(settings, "factory_workspace_parallel_tasks", self.parallel))
        )
        self.merge_retries = max(0, int(getattr(settings, "factory_merge_retries", 1)))
        self.dag: Dag = load(session, plan_id)
        self.tasks = self.dag.tasks
        self.done: set[int] = {t["key"] for t in self.tasks if t["status"] == DONE}
        self.blocked: dict[int, str] = {}
        self.tries: dict[int, int] = {}
        self.notes: list[str] = []
        self.started_rows: set[str] = set()
        self.simulated = False
        self.workspace_id = self._workspace_id()
        self.starter = set(bench.stack.design_files())
        self.errors: list[BaseException] = []

    # --- shared state -----------------------------------------------------------------

    def guard(self) -> threading.RLock:
        return self.lock

    def log(self, kind: str, title: str, detail: str | None = None) -> None:
        bench = getattr(self.local, "bench", None)
        if bench is not None and bench.label:
            title = f"{bench.label} · {title}"
        with self.lock:
            log_event(
                self.session,
                self.run,
                kind,
                title,
                detail,
                task_key=bench.task_key if bench is not None else None,
                attempt_id=bench.attempt_id if bench is not None else None,
            )

    def current_task(self) -> int | None:
        """The plan task the calling thread builds (None outside a task)."""
        bench = getattr(self.local, "bench", None)
        return bench.task_key if bench is not None else None

    def dispatch(self, call: ToolCall) -> ToolResult:
        """The built-in tools' handler: the workbench of the task this thread builds."""
        bench = getattr(self.local, "bench", None) or self.bench
        return bench.call(call)

    def _workspace_id(self) -> uuid.UUID | None:
        return self.session.scalar(select(Page.workspace_id).where(Page.id == self.run.factory_id))

    def describe(self) -> str:
        if self.parallel == 1:
            return "Tasks are built one at a time."
        return f"Up to {self.parallel} independent tasks are built at the same time."

    def _tasks_page(self) -> uuid.UUID | None:
        return self.project.tasks_page_id if self.project is not None else None

    # --- the loop ---------------------------------------------------------------------

    def execute(self, chat: Any, toolbox: Any, context: str) -> None:
        self.chat, self.toolbox, self.context = chat, toolbox, context
        self.meter = self._meter(chat)
        app = current_app._get_current_object() if has_app_context() else None
        running: dict[Future, Attempt] = {}
        with ThreadPoolExecutor(
            max_workers=self.parallel, thread_name_prefix=f"factory-{self.run.id.hex[:8]}"
        ) as pool:
            try:
                while not self.cancel.is_set():
                    started = self._start_ready(running)
                    if self._limit() == 1 and not running and started:
                        # One at a time (the skeleton, or YMER_FACTORY_PARALLEL_TASKS=1):
                        # built right here, as builds always were, without a thread.
                        self._finish(started[0], self._inline(started[0]))
                        continue
                    for attempt in started:
                        running[pool.submit(self._work, app, attempt)] = attempt
                    if not running:
                        break
                    finished, _ = wait(
                        list(running), timeout=SLOT_POLL_SECONDS, return_when=FIRST_COMPLETED
                    )
                    for future in sorted(finished, key=lambda f: running[f].key):
                        self._finish(running.pop(future), future)
            except BaseException as exc:  # noqa: BLE001 - recorded, raised again below
                self.errors.append(exc)
                self.cancel.set()
            finally:
                if running:
                    self.cancel.set()
                    for future in list(running):
                        attempt = running.pop(future)
                        try:
                            future.result()
                        except BaseException as exc:  # noqa: BLE001
                            if not isinstance(exc, TaskCancelled):
                                self.errors.append(exc)
                        self._end_attempt(attempt, AttemptStatus.STOPPED)
        if self.cancel.is_set() and not self.errors:
            # Cancelled from outside (a stop, the time limit) while every task was between
            # steps: say why the run ends.
            with self.lock:
                build_mod.check_limits(self.session, self.run, self.bench.budgets)
        self._raise_first_error()
        if self.blocked:
            raise RunFailed(self._blocked_message())
        if any(t["key"] not in self.done for t in self.tasks):
            raise RunFailed("The remaining tasks depend on tasks that are not done.")

    def _raise_first_error(self) -> None:
        if not self.errors:
            return
        # A lost lease wins: nothing more may be written. Then a stop, then the rest.
        for kind in (LeaseLost, RunStopped, ReconcileRequired):
            for exc in self.errors:
                if isinstance(exc, kind):
                    raise exc
        raise self.errors[0]

    def _ready(self, running: dict[Future, Attempt]) -> list[int]:
        busy = {a.key for a in running.values()}
        return [
            t["key"]
            for t in self.tasks
            if t["key"] not in self.done
            and t["key"] not in self.blocked
            and t["key"] not in busy
            and all(n in self.done for n in self.dag.needs.get(t["key"], []))
        ]

    def _limit(self) -> int:
        own = set(self.bench.files) - self.starter
        # No skeleton yet: tasks started together would each lay one out, and clash.
        return self.parallel if own else 1

    def _start_ready(self, running: dict[Future, Attempt]) -> list[Attempt]:
        started: list[Attempt] = []
        for key in self._ready(running):
            if len(running) + len(started) >= self._limit():
                break
            attempt = self._claim(key, first=not running and not started)
            if attempt is None:
                break  # the workspace is busy: look again when something finishes
            started.append(attempt)
        names = [_short(self.tasks[a.key]["title"]) for a in [*running.values(), *started]]
        for attempt in started:
            mine = _short(self.tasks[attempt.key]["title"])
            attempt.alongside = [n for n in names if n != mine]
        return started

    def _claim(self, key: int, *, first: bool) -> Attempt | None:
        """Record an attempt at ``key`` if a workspace slot is free (or this run has
        none running), in one transaction under a lock on the workspace row."""
        task = self.tasks[key]
        with self.lock:
            if self.workspace_id is not None:
                self.session.execute(
                    select(Workspace.id).where(Workspace.id == self.workspace_id).with_for_update()
                )
                if not first:
                    busy = self.session.scalar(
                        select(func.count())
                        .select_from(FactoryTaskAttempt)
                        .join(FactoryRun, FactoryRun.id == FactoryTaskAttempt.run_id)
                        .where(
                            FactoryTaskAttempt.workspace_id == self.workspace_id,
                            FactoryTaskAttempt.status == AttemptStatus.RUNNING.value,
                            FactoryRun.status.in_(ACTIVE_RUN_STATUSES),
                        )
                    )
                    if busy >= self.workspace_parallel:
                        self.session.commit()
                        return None
            number = self.tries.get(key, 0) + 1
            self.tries[key] = number
            base = dict(self.bench.files)
            start = dict(base)
            carried = self._earlier_work(task, base) if number == 1 else {}
            for path, content in carried.items():
                if content is None:
                    start.pop(path, None)
                else:
                    start[path] = content
            row = FactoryTaskAttempt(
                id=uuid.uuid4(),
                run_id=self.run.id,
                workspace_id=self.workspace_id,
                plan_id=self.plan_id,
                task_key=key,
                number=number,
                status=AttemptStatus.RUNNING.value,
                base_digest=tree_digest(base),
                started_at=now(),  # the claim itself, not the transaction's start
            )
            self.session.add(row)
            if task.get("row_id"):
                set_task_status(self.session, self._tasks_page(), task["row_id"], IN_PROGRESS)
                self.started_rows.add(task["row_id"])
            label = _short(task["title"]) if self.parallel > 1 else None
            bench = Workbench(
                self.session,
                self.run,
                self.bench.sandbox,
                self.bench.budgets,
                files=start,
                guard=self.guard,
                label=label,
                stack=self.bench.stack,
            )
            bench.workspace_tools = self.bench.workspace_tools
            bench.cancel = self.cancel
            bench.task_key, bench.attempt_id = key, row.id
            self.session.flush()  # the attempt exists before its log lines point at it
            title = task["title"] if number == 1 else f"{task['title']} (try {number})"
            log_event(
                self.session,
                self.run,
                "task",
                title,
                task.get("detail") or None,
                task_key=key,
                attempt_id=row.id,
            )
            if carried:
                log_event(
                    self.session,
                    self.run,
                    "file",
                    f"{_short(task['title'])} · Picked up {len(carried)} file(s) from an "
                    "unfinished earlier try",
                    "\n".join(sorted(carried)),
                    task_key=key,
                    attempt_id=row.id,
                )
            return Attempt(key=key, number=number, row=row, base=base, bench=bench)

    def _earlier_work(self, task: dict, base: dict[str, str]) -> dict[str, str | None]:
        """What the last unfinished try at this task (in an earlier build of this factory)
        changed, for the paths the app's files still hold as that try found them."""
        earlier = self.session.scalars(
            select(FactoryTaskAttempt)
            .join(FactoryRun, FactoryRun.id == FactoryTaskAttempt.run_id)
            .join(
                FactoryPlanTask,
                (FactoryPlanTask.plan_id == FactoryTaskAttempt.plan_id)
                & (FactoryPlanTask.key == FactoryTaskAttempt.task_key),
            )
            .where(
                FactoryRun.factory_id == self.run.factory_id,
                FactoryRun.id != self.run.id,
                FactoryPlanTask.title == task["title"],
                FactoryTaskAttempt.finished_at.is_not(None),
            )
            .order_by(FactoryTaskAttempt.finished_at.desc())
            .limit(1)
        ).first()
        if (
            earlier is None
            or earlier.status not in (AttemptStatus.BLOCKED.value, AttemptStatus.STOPPED.value)
            or not earlier.patch
        ):
            return {}
        before = earlier.before or {}
        return {
            path: content
            for path, content in earlier.patch.items()
            if path in before and base.get(path) == before[path]
        }

    # --- one task, in its own thread -------------------------------------------------

    def _inline(self, attempt: Attempt) -> Future:
        done: Future = Future()
        try:
            done.set_result(self._work_on(attempt))
        except BaseException as exc:  # noqa: BLE001 - handed to _finish like a thread's
            done.set_exception(exc)
        return done

    def _work(self, app: Any, attempt: Attempt) -> TaskEnd:
        if app is not None:
            with app.app_context():
                return self._work_on(attempt)
        return self._work_on(attempt)

    def _meter(self, chat: Any) -> Any:
        """Reserves and records every model call of this run (ymer.factory.usage)."""
        from ymer.factory.usage import Meter
        from ymer.models import Page

        page = self.session.get(Page, self.run.factory_id)
        if page is None:
            return None
        run = self.run
        return Meter(
            self.session,
            self.settings,
            page.workspace_id,
            chat,
            "build",
            factory_id=run.factory_id,
            run_id=run.id,
            run_cap=self.bench.budgets.max_tokens,
            spent=lambda: run.tokens,
        )

    def _work_on(self, attempt: Attempt) -> TaskEnd:
        self.local.bench = attempt.bench
        try:
            task = self.tasks[attempt.key]
            with self.lock:
                view = [
                    dict(t, status=DONE if t["key"] in self.done else TO_DO) for t in self.tasks
                ]
                notes = list(self.notes)
            first = task_message(
                view,
                view[attempt.key],
                notes,
                len(attempt.base),
                attempt.alongside,
            )
            if attempt.number > 1:
                first += (
                    "\n\nAn earlier try at this task could not be merged with the work other "
                    "tasks finished meanwhile. The files now include their work: build on it."
                )
            agent = build_mod.start_session(
                self.chat,
                context=self.context,
                first=first,
                script={
                    "task": task,
                    "stack": attempt.bench.stack.key,
                    "stack_pack": attempt.bench.stack.pin,
                    "app": self.run.context.get("app"),
                    "setup": not (set(attempt.base) - self.starter)
                    or any(w in task["title"].casefold() for w in ("skeleton", "set up", "setup")),
                },
                tools=self.toolbox.definitions(),
                validate=self.toolbox.validate,
            )
            attempt.bench.tests_passed = False
            return work_on_task(
                self.session,
                self.run,
                attempt.bench,
                agent,
                task,
                attempt.bench.budgets,
                guard=self.guard,
                cancelled=self.cancel.is_set,
                call_tool=self._call_tool,
                meter=getattr(self, "meter", None),
            )
        finally:
            self.local.bench = None

    def _call_tool(self, call: ToolCall) -> ToolResult:
        tool = self.toolbox.tools.get(call.name)
        if tool is not None and tool.source == "builtin":
            # The workbench locks its own database work; commands run unlocked.
            return self.toolbox.call(call)
        with self.lock:  # skills and connectors log and check the lease on the session
            if self.cancel.is_set():
                raise TaskCancelled
            try:
                return self.toolbox.call(call)
            except ReconcileRequired:
                self.cancel.set()
                raise

    # --- finishing an attempt ---------------------------------------------------------

    def _finish(self, attempt: Attempt, future: Future) -> None:
        try:
            end: TaskEnd = future.result()
        except TaskCancelled:
            self._end_attempt(attempt, AttemptStatus.STOPPED)
            return
        except BaseException as exc:  # noqa: BLE001 - ends the run (stop, budget, lease)
            self.errors.append(exc)
            self.cancel.set()
            self._end_attempt(attempt, AttemptStatus.STOPPED)
            return
        self.simulated = self.simulated or attempt.bench.simulated
        task = self.tasks[attempt.key]
        if not end.done:
            self._block(attempt, AttemptStatus.BLOCKED, end.summary, end.summary)
            return
        patch = diff(attempt.base, attempt.bench.files)
        merged = merge(attempt.base, self.bench.files, patch)
        problem, conflicts = None, list(merged.conflicts)
        if conflicts:
            problem = "Its changes clash with other tasks' changes in " + ", ".join(conflicts)
        elif merged.combined:
            ok, output = self.bench._exec(self.bench.stack.sandbox_test, merged.files)
            with self.lock:
                log_event(
                    self.session,
                    self.run,
                    "tests",
                    f"{_short(task['title'])} · "
                    + ("Tests passed after merging" if ok else "Tests failed after merging"),
                    output,
                )
            if not ok:
                problem = "The tests failed once its changes were merged with other tasks'"
                conflicts = ["(tests after merging)"]
        if problem is not None:
            if attempt.number <= self.merge_retries:
                self._end_attempt(
                    attempt,
                    AttemptStatus.RETRIED,
                    patch=patch,
                    conflicts=conflicts,
                    summary=problem,
                )
                self.log_plain(
                    "conflict",
                    f"Trying again: {task['title']}",
                    f"{problem}. The task starts again from the newer files.",
                )
                return  # still pending: it is ready again on the next pass
            self._block(
                attempt,
                AttemptStatus.CONFLICT,
                f"{problem}. A person needs to resolve it.",
                end.summary,
                patch=patch,
                conflicts=conflicts,
            )
            return
        with self.lock:
            for path, content in merged.changed.items():
                if content is None:
                    self.bench._remove(path)
                else:
                    self.bench._save(path, content)
            self.bench.files = dict(merged.files)
            self.done.add(attempt.key)
            self.notes.append(f"{task['title']}: {end.summary}")
            self.run.tasks_done += 1
            if task.get("row_id"):
                set_task_status(self.session, self._tasks_page(), task["row_id"], DONE)
            self._end_attempt(
                attempt,
                AttemptStatus.MERGED,
                patch=patch,
                summary=end.summary,
                result=tree_digest(attempt.bench.files),
                commit=False,
            )
            ids = {"task_key": attempt.key, "attempt_id": attempt.row.id}
            if merged.changed:
                log_event(
                    self.session,
                    self.run,
                    "file",
                    f"Merged {len(merged.changed)} file(s) from {_short(task['title'])}",
                    "\n".join(sorted(merged.changed)),
                    **ids,
                )
            log_event(self.session, self.run, "done", f"Done: {task['title']}", end.summary, **ids)
            self._checkpoint()

    def _checkpoint(self) -> None:
        """Record how far the run got (after a task is merged and saved): which plan
        tasks are done, the digest of the app's files, and the last log line. A retry
        starts from here (``build._resume_note``), and the files say whether anything
        changed since."""
        seq = self.session.scalar(select(FactoryRun.event_seq).where(FactoryRun.id == self.run.id))
        self.run.checkpoint = {
            "tasks": sorted(self.done),
            "files": tree_digest(self.bench.files),
            "event_seq": seq,
            "at": now().isoformat(),
        }
        self.session.commit()

    def log_plain(self, kind: str, title: str, detail: str | None = None) -> None:
        with self.lock:
            log_event(self.session, self.run, kind, title, detail)

    def _block(
        self,
        attempt: Attempt,
        status: AttemptStatus,
        reason: str,
        summary: str,
        *,
        patch: dict | None = None,
        conflicts: list[str] | None = None,
    ) -> None:
        task = self.tasks[attempt.key]
        self.blocked[attempt.key] = reason
        waiting = [self.tasks[k]["title"] for k in self.dag.descendants(attempt.key)]
        with self.lock:
            if task.get("row_id"):
                set_task_status(self.session, self._tasks_page(), task["row_id"], TO_DO)
            self._end_attempt(
                attempt, status, patch=patch, conflicts=conflicts, summary=reason, commit=False
            )
            detail = summary if status is AttemptStatus.BLOCKED else reason
            if waiting:
                detail += "\n\nNot started, because they need it: " + "; ".join(waiting)
            log_event(
                self.session,
                self.run,
                "blocked",
                f"Blocked: {task['title']}",
                detail,
                task_key=attempt.key,
                attempt_id=attempt.row.id,
            )

    def _end_attempt(
        self,
        attempt: Attempt,
        status: AttemptStatus,
        *,
        patch: dict | None = None,
        conflicts: list[str] | None = None,
        summary: str | None = None,
        result: str | None = None,
        commit: bool = True,
    ) -> None:
        if patch is None:
            patch = diff(attempt.base, attempt.bench.files)
        with self.lock:
            row = attempt.row
            try:
                row.status = status.value
                row.patch = patch or None
                row.before = {p: attempt.base.get(p) for p in patch} or None
                row.conflicts = conflicts or None
                row.summary = summary
                row.result_digest = result
                row.steps, row.tokens = attempt.bench.steps, attempt.bench.tokens
                row.finished_at = now()
                if commit:
                    self.session.commit()
            except LeaseLost as exc:
                self.errors.append(exc)
                self.cancel.set()
            except Exception:  # noqa: BLE001 - the session is broken; the run is ending
                log.warning("Could not record the end of attempt %s", row.id, exc_info=True)

    def _blocked_message(self) -> str:
        items = sorted(self.blocked.items())
        waiting = {
            d for k, _ in items for d in self.dag.descendants(k) if d not in self.done
        } - set(self.blocked)
        if len(items) == 1:
            key, reason = items[0]
            message = f"Stopped at “{self.tasks[key]['title']}”: {reason}"
        else:
            listed = "; ".join(f"“{self.tasks[k]['title']}”: {r}" for k, r in items)
            message = f"{len(items)} tasks could not be finished. {listed}"
        if waiting:
            message += f" ({len(waiting)} task(s) that need it were not started.)"
        return message

    # --- after the run ----------------------------------------------------------------

    def settle(self) -> None:
        """After the run ends (the session rolled back): put tasks it left In progress back
        to To do, and mark attempts still running as stopped."""
        page = self._tasks_page()
        done_rows = {self.tasks[k].get("row_id") for k in self.done}
        if page is not None:
            for row_id in self.started_rows - done_rows:
                set_task_status(self.session, page, row_id, TO_DO)
        for row in self.session.scalars(
            select(FactoryTaskAttempt).where(
                FactoryTaskAttempt.run_id == self.run.id,
                FactoryTaskAttempt.status == AttemptStatus.RUNNING.value,
            )
        ):
            row.status = AttemptStatus.STOPPED.value
            row.finished_at = now()
