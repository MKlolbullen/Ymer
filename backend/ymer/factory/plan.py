"""The task plan a build runs: tasks and their dependencies, as a frozen snapshot.

The Tasks database is where people plan: each row may name, in "Depends on", the tasks
it needs first. When a build is queued (or, for runs queued by recovery or auto-fix,
when it starts), the tasks it captured are checked and frozen:

- every dependency must name a task of the same plan (a missing or ambiguous name is
  refused, never silently dropped), and the dependencies must not form a cycle;
- the result is stored as a numbered ``FactoryPlan`` with its tasks and edges. An edge's
  two ends are tasks of the same plan (a composite foreign key), so it cannot point into
  another factory, and the database refuses any update to a written plan. A build that
  runs a plan cannot see later edits to the Tasks database; the next build freezes a new
  version (or reuses the last one if nothing changed).

The scheduler (``ymer.factory.scheduler``) then builds every task whose dependencies are
done, several at a time.
"""

import hashlib
import json
import uuid
from dataclasses import dataclass, field

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ymer.models import FactoryPlan, FactoryPlanEdge, FactoryPlanTask, FactoryRun

DONE, TO_DO = "Done", "To do"
FIELDS = ("component", "priority", "size", "detail")


class PlanError(ValueError):
    """The tasks cannot be built as planned (a missing dependency, or a cycle)."""


@dataclass
class Dag:
    """Tasks in plan order, and for each the keys of the tasks it needs."""

    tasks: list[dict]
    needs: dict[int, list[int]] = field(default_factory=dict)

    @property
    def edges(self) -> list[tuple[int, int]]:
        return [(k, n) for k, ns in self.needs.items() for n in ns]

    def dependents(self) -> dict[int, list[int]]:
        out: dict[int, list[int]] = {k: [] for k in range(len(self.tasks))}
        for k, ns in self.needs.items():
            for n in ns:
                out[n].append(k)
        return out

    def descendants(self, key: int) -> list[int]:
        """Every task that needs ``key``, directly or through others, in plan order."""
        below, seen, stack = self.dependents(), set(), [key]
        while stack:
            for d in below[stack.pop()]:
                if d not in seen:
                    seen.add(d)
                    stack.append(d)
        return sorted(seen)

    def levels(self) -> list[int]:
        """Each task's depth: 0 needs nothing, n needs something at depth n - 1."""
        depth: dict[int, int] = {}
        for k in topological(self):
            depth[k] = 1 + max((depth[n] for n in self.needs.get(k, [])), default=-1)
        return [depth[k] for k in range(len(self.tasks))]


def topological(dag: Dag) -> list[int]:
    """Keys in an order where every task comes after what it needs (plan order on ties).
    Raises :class:`PlanError` naming the tasks of a cycle."""
    waiting = {k: set(dag.needs.get(k, [])) for k in range(len(dag.tasks))}
    order: list[int] = []
    while waiting:
        ready = sorted(k for k, ns in waiting.items() if not ns)
        if not ready:
            cycle = _a_cycle(waiting)
            names = " → ".join(f"“{dag.tasks[k]['title']}”" for k in cycle)
            raise PlanError(f"These tasks depend on each other in a circle: {names}.")
        for k in ready:
            order.append(k)
            del waiting[k]
        for ns in waiting.values():
            ns.difference_update(ready)
    return order


def _a_cycle(waiting: dict[int, set[int]]) -> list[int]:
    """One cycle among tasks that all still wait on something (closing back to its
    start)."""
    start = min(waiting)
    path, seen, k = [], {}, start
    while k not in seen:
        seen[k] = len(path)
        path.append(k)
        k = min(waiting[k])
    loop = path[seen[k] :]
    return [*loop, loop[0]]


def validate(tasks: list[dict]) -> Dag:
    """Check a captured task list (``build.read_tasks``) and resolve its dependencies.

    Raises :class:`PlanError` when a dependency names no task, names two tasks with the
    same title, or when the dependencies form a cycle (a task needing itself included).
    """
    by_title: dict[str, list[int]] = {}
    for k, t in enumerate(tasks):
        by_title.setdefault(t["title"].casefold(), []).append(k)
    needs: dict[int, list[int]] = {}
    for k, t in enumerate(tasks):
        keys: list[int] = []
        for name in t.get("depends_on") or []:
            found = by_title.get(name.casefold(), [])
            if not found:
                raise PlanError(
                    f"“{t['title']}” depends on “{name}”, but no task has that name. "
                    "Fix its Depends on cell in the Tasks database."
                )
            if len(found) > 1:
                raise PlanError(
                    f"“{t['title']}” depends on “{name}”, but {len(found)} tasks have "
                    "that name. Give them different names."
                )
            if found[0] == k:
                raise PlanError(f"“{t['title']}” depends on itself.")
            if found[0] not in keys:
                keys.append(found[0])
        if keys:
            needs[k] = keys
    dag = Dag(tasks=tasks, needs=needs)
    topological(dag)  # raises on a cycle
    return dag


def digest(tasks: list[dict], dag: Dag) -> str:
    body = {
        "tasks": [
            {
                "row_id": t.get("row_id"),
                "title": t["title"],
                "status": DONE if t.get("status") == DONE else TO_DO,
                **{f: t.get(f) or "" for f in FIELDS},
            }
            for t in tasks
        ],
        "edges": sorted(dag.edges),
    }
    return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()


def freeze(
    session: Session,
    factory_id: uuid.UUID,
    tasks: list[dict],
    user_id: uuid.UUID | None = None,
) -> FactoryPlan:
    """Validate ``tasks`` and store them as a plan version (or return the latest version
    when it is the same plan). Raises :class:`PlanError`."""
    dag = validate(tasks)
    sha = digest(tasks, dag)
    latest = session.scalars(
        select(FactoryPlan)
        .where(FactoryPlan.factory_id == factory_id)
        .order_by(FactoryPlan.version.desc())
        .limit(1)
        .with_for_update()
    ).first()
    if latest is not None and latest.digest == sha:
        return latest
    version = (
        session.scalar(
            select(func.max(FactoryPlan.version)).where(FactoryPlan.factory_id == factory_id)
        )
        or 0
    ) + 1
    plan = FactoryPlan(
        id=uuid.uuid4(),
        factory_id=factory_id,
        version=version,
        digest=sha,
        created_by_id=user_id,
    )
    session.add(plan)
    session.flush()
    for k, t in enumerate(tasks):
        row = t.get("row_id")
        session.add(
            FactoryPlanTask(
                plan_id=plan.id,
                key=k,
                row_id=uuid.UUID(row) if row else None,
                title=t["title"],
                status=DONE if t.get("status") == DONE else TO_DO,
                **{f: (t.get(f) or "") for f in FIELDS},
            )
        )
    session.flush()
    for task_key, needs_key in dag.edges:
        session.add(FactoryPlanEdge(plan_id=plan.id, task_key=task_key, needs_key=needs_key))
    session.flush()
    return plan


def freeze_run(session: Session, run: FactoryRun) -> FactoryPlan:
    """The run's frozen plan, freezing the tasks it captured if it has none yet."""
    if run.plan_id is not None:
        plan = session.get(FactoryPlan, run.plan_id)
        if plan is not None:
            return plan
    plan = freeze(session, run.factory_id, list(run.context.get("tasks") or []), run.started_by_id)
    run.plan_id = plan.id
    return plan


def load(session: Session, plan_id: uuid.UUID) -> Dag:
    """A frozen plan as task dicts (the shape ``build.read_tasks`` gives) and its edges."""
    rows = session.scalars(
        select(FactoryPlanTask)
        .where(FactoryPlanTask.plan_id == plan_id)
        .order_by(FactoryPlanTask.key)
    ).all()
    edges = session.execute(
        select(FactoryPlanEdge.task_key, FactoryPlanEdge.needs_key)
        .where(FactoryPlanEdge.plan_id == plan_id)
        .order_by(FactoryPlanEdge.task_key, FactoryPlanEdge.needs_key)
    ).all()
    needs: dict[int, list[int]] = {}
    for task_key, needs_key in edges:
        needs.setdefault(task_key, []).append(needs_key)
    tasks = [
        {
            "key": r.key,
            "row_id": str(r.row_id) if r.row_id else None,
            "title": r.title,
            "status": r.status,
            **{f: getattr(r, f) for f in FIELDS},
            "depends_on": [rows[n].title for n in needs.get(r.key, [])],
        }
        for r in rows
    ]
    return Dag(tasks=tasks, needs=needs)


def run_view(session: Session, run: FactoryRun) -> dict | None:
    """A run's plan as the Build section draws it: each task with its depth (tasks of
    one depth can be built side by side), what it needs, and where it stands in this run
    (done, building, blocked, conflict, waiting on a blocked task, or still to do)."""
    from ymer.models import ACTIVE_RUN_STATUSES, AttemptStatus, FactoryTaskAttempt

    if run.plan_id is None:
        return None
    plan = session.get(FactoryPlan, run.plan_id)
    if plan is None:
        return None
    dag = load(session, plan.id)
    latest: dict[int, FactoryTaskAttempt] = {}
    tries: dict[int, int] = {}
    for a in session.scalars(
        select(FactoryTaskAttempt)
        .where(FactoryTaskAttempt.run_id == run.id)
        .order_by(FactoryTaskAttempt.number)
    ):
        latest[a.task_key] = a
        tries[a.task_key] = max(tries.get(a.task_key, 0), a.number)
    active = run.status in ACTIVE_RUN_STATUSES
    state: dict[int, tuple[str, str | None]] = {}
    for k in topological(dag):
        t, a = dag.tasks[k], latest.get(k)
        if t["status"] == DONE or (a is not None and a.status == AttemptStatus.MERGED.value):
            state[k] = ("done", None)
        elif a is not None and a.status == AttemptStatus.RUNNING.value and active:
            state[k] = ("building", None)
        elif a is not None and a.status == AttemptStatus.RETRIED.value and active:
            state[k] = ("building", a.summary)  # started again on the newer files
        elif a is not None and a.status in (
            AttemptStatus.BLOCKED.value,
            AttemptStatus.CONFLICT.value,
        ):
            state[k] = (a.status, a.summary)
        else:
            stuck = [
                dag.tasks[n]["title"]
                for n in dag.needs.get(k, [])
                if state[n][0] in ("blocked", "conflict", "waiting")
            ]
            if stuck:
                state[k] = ("waiting", "Needs " + ", ".join(f"“{s}”" for s in stuck) + ".")
            elif a is not None:
                state[k] = ("stopped", "The build ended while this task was being built.")
            else:
                state[k] = ("to do", None)
    levels = dag.levels()
    return {
        "version": plan.version,
        "digest": plan.digest,
        "tasks": [
            {
                "key": k,
                "title": t["title"],
                "component": t["component"],
                "level": levels[k],
                "needs": dag.needs.get(k, []),
                "status": state[k][0],
                "reason": state[k][1],
                "attempts": tries.get(k, 0),
                "conflicts": (latest[k].conflicts or [])
                if k in latest and latest[k].status == AttemptStatus.CONFLICT.value
                else [],
            }
            for k, t in enumerate(dag.tasks)
        ],
    }
