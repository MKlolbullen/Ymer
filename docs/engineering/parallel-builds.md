# Parallel builds, review roles and scaling (roadmap 07, multi-agent orchestration)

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
| YM-07-05 Review roles | Done: builder, test evaluator and independent reviewer with their own tools; no self-approval | `ymer/factory/review.py`, checks steps in `ymer/factory/ci.py` |
| YM-07-06 Recovery and scaling | Done: crash/retry/cancel suite under concurrent workers, merge and release made at-most-once, `factory-bench` | `tests/test_factory_scaling.py`, `ymer/factory/bench.py`, migration 0034 |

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

## Review roles (YM-07-05)

Three roles take part in getting a build released, each in a conversation of its own:

| Role | Does | Tools |
|---|---|---|
| Builder | builds the tasks (the build agent) | list/read/write/delete files, `run_tests`, `run_command`, `finish_task`, skills, connectors |
| Test evaluator | runs the tests in a fresh sandbox and judges whether they test what the tasks asked for; it is told which test files were deleted or changed since the last release | `list_files`, `read_file`, `run_tests`, `run_command`, `submit_review` |
| Reviewer | reviews the change since the last release (a unified diff) against the brief and the architecture: bugs, security, claims in the builder's notes the code does not back up | `list_files`, `read_file`, `submit_review` |

The tools are enforced where calls are made, not only in what the model is shown: the
build's toolbox refuses `submit_review` (and anything that is not a builder tool), and a
judge's toolbox and its read-only workbench refuse every write. The evaluator's commands
run in a throwaway sandbox over a copy of the files, so nothing it runs reaches the app.
Only the evaluator and the reviewer can give a verdict, and they never see the builder's
conversation; the builder has no tool that approves anything. A person still approves
every release, as before.

**Where they run.** The two roles are the last two steps of the checks (**Test
evaluation**, **Review**), after lint, build, tests, smoke, design and container, and only
when those passed (otherwise they are recorded as skipped: a failure already blocks the
release and opens a fix). Each step records the verdict, the findings (severity `blocker`,
`major`, `minor` or `note`, file, line, message), the model that played the role, its tools,
the builds it judged and the release it compared with. A blocker or major finding is a
rejection whatever verdict the model gave, and a rejection without findings gets one, so
the fix always says what to fix.

**What a rejection does.** It fails the checks, so the release gate refuses those files;
the fix task the checks open carries the findings and tells the builder to fix them in the
code. With `YMER_FACTORY_REVIEW` on, a release also needs both roles to have approved
exactly the files it ships: checks from before this change (or with the roles off) do not
open the gate ("Run the checks again"). If a role cannot reach a verdict (no model, the
workspace budget is used up, the provider fails, it runs out of steps), the step is an
error, the checks "could not run", and the release waits.

**Which model.** The factory's build model, unless `YMER_FACTORY_REVIEW_MODEL` names a
catalog model (a different model is a more independent judge). The roles' tokens are
stored on the check run (`factory_ci_runs.tokens`) and count against the workspace's
monthly Factory budget.

**Four-eyes releases (optional).** With `YMER_FACTORY_RELEASE_SEPARATE_APPROVER=true`, the
person who started a build whose work is in a release cannot approve that release;
another editor must. Off by default, since many workspaces have one person.

The Checks panel shows each role's verdict, model and findings.

## Recovery and scaling (YM-07-06)

**At most once.** Two workers that both believe they hold a build (a lost lease, a
duplicate dispatch) cannot both merge a task: a partial unique index
(`uq_factory_task_attempts_merged`, migration 0034) allows one merged attempt per task and
build, and the lease fence already stops the late worker's commits. A release takes a row
lock on the factory first, so two editors pressing Release at once make one release (the
second gets "Nothing changed since release N").

**The suite** (`tests/test_factory_scaling.py`) runs against real concurrent workers, each
thread with its own database connection, outside the usual rolled-back test transaction:

- three builds, three workers, two tasks per build at once: every build passes, every
  task is merged exactly once, every build is checked once;
- the database refuses a second merge of a task;
- two simultaneous release requests make one release (this test fails without the lock);
- a stop in the middle of a parallel build ends every attempt, and nothing is checked;
- a worker that stalls mid-build loses it to recovery: another worker's retry builds only
  what was not merged, the stalled worker's late work is fenced out, and only the retry
  is checked;
- the benchmark itself, at small scale.

**The benchmark.** `flask --app wsgi factory-bench` plans factories from the eval ideas,
queues one build each at the same moment and lets `--workers` threads (each like a
separate worker process) work the queue: builds, checks, review roles. It reports queue
latency, build and attempt durations, how many attempts ran at once, the size of each
attempt's copy of the files and of its patch, outcomes and failure rates, and integrity
counters (tasks merged twice, builds checked twice, attempts left running), as Markdown
and JSON (`--out`). `--model-latency` and `--sandbox-latency` slow the demo model and
sandbox down so tasks overlap the way real ones do; `--fail-on-integrity` makes it a gate.
Stop factory workers first: the bench works the queue itself.

Measured on 2026-12-10 (demo model with 0.2 s per turn, demo sandbox with 0.1 s per
command, local Postgres 16, one workspace):

| Builds / workers / tasks at once | Build queue latency p50 / p95 | Build duration p50 | Attempts at once (one build / overall) | Attempt copy p95 / peak | Failures | Integrity |
|---|---|---|---|---|---|---|
| 4 / 4 / 3 (no sandbox delay) | 0.05 s / 0.06 s | 4.6 s | 3 / 6 | 16 KB / 99 KB | 0 of 4 builds, 0 of 23 attempts | clean |
| 8 / 4 / 3 | 5.8 s / 7.5 s | 4.2 s | 3 / 7 | 16 KB / 115 KB | 0 of 8 builds, 0 of 47 attempts | clean |
| 8 / 4 / 1 (rollback setting) | 6.4 s / 7.4 s | 5.7 s | 1 / 4 | 16 KB / 66 KB | 0 | clean |
| 16 / 8 / 3 | 6.6 s / 7.7 s | 5.9 s | 3 / 10 | 19 KB / 189 KB | 0 of 16 builds, 0 of 91 attempts | clean |

What this says:

- The database queue costs tens of milliseconds. Builds wait when there are more builds
  than workers, by about one build's length: latency is a matter of how many workers run,
  not of the queue.
- Three tasks at once cut a build's own time by about a quarter here (4.2 s against
  5.7 s); the gain is bounded by the plan's shape (the skeleton task always runs alone)
  and grows with slower model turns.
- An attempt's copy of the files is the app's size (tens of KB for these apps), so even
  dozens of attempts at once hold a few MB. No worktree size limit is needed yet.
- Checks wait milliseconds, because a worker runs a build's checks right after it.

**Temporal.** Not warranted. The roadmap asks to evaluate it only when measured
complexity calls for it. The things a workflow engine would give (durable progress,
retries, exactly-once side effects) are covered by leases, fencing tokens, recovery and
now database uniqueness, and the measurements show no queue pressure and no lost or
duplicated work. The bench prints the thresholds it would take to reopen the question: a
build queue p95 over 30 s with enough workers, more than 2% of builds lost to workers,
or any duplicated or orphaned work.

## Settings

| Setting | Default | |
|---|---|---|
| `YMER_FACTORY_PARALLEL_TASKS` | `3` | Tasks of one build at once; `1` is the rollback switch (one at a time, no threads) |
| `YMER_FACTORY_WORKSPACE_PARALLEL_TASKS` | `6` | Attempts running at once across a workspace's builds |
| `YMER_FACTORY_MERGE_RETRIES` | `1` | Fresh tries for a task whose changes clash |
| `YMER_FACTORY_REVIEW` | `true` | Test evaluator and reviewer as checks steps, needed for a release; `false` is the rollback switch |
| `YMER_FACTORY_REVIEW_MODEL` | (empty) | A catalog model id for the two roles; empty: the factory's build model |
| `YMER_FACTORY_REVIEW_STEPS` | `16` | Model turns each role may take to reach a verdict |
| `YMER_FACTORY_REVIEW_MAX_TOKENS` | `400000` | Tokens each role may use |
| `YMER_FACTORY_RELEASE_SEPARATE_APPROVER` | `false` | Four-eyes releases: whoever started a build in the release cannot approve it |

## Rollback

Review roles: set `YMER_FACTORY_REVIEW=false`. The checks run as before and the gate is
the plain checks again; recorded verdicts stay in the history. Leave migration 0034 (the
merged-once index and `factory_ci_runs.tokens`) in place. Migrations are undone in order,
so `alembic downgrade 0033` also undoes billing (0035) and durable runs (0036) and
deletes their data, the payment records included.

Parallel builds: set `YMER_FACTORY_PARALLEL_TASKS=1`. The plan check stays on: a plan with a cycle or a
missing dependency never finished before either (it stopped at "the remaining tasks
depend on tasks that are not done"); now it is refused up front. The plan tables came
with migration 0031 and cannot be removed on their own either: `alembic downgrade 0030`
also undoes every later migration (the email outbox, portability, the merged-once index,
billing and durable runs) and deletes their data. Leave the tables in place.

Upgrading: stop old workers before migrating, as with every Factory migration.

## Tests

`backend/tests/test_factory_parallel.py`: plan validation (missing, ambiguous, self and
circular dependencies), plan versions, the frozen-plan trigger and the cross-plan edge
check, three-way merges and conflicts, two tasks really running at once (a barrier both
must reach), a dependent task starting only after its needs are Done, a clash retried on
newer files, a clash that stops for a person, a blocked task stopping only its
dependents (with the plan view's reasons), and the workspace limit.
`frontend/src/factory/PlanView.test.tsx` covers the plan view.

`backend/tests/test_factory_review.py` covers the review roles (tools per role, a judge
that tries to write, the builder refused `submit_review`, verdict rules, approval with
the judges' record, a rejection that blocks the release and becomes a repair task, old
checks that do not open the gate, no model, the budget, four-eyes releases), and
`backend/tests/test_factory_scaling.py` the concurrency suite above.

## Not done yet

- The review roles judge with the demo model in tests and with whatever model a factory
  uses; how often a real model's review catches real problems (and how often it rejects
  good work) is not measured yet. `factory-eval` with a real key would show it.
- The benchmark ran with the demo model and sandbox; with Docker and a real model the
  durations grow, but the queue and integrity results are what it is for.
- A separate human approval between a clean merge and saving the files (YM-07-04 asks for
  it); today a clean, tested merge is saved, and people approve the release.
- Path scopes per task (which files a task may write), and cancelling an in-flight model
  call or sandbox command when another task ends the run (it stops at its next step).
- Attempts of a build whose worker crashed stay `running` in the table; they count for
  nothing once recovery has failed the run, and the plan view shows them as stopped.
