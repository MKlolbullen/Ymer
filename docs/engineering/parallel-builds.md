# Parallel builds (roadmap 07, multi-agent orchestration)

A Factory build used to work through its tasks one at a time. It now builds every task
whose dependencies are done, several at a time, each in its own copy of the files, and
merges their changes as they finish. This note covers what was built against roadmap
phase 07 (`ROADMAP/Ymer-Complete-Roadmap.zip`, `07-dag/`), how it works, and what is left.

## Scope against the roadmap

| Ticket | State | Where |
|---|---|---|
| YM-07-01 Dependency model | Done | `ymer/factory/plan.py`, migration 0031 |
| YM-07-02 Isolated attempts | Done (copies of the file tree, not git worktrees) | `ymer/factory/scheduler.py`, `factory_task_attempts` |
| YM-07-03 Scheduler | Done | `ymer/factory/scheduler.py` |
| YM-07-04 Integration gate | Partly: per-merge conflict detection and re-testing; no separate approval step before files are saved | `ymer/factory/merge.py` |
| YM-07-05 Review roles | Not started | |
| YM-07-06 Recovery and scaling benchmarks | Not started (crash recovery of the whole run works as before) | |

## How it works

**The plan (YM-07-01).** When a build is queued, the tasks it captured from the Tasks
database are validated: every "Depends on" name must match exactly one task, and the
dependencies must not form a cycle (a task needing itself included). A failure is a 409
that names the tasks, so the person can fix the cell. The valid plan is stored as a
numbered snapshot: `factory_plans` (version, sha256 digest), `factory_plan_tasks` and
`factory_plan_edges`. An edge's two ends are tasks of the same plan through a composite
foreign key, so an edge cannot point into another plan or factory. A trigger refuses any
`UPDATE` on the three tables, so a running build's plan cannot change under it; the next
build freezes a new version, or reuses the latest when the digest is the same. Runs queued
by crash recovery or auto-fix freeze theirs when they start.

**Attempts (YM-07-02).** Each try at a task is a `factory_task_attempts` row. It starts
from a copy of the app's files as they were (`base_digest`), and the agent's writes and
deletes stay in that copy; commands and tests run in the sandbox on that copy. Two tasks
never write over each other's files. When the attempt ends, what it changed is stored on
the row (`patch`, with the old contents in `before`). The sandbox is already stateless (a
fresh container per command), so no worktree directories need cleaning up.

**The scheduler (YM-07-03).** A task is ready when every task it needs is Done. Ready
tasks start in plan order, up to `YMER_FACTORY_PARALLEL_TASKS` per build, while the
workspace has fewer than `YMER_FACTORY_WORKSPACE_PARALLEL_TASKS` attempts running across
all its builds. The workspace slot is claimed in the same transaction as the attempt row,
under a lock on the workspace row, and each build may always run one task, so a busy
workspace slows builds down but never stalls one. Until the app has files of its own, one
task runs at a time, so two tasks never each lay out a skeleton. With one slot the task
runs in the worker's own thread, exactly as before.

Each attempt's agent runs in its own thread. All threads share the run's database
session behind one lock, so the lease fence (`ymer/factory/lease.py`) covers every
commit; model calls and sandbox commands, the slow parts, run outside the lock. Log lines
of an attempt carry its task's name.

**Merging (YM-07-04, in part).** A finished attempt (its tests passed in its own copy) is
merged into the app's files path by path: taken as is where the app's file has not moved
on; merged line by line with `git merge-file` where both changed a text file; a conflict
where edits overlap or one side deleted a file the other changed. If other tasks changed
the files since the attempt started, the merged tree is tested again before anything is
saved. A clash, or failing tests after the merge, marks the attempt `retried` and starts
the task again on the newer files (`YMER_FACTORY_MERGE_RETRIES`, default 1); after that
the attempt is a `conflict`, the clashing paths are recorded on it, and the task stops for
a person. Nothing of an attempt reaches the app's files until its merge is clean and
tested. Merges happen in the order attempts finish (ties in plan order), and each records
its base and result digests.

**Failures.** A blocked task (the agent gave up, ran out of task steps, or a conflict)
stops only the tasks that need it, directly or through others; the rest keep going, and
the run fails at the end with a message naming the blocked tasks and how many were not
started. A stop, a run budget, a lost lease or a crash ends the whole run: the other
attempts stop at their next step. Tasks left In progress go back to To do. An unfinished
attempt's files are not merged; the next build's first try at that task starts from them
where the app's files still hold what that attempt started from.

**The Build section** draws the run's plan (`plan` in `GET /runs/<id>`) as columns, one
per level of the plan: each card shows the task's status (done, building, blocked, needs a
person, waiting, stopped, to do), its try number, why it is stuck, and the paths that
clashed.

**Planning.** The architecture and change-planning prompts now tell the model that
independent tasks are built at the same time, so it should list only real dependencies
and prefer tasks that touch different files.

## Settings

| Setting | Default | |
|---|---|---|
| `YMER_FACTORY_PARALLEL_TASKS` | `3` | Tasks of one build at once; `1` is the rollback switch (one at a time, no threads) |
| `YMER_FACTORY_WORKSPACE_PARALLEL_TASKS` | `6` | Attempts running at once across a workspace's builds |
| `YMER_FACTORY_MERGE_RETRIES` | `1` | Fresh tries for a task whose changes clash |

## Rollback

Set `YMER_FACTORY_PARALLEL_TASKS=1`. The plan check stays on: a plan with a cycle or a
missing dependency never finished before either (it stopped at "the remaining tasks
depend on tasks that are not done"); now it is refused up front. To remove the tables,
`alembic downgrade 0030` drops them and `factory_runs.plan_id`; stop workers first.

Upgrading: stop old workers before migrating, as with every Factory migration.

## Tests

`backend/tests/test_factory_parallel.py`: plan validation (missing, ambiguous, self and
circular dependencies), plan versions, the frozen-plan trigger and the cross-plan edge
check, three-way merges and conflicts, two tasks really running at once (a barrier both
must reach), a dependent task starting only after its needs are Done, a clash retried on
newer files, a clash that stops for a person, a blocked task stopping only its
dependents (with the plan view's reasons), and the workspace limit.
`frontend/src/factory/PlanView.test.tsx` covers the plan view.

## Not done yet

- **YM-07-05 review roles**: an independent reviewer agent and test evaluator, with no
  self-approval of a release. Today people approve releases, and the checks gate them.
- **YM-07-06**: benchmarks of queue latency and failure rates under concurrent workers;
  Temporal is not needed at this size.
- A separate human approval between a clean merge and saving the files (YM-07-04 asks for
  it); today a clean, tested merge is saved, and people approve the release.
- Path scopes per task (which files a task may write), and cancelling an in-flight model
  call or sandbox command when another task ends the run (it stops at its next step).
- Attempts of a build whose worker crashed stay `running` in the table; they count for
  nothing once recovery has failed the run, and the plan view shows them as stopped.
