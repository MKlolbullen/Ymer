"""Build runs: agents work through the Tasks database, several independent tasks at once.

A run is queued by an editor (``queue_run``), which captures what the build works from
with that editor's access: the stack, the approved brief and architecture text, and the
tasks, frozen as a numbered plan with their dependencies (``ymer.factory.plan``). A
worker (``flask factory-worker``, or a thread with ``YMER_FACTORY_RUN_INLINE``) then
executes it (``execute_run``), and ``ymer.factory.scheduler`` drives the tasks:

1. every task that is not Done and whose dependencies are Done is ready; up to
   ``YMER_FACTORY_PARALLEL_TASKS`` of them are built at the same time, each in its own
   copy of the app's files;
2. each gets a fresh agent conversation, which runs its tool calls (files are written to
   the task's copy; commands run in the sandbox) until it calls ``finish_task``;
3. a finished task's changes are merged into the app's files (``ymer.factory.merge``),
   tested again if other tasks changed the files meanwhile, saved, and the task is marked
   Done; its summary goes into later tasks' notes.

Tasks already Done are skipped, so after change requests are planned (stage F5) a build
works only on the new tasks, starting from the files the last build left.

A task that is blocked, out of steps or in conflict stops only the tasks that need it;
the others carry on and the run fails at the end. A budget running out (its own, or what
was left of the workspace's monthly budget when it started), or someone pressing Stop
(checked between steps), ends the whole run. Every step is committed and logged as a
``FactoryRunEvent``, so the page can follow along while the run works.
"""

import logging
import uuid
from collections.abc import Callable
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session, scoped_session
from werkzeug.exceptions import HTTPException

from ymer.ai.providers import AiError, ChatProvider
from ymer.config import Settings
from ymer.databases import properties_of
from ymer.factory.agent import (  # noqa: F401 - start_session: the scheduler calls it here
    AgentSession,
    ToolCall,
    ToolResult,
    start_session,
)
from ymer.factory.lease import (
    DEFAULT_LEASE_SECONDS,
    LeaseLost,
    executing_here,
    held_here,
    holding,
    take_lease,
)
from ymer.factory.packs import Pack, PackError, catalog, for_project, get_pack
from ymer.factory.plan import PlanError, freeze, freeze_run
from ymer.factory.runtime.protocol import Outcome
from ymer.factory.runtime.run_tools import RunTools
from ymer.factory.sandbox import Sandbox, SandboxError, clip
from ymer.factory.sandbox.docker import safe_path
from ymer.lineage import record_passed_run
from ymer.models import (
    ChangeStatus,
    DatabaseProperty,
    DatabaseRow,
    FactoryChange,
    FactoryFile,
    FactoryProject,
    FactoryRun,
    FactoryRunEvent,
    FactoryStage,
    PropertyType,
    RunStatus,
)
from ymer.proposals import propose_factory_document

log = logging.getLogger(__name__)

MAX_FILE_CHARS = 200_000
MAX_FILES = 300
MAX_CONTEXT_CHARS = 60_000
DONE, IN_PROGRESS, TO_DO = "Done", "In progress", "To do"


def now() -> datetime:
    return datetime.now(UTC)


# --- the Tasks database ----------------------------------------------------------------


def _props(session: Session, tasks_page_id: uuid.UUID) -> dict[str, DatabaseProperty]:
    return {p.name: p for p in properties_of(session, tasks_page_id)}


def _option_name(prop: DatabaseProperty | None, value: Any) -> str:
    if prop is None or value is None:
        return ""
    for option in prop.config.get("options", []):
        if option["id"] == value:
            return option["name"]
    return ""


def split_depends(value: str, titles: list[str]) -> list[str]:
    """Split a "Depends on" cell ("A; B") into task titles.

    Titles are joined with "; ", so a title that itself contains ";" can't be found by a
    plain split. Known titles are matched first (longest first, ignoring case) at each
    position; anything else falls back to the text up to the next ";".
    """
    known = sorted({t.casefold(): t for t in titles}.values(), key=len, reverse=True)
    out: list[str] = []
    rest = value.strip()
    while rest:
        folded = rest.casefold()
        match = next(
            (
                t
                for t in known
                if folded.startswith(t.casefold())
                and (len(rest) == len(t) or rest[len(t) :].lstrip().startswith(";"))
            ),
            None,
        )
        if match is not None:
            out.append(match)
            rest = rest[len(match) :]
        else:
            part, _, _ = rest.partition(";")
            if part.strip():
                out.append(part.strip())
            rest = rest[len(part) :]
        rest = rest.lstrip().removeprefix(";").lstrip()
    return out


def read_tasks(session: Session, tasks_page_id: uuid.UUID) -> list[dict]:
    """The rows of the Tasks database, in order, as plain dicts."""
    props = _props(session, tasks_page_id)
    title = next((p for p in props.values() if p.type is PropertyType.TITLE), None)
    rows = session.scalars(
        select(DatabaseRow)
        .where(DatabaseRow.database_id == tasks_page_id)
        .order_by(DatabaseRow.position)
    ).all()

    def text(row: DatabaseRow, name: str) -> str:
        prop = props.get(name)
        if prop is None:
            return ""
        value = row.values.get(str(prop.id))
        if prop.type is PropertyType.SELECT:
            return _option_name(prop, value)
        return str(value or "")

    named = [
        (row, str(row.values.get(str(title.id)) or "").strip() if title else "") for row in rows
    ]
    titles = [name for _, name in named if name]
    tasks = []
    for row, name in named:
        if not name:
            continue
        depends = text(row, "Depends on")
        tasks.append(
            {
                "row_id": str(row.id),
                "title": name,
                "status": text(row, "Status") or TO_DO,
                "component": text(row, "Component"),
                "priority": text(row, "Priority"),
                "size": text(row, "Size"),
                "detail": text(row, "Detail"),
                "depends_on": split_depends(depends, titles),
            }
        )
    return tasks


def set_task_status(
    session: Session, tasks_page_id: uuid.UUID | None, row_id: str, status: str
) -> None:
    """Move a task's Status select; quietly does nothing if the row or option is gone."""
    if tasks_page_id is None:
        return
    prop = _props(session, tasks_page_id).get("Status")
    row = session.get(DatabaseRow, uuid.UUID(row_id))
    if prop is None or row is None or row.database_id != tasks_page_id:
        return
    option = next((o for o in prop.config.get("options", []) if o["name"] == status), None)
    if option is None:
        return
    row.values = {**row.values, str(prop.id): option["id"]}


# --- queueing ---------------------------------------------------------------------------


def queue_run(
    session: Session,
    project: FactoryProject,
    *,
    title: str,
    brief_text: str,
    architecture_text: str,
    user_id: uuid.UUID,
) -> FactoryRun:
    tasks = read_tasks(session, project.tasks_page_id) if project.tasks_page_id else []
    stack = project.stack or "flask-react"
    if not project.stack_pack or project.stack_pack.get("key") != stack:
        # Factories planned before stack packs pin the newest pack on their first build.
        project.stack_pack = get_pack(stack).pin
    pack = for_project(project)  # PackError when the pinned pack is gone or changed
    run = FactoryRun(
        factory_id=project.page_id,
        status=RunStatus.QUEUED.value,
        started_by_id=user_id,
        context={
            "app": title,
            "stack": pack.key,
            "stack_pack": pack.pin,
            "brief": brief_text[:MAX_CONTEXT_CHARS],
            "architecture": architecture_text[:MAX_CONTEXT_CHARS],
            "tasks": tasks,
        },
        tasks_total=len(tasks),
        tasks_done=sum(t["status"] == DONE for t in tasks),
    )
    # Refuses a plan with a missing dependency or a cycle (PlanError) before it queues.
    run.plan_id = freeze(session, project.page_id, tasks, user_id).id
    session.add(run)
    session.flush()
    return run


def claim_next_run(
    session: Session, lease_seconds: int = DEFAULT_LEASE_SECONDS
) -> uuid.UUID | None:
    """Take the oldest queued run, with a lease on it (safe with several workers)."""
    run = session.scalars(
        select(FactoryRun)
        .where(FactoryRun.status == RunStatus.QUEUED.value)
        .order_by(FactoryRun.created_at)
        .limit(1)
        .with_for_update(skip_locked=True)
    ).first()
    if run is None:
        session.rollback()
        return None
    run.status = RunStatus.RUNNING.value
    run.started_at = now()
    take_lease(run, lease_seconds)
    session.commit()
    return run.id


# --- running ----------------------------------------------------------------------------


class RunStopped(Exception):
    outcome = Outcome.STOPPED


class RunFailed(Exception):
    def __init__(self, message: str, outcome: Outcome = Outcome.ERROR) -> None:
        super().__init__(message)
        self.outcome = outcome


class TaskCancelled(Exception):
    """Another task of the run ended the run (a stop, a budget, a lost lease, a crash),
    so this task stops at its next step."""


@dataclass
class TaskEnd:
    """How one task's conversation ended (when the run itself goes on to decide)."""

    outcome: Outcome
    summary: str

    @property
    def done(self) -> bool:
        return self.outcome is Outcome.DONE


@dataclass
class Budgets:
    max_steps: int
    task_steps: int
    max_tokens: int
    command_timeout: int
    # The token cap is what was left of the workspace's monthly budget, not the run's own.
    workspace_capped: bool = False


Guard = Callable[[], AbstractContextManager[Any]]


class Workbench:
    """The tools, bound to one run: files, and commands in the sandbox.

    The run's own workbench holds the app's files as saved (``persist``: every write
    goes to the database). A task attempt gets a workbench of its own over a copy of
    those files (``files``, not persisted): its writes stay in that copy until the
    scheduler merges them. ``guard`` serialises database work when several tasks run
    at once (they share one session); ``label`` names the task in the run's log.
    """

    def __init__(
        self,
        session: Session,
        run: FactoryRun,
        sandbox: Sandbox,
        budgets: Budgets,
        *,
        files: dict[str, str] | None = None,
        guard: Guard | None = None,
        label: str | None = None,
        stack: Pack | None = None,
    ):
        self.session = session
        self.run = run
        self.sandbox = sandbox
        self.budgets = budgets
        self.stack = stack or catalog().resolve(
            run.context.get("stack_pack"), run.context.get("stack")
        )
        self.persist = files is None
        self.files: dict[str, str] = (
            dict(files)
            if files is not None
            else {
                f.path: f.content
                for f in session.scalars(
                    select(FactoryFile).where(FactoryFile.factory_id == run.factory_id)
                )
            }
        )
        self.guard: Guard = guard or nullcontext
        self.label = label
        self.tests_passed = False
        self.simulated = False
        self.workspace_tools = False
        # What this workbench's agent used (one task attempt's share of the run's).
        self.steps = 0
        self.tokens = 0

    def _event(self, kind: str, title: str, detail: str | None = None) -> None:
        if self.label:
            title = f"{self.label} · {title}"
        with self.guard():
            log_event(self.session, self.run, kind, title, detail)

    def _save(self, path: str, content: str) -> None:
        self.files[path] = content
        if not self.persist:
            return
        row = self.session.get(FactoryFile, (self.run.factory_id, path))
        if row is None:
            self.session.add(
                FactoryFile(
                    factory_id=self.run.factory_id, path=path, content=content, run_id=self.run.id
                )
            )
        else:
            row.content, row.run_id = content, self.run.id

    def _remove(self, path: str) -> None:
        self.files.pop(path, None)
        if not self.persist:
            return
        row = self.session.get(FactoryFile, (self.run.factory_id, path))
        if row is not None:
            self.session.delete(row)

    def add_design_system(self) -> list[str]:
        """Add the pack's starter design system to an app that does not have it yet (the
        first build of a stack with a designed UI). Files the app already has are kept:
        the build may have tuned the palette to the product."""
        added = []
        for path, content in self.stack.design_files().items():
            if path not in self.files:
                self._save(path, content)
                added.append(path)
        return added

    def _exec(self, command: str, files: dict[str, str] | None = None) -> tuple[bool, str]:
        result = self.sandbox.run(
            dict(self.files if files is None else files),
            command,
            image=self.stack.image,
            timeout=self.budgets.command_timeout,
        )
        self.simulated = self.simulated or result.simulated
        status = "timed out" if result.timed_out else f"exit code {result.exit_code}"
        return result.ok, f"({status})\n{clip(result.output)}"

    def call(self, call: ToolCall) -> ToolResult:
        if call.error:
            return ToolResult(call.id, call.error, is_error=True)
        data = call.input
        try:
            match call.name:
                case "propose_document":
                    if not self.workspace_tools:
                        return ToolResult(call.id, "Workspace proposals are disabled.", True)
                    try:
                        with self.guard(), self.session.begin_nested():
                            proposal = propose_factory_document(
                                self.session, self.run, call.id, data
                            )
                    except (HTTPException, ValidationError):
                        return ToolResult(call.id, "Proposal was invalid or not permitted.", True)
                    # The normal fenced worker commit includes proposal and audit atomically.
                    return ToolResult(call.id, f"Proposal {proposal.id} is awaiting human review.")
                case "list_files":
                    listing = "\n".join(
                        f"{p} ({len(c)} chars)" for p, c in sorted(self.files.items())
                    )
                    return ToolResult(call.id, listing or "No files yet.")
                case "read_file":
                    path = str(safe_path(data["path"]))
                    if path not in self.files:
                        return ToolResult(call.id, f"No file {path}.", is_error=True)
                    return ToolResult(call.id, self.files[path])
                case "write_file":
                    path = str(safe_path(data["path"]))
                    if len(path) > 300:
                        return ToolResult(call.id, "That path is too long.", is_error=True)
                    if len(data["content"]) > MAX_FILE_CHARS:
                        return ToolResult(
                            call.id, f"Files can be at most {MAX_FILE_CHARS} characters.", True
                        )
                    if path not in self.files and len(self.files) >= MAX_FILES:
                        return ToolResult(call.id, f"The app can have {MAX_FILES} files.", True)
                    new = path not in self.files
                    with self.guard():
                        self._save(path, data["content"])
                    self.tests_passed = False
                    self._event("file", f"{'Created' if new else 'Updated'} {path}")
                    return ToolResult(call.id, f"Saved {path}.")
                case "delete_file":
                    path = str(safe_path(data["path"]))
                    if path not in self.files:
                        return ToolResult(call.id, f"No file {path}.", is_error=True)
                    with self.guard():
                        self._remove(path)
                    self.tests_passed = False
                    self._event("file", f"Deleted {path}")
                    return ToolResult(call.id, f"Deleted {path}.")
                case "run_tests":
                    ok, output = self._exec(self.stack.sandbox_test)
                    self.tests_passed = ok
                    title = "Tests passed" if ok else "Tests failed"
                    self._event("tests", title, output)
                    return ToolResult(call.id, f"{title} {output}")
                case "run_command":
                    command = data["command"].strip()
                    if not command:
                        return ToolResult(call.id, "The command is empty.", is_error=True)
                    ok, output = self._exec(command)
                    self._event("command", f"$ {command[:200]}", output)
                    return ToolResult(call.id, output)
        except ValueError as exc:
            return ToolResult(call.id, str(exc), is_error=True)
        return ToolResult(call.id, f"Unknown tool {call.name}.", is_error=True)


def log_event(
    session: Session, run: FactoryRun, kind: str, title: str, detail: str | None = None
) -> None:
    seq = (
        session.scalar(
            select(func.max(FactoryRunEvent.seq)).where(FactoryRunEvent.run_id == run.id)
        )
        or 0
    )
    session.add(
        FactoryRunEvent(run_id=run.id, seq=seq + 1, kind=kind, title=title[:500], detail=detail)
    )
    session.commit()


def _stop_requested(session: Session, run: FactoryRun) -> bool:
    status = session.scalar(select(FactoryRun.status).where(FactoryRun.id == run.id))
    return status == RunStatus.STOPPING.value


def run_context(ctx: dict, stack: Pack | None = None) -> str:
    """``stack`` is the run's resolved pack; without it, the pin in ``ctx`` is resolved."""
    stack = stack or catalog().resolve(ctx.get("stack_pack"), ctx.get("stack"))
    design = (
        f"<design_guide>\n{stack.design_guide().strip()}\n</design_guide>\n\n"
        if stack.design
        else ""
    )
    return (
        f"App: {ctx.get('app') or 'Untitled'}\n"
        f"Stack: {stack.name} ({stack.languages}).\n"
        f"Layout: {stack.layout}\n"
        f"Tests run with: {stack.sandbox_test}\n\n"
        f"{design}"
        f"<brief>\n{ctx.get('brief', '')}\n</brief>\n\n"
        f"<architecture>\n{ctx.get('architecture', '')}\n</architecture>"
    )


def task_message(
    tasks: list[dict],
    current: dict,
    notes: list[str],
    file_count: int,
    alongside: list[str] | None = None,
) -> str:
    def is_current(t: dict) -> bool:
        return t is current or (t.get("key") is not None and t.get("key") == current.get("key"))

    lines = []
    for t in tasks:
        mark = "✓" if t["status"] == DONE else ("→" if is_current(t) else " ")
        lines.append(f"{mark} {t['title']}")
    facts = [f"{k}: {current[k]}" for k in ("component", "priority", "size") if current.get(k)]
    parts = [
        "Task list (✓ done, → current):\n" + "\n".join(lines),
        f"Current task: {current['title']}\n" + "\n".join(facts),
    ]
    if current.get("detail"):
        parts.append(f"Detail: {current['detail']}")
    if current.get("depends_on"):
        parts.append("Builds on: " + "; ".join(current["depends_on"]))
    if notes:
        parts.append("Notes from earlier tasks:\n" + "\n".join(f"- {n}" for n in notes[-20:]))
    if alongside:
        parts.append(
            "Other tasks are being built at the same time, each in its own copy of the "
            "files: " + "; ".join(alongside) + ". Keep to what your task needs: your "
            "changes are merged with theirs when you finish, and changes to the same "
            "lines of a file clash."
        )
    parts.append(
        f"The app has {file_count} file(s) so far." if file_count else "There are no files yet."
    )
    parts.append("Do the current task.")
    return "\n\n".join(parts)


def _next_task(tasks: list[dict]) -> dict | None:
    done = {t["title"].casefold() for t in tasks if t["status"] == DONE}
    for t in tasks:
        if t["status"] != DONE and all(d.casefold() in done for d in t["depends_on"]):
            return t
    return None


def _is_setup(task: dict, index: int, file_count: int) -> bool:
    title = task["title"].casefold()
    return file_count == 0 or "skeleton" in title or "set up" in title or "setup" in title


def _work_on_task(
    session: Session,
    run: FactoryRun,
    bench: Workbench,
    agent: AgentSession,
    task: dict,
    budgets: Budgets,
    toolbox: Any = None,
) -> tuple[bool, str]:
    """Drive one conversation to finish_task. Returns (done, summary)."""
    end = work_on_task(session, run, bench, agent, task, budgets, toolbox)
    return end.done, end.summary


def work_on_task(
    session: Session,
    run: FactoryRun,
    bench: Workbench,
    agent: AgentSession,
    task: dict,
    budgets: Budgets,
    toolbox: Any = None,
    *,
    guard: Guard | None = None,
    cancelled: Callable[[], bool] | None = None,
    call_tool: Callable[[ToolCall], ToolResult] | None = None,
) -> TaskEnd:
    """Drive one conversation to a terminal state (:class:`Outcome`).

    Tool calls go through ``call_tool`` or ``toolbox`` (the run's tools and policy) when
    given, else straight to the workbench (the built-in tools only). A stop, or a run
    budget running out, ends the whole run: those raise :class:`RunStopped` /
    :class:`RunFailed`. When tasks run side by side, ``guard`` serialises the database
    work (the agent's model calls and sandbox commands run outside it), and
    ``cancelled`` tells this task another one ended the run (:class:`TaskCancelled`).
    """
    run_tool = call_tool or (toolbox.call if toolbox is not None else bench.call)
    guard = guard or nullcontext
    nudged = False
    for _ in range(budgets.task_steps):
        if cancelled is not None and cancelled():
            raise TaskCancelled
        with guard():
            if _stop_requested(session, run):
                raise RunStopped
            if run.steps >= budgets.max_steps:
                raise RunFailed(
                    f"The build used its {budgets.max_steps} steps.", Outcome.OUT_OF_STEPS
                )
            if run.tokens >= budgets.max_tokens:
                if budgets.workspace_capped:
                    raise RunFailed(
                        "The workspace's monthly Factory budget ran out "
                        f"({budgets.max_tokens:,} tokens were left when this build started).",
                        Outcome.OUT_OF_BUDGET,
                    )
                raise RunFailed(
                    f"The build used its budget of {budgets.max_tokens:,} tokens.",
                    Outcome.OUT_OF_BUDGET,
                )
        turn = agent.step()
        with guard():
            run.steps += 1
            run.tokens += turn.tokens
            bench.steps += 1
            bench.tokens += turn.tokens
            session.commit()
        if turn.text.strip():
            bench._event("note", clip(turn.text.strip(), 500))
        if turn.stop_reason == "pause_turn":
            agent.add_results([])
            continue
        if not turn.calls:
            if nudged:
                return TaskEnd(Outcome.NO_PROGRESS, "The agent stopped without finishing the task.")
            nudged = True
            agent.nudge("Continue with the task, and call finish_task when the tests pass.")
            continue
        results, finished = [], None
        for call in turn.calls:
            if call.name == "finish_task" and not call.error:
                if call.input["outcome"] == "done" and not bench.tests_passed:
                    results.append(
                        ToolResult(
                            call.id,
                            "The tests have not passed since your last change. Run run_tests "
                            "and fix what fails first.",
                            is_error=True,
                        )
                    )
                    continue
                finished = call.input
                results.append(ToolResult(call.id, "Noted."))
                continue
            results.append(run_tool(call))
        with guard():
            session.commit()
        if finished:
            outcome = Outcome.DONE if finished["outcome"] == "done" else Outcome.BLOCKED
            return TaskEnd(outcome, finished["summary"].strip()[:1000])
        agent.add_results(results)
    return TaskEnd(
        Outcome.OUT_OF_STEPS, f"The task was not finished within {budgets.task_steps} steps."
    )


def execute_run(
    session: Session,
    run_id: uuid.UUID,
    *,
    chat: ChatProvider | None,
    sandbox: Sandbox | None,
    settings: Settings,
) -> bool:
    """Execute a build this worker claimed (or a queued one, which it claims here).

    The build holds the run's lease throughout: if the lease is taken away (the worker
    stalled and recovery gave the run up), the build stops without writing anything more.
    Returns whether this call ran the build to its end, so only that caller follows it up
    (queues its checks): a duplicate dispatch, or one for a run already finished, did not.
    """
    with executing_here(FactoryRun, run_id) as mine:
        if not mine:
            return False  # another thread of this process is running it already
        return _claim_and_execute_run(
            session, run_id, chat=chat, sandbox=sandbox, settings=settings
        )


def _claim_and_execute_run(
    session: Session,
    run_id: uuid.UUID,
    *,
    chat: ChatProvider | None,
    sandbox: Sandbox | None,
    settings: Settings,
) -> bool:
    run = session.get(FactoryRun, run_id, populate_existing=True)
    if run is None:
        return False
    if run.status == RunStatus.QUEUED.value:
        # Claim it here (inline mode, tests); someone else may be claiming it too.
        run = session.scalars(
            select(FactoryRun)
            .where(FactoryRun.id == run_id, FactoryRun.status == RunStatus.QUEUED.value)
            .with_for_update(skip_locked=True)
            .execution_options(populate_existing=True)
        ).first()
        if run is None:
            session.rollback()
            return False
        run.status, run.started_at = RunStatus.RUNNING.value, now()
        take_lease(run, settings.factory_lease_seconds)
        session.commit()
        session.refresh(run)
    elif run.status not in (RunStatus.RUNNING.value, RunStatus.STOPPING.value):
        return False  # finished, or recovered and failed while it waited
    if not held_here(run):
        return False  # taken away (or claimed by another worker) before it started
    # The token of this worker's claim, read in the same row as the owner: if recovery
    # took the run since, the first fenced commit fails and nothing runs.
    token = run.lease_token
    try:
        with holding(
            session,
            FactoryRun,
            run_id,
            token,
            seconds=settings.factory_lease_seconds,
            stall_seconds=settings.factory_stall_seconds,
        ):
            _execute_run(session, run, chat=chat, sandbox=sandbox, settings=settings)
    except LeaseLost:
        session.rollback()
        log.warning("Factory run %s lost its lease; another worker or recovery took over", run_id)
        return False
    return True


def _catalog_chat(settings: Settings, choice: str) -> ChatProvider:
    """The model a factory picked, built again in the worker (its key read here)."""
    from ymer.ai.catalog import chat_for_entry, find

    entry = find(settings, choice)
    if entry is None:
        raise RunFailed(
            f"The model {choice!r} picked for this factory is no longer offered on this server."
        )
    try:
        return chat_for_entry(entry, settings)
    except AiError as exc:
        raise RunFailed(str(exc)) from exc


def _same_model(run: FactoryRun, chat: ChatProvider) -> None:
    """A catalog id can be pointed at another model while a build waits or is retried;
    the build must not quietly continue on a model it did not start with."""
    was = (run.context.get("provider"), run.context.get("model"))
    now = (chat.name, chat.model)
    if was[1] is not None and (was[1] != now[1] or (was[0] is not None and was[0] != now[0])):
        raise RunFailed(
            f"The server changed the model behind {run.context.get('model_choice')!r} since "
            f"this build started ({was[1]} is now {now[1]}). Start a new build to use it."
        )


def run_chat(
    session: Session, run: FactoryRun, chat: ChatProvider | None, settings: Settings
) -> ChatProvider:
    """The model a build works with: the one its factory picked (a catalog model, or the
    person's own key), else the server default ``chat`` this worker was given. The review
    roles (``ymer.factory.review``) use it too, unless the server names a review model."""
    if chat is None:
        raise RunFailed("AI features are turned off on this server.")
    choice = run.context.get("model_choice")
    if choice and choice != "default":
        chat = _catalog_chat(settings, choice)
        _same_model(run, chat)
    elif choice:
        pass  # the server default, which this worker was given
    elif provider := run.context.get("personal_provider"):
        from ymer.ai.personal import profile_chat
        from ymer.models.user import UserAiProfile

        profile = (
            session.get(UserAiProfile, (run.started_by_id, provider)) if run.started_by_id else None
        )
        chat = profile_chat(settings, profile, run.context["model"])
    return chat


def _execute_run(
    session: Session,
    run: FactoryRun,
    *,
    chat: ChatProvider | None,
    sandbox: Sandbox | None,
    settings: Settings,
) -> None:
    if isinstance(session, scoped_session):
        # The session itself, not the thread-local proxy: the scheduler's task threads
        # share it (behind a lock), and with it the lease fence.
        session = session()
    run_id = run.id
    cap = run.context.get("max_tokens")
    budgets = Budgets(
        max_steps=settings.factory_max_steps,
        task_steps=settings.factory_task_steps,
        max_tokens=min(settings.factory_max_tokens, cap)
        if cap is not None
        else (settings.factory_max_tokens),
        command_timeout=settings.factory_command_timeout,
        workspace_capped=cap is not None and cap < settings.factory_max_tokens,
    )
    project = session.get(FactoryProject, run.factory_id)
    scheduler = None
    run_tools: RunTools | None = None
    final, summary, error = RunStatus.FAILED, None, None
    try:
        chat = run_chat(session, run, chat, settings)
        if sandbox is None:
            raise RunFailed("Builds are turned off on this server (YMER_FACTORY_SANDBOX=off).")
        if not run.context.get("tasks"):
            raise RunFailed("There are no tasks to build. Design the architecture first.")
        try:
            # Runs queued by recovery or auto-fix freeze the tasks they captured here.
            plan = freeze_run(session, run)
        except PlanError as exc:
            raise RunFailed(str(exc)) from exc
        session.commit()
        from ymer.factory.scheduler import Scheduler

        bench = Workbench(session, run, sandbox, budgets)
        bench.workspace_tools = settings.factory_workspace_proposals
        scheduler = Scheduler(session, run, project, bench, plan.id, settings)
        run_tools = RunTools(
            session,
            run,
            scheduler.dispatch,
            settings,
            lambda kind, title, detail: scheduler.log(kind, title, detail),
        )
        context = run_context(run.context, bench.stack)
        extra = run_tools.context_text()
        if extra:
            context = f"{context}\n\n{extra}"
        if added := bench.add_design_system():
            log_event(
                session,
                run,
                "file",
                "Added the design system",
                "Starter design tokens and base styles: " + ", ".join(added),
            )
        log_event(
            session,
            run,
            "start",
            f"Building {run.tasks_total - run.tasks_done} task(s) with {bench.stack.name}",
            f"Sandbox: {sandbox.name}. Model: {chat.model} ({chat.name}). "
            + run_tools.summary()
            + " "
            + scheduler.describe(),
        )
        scheduler.execute(chat, run_tools.toolbox, context)
        final = RunStatus.PASSED
        summary = f"Built {run.tasks_done} task(s); the tests pass."
        if bench.simulated or scheduler.simulated:
            summary += " (Demo sandbox: the tests were checked, not run.)"
    except LeaseLost:
        if run_tools is not None:
            run_tools.close()
        raise
    except RunStopped:
        final, summary = RunStatus.STOPPED, "Stopped by a person."
    except RunFailed as exc:
        error = str(exc)
    except (AiError, SandboxError, PackError) as exc:
        error = str(exc)
    except Exception:
        log.exception("Factory run %s crashed", run_id)
        error = "The build crashed. The server log has the details."
    used = None
    if run_tools is not None:
        run_tools.close()
        # Which skills the agent loaded and how often it called connectors (for the eval).
        used = {"skills": run_tools.skills_used, "connector_calls": run_tools.connector_calls}
    session.rollback()
    run = session.get(FactoryRun, run_id)
    if scheduler is not None:
        # Tasks left In progress by a stop, crash or budget go back to To do, and their
        # attempts are marked stopped.
        scheduler.settle()
    run.status = final.value
    run.summary, run.error = summary, error
    run.finished_at = now()
    if used is not None:
        run.context = {**run.context, "agent_usage": used}
    if final is RunStatus.PASSED and project is not None:
        if project.stage == FactoryStage.PLANNED:
            project.stage = FactoryStage.BUILT.value
        # Every task is Done, so the change requests planned into them are built.
        for change in session.scalars(
            select(FactoryChange).where(
                FactoryChange.factory_id == project.page_id,
                FactoryChange.status == ChangeStatus.PLANNED.value,
            )
        ):
            change.status = ChangeStatus.BUILT.value
        record_passed_run(session, run)
    session.commit()
    log_event(
        session,
        run,
        "finish",
        {"passed": "Build passed", "stopped": "Build stopped"}.get(final.value, "Build failed"),
        error or summary,
    )
