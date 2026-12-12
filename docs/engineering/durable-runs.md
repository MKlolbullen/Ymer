# Durable builds (roadmap 02)

A Factory build is a long job that talks to an AI provider, runs commands in a sandbox
and may call outside services through connectors. This note covers what was built
against roadmap phase 02 (`ROADMAP/Ymer-Complete-Roadmap.zip`, `02-durability/`) so that
a build survives crashes, outages and people pressing Stop, and what is left.

## Scope against the roadmap

| Ticket | State | Where |
|---|---|---|
| YM-02-01 Run state contract | Done | `ymer/factory/states.py`, trigger in migration 0036 |
| YM-02-02 Leases and recovery | Done earlier (PRs 86, 87) | `ymer/factory/lease.py`, `ymer/factory/recovery.py` |
| YM-02-03 Checkpoints and retries | Done | `retry_wait`, `ymer/factory/side_effects.py`, `FactoryRun.checkpoint` |
| YM-02-04 Cancellation and budgets | Done | `Heartbeat.watch`, `sandbox.run_in`, `check_limits` in `ymer/factory/build.py` |
| YM-02-05 Sandbox boundary | Partly: limits, remote Docker host, boundary check; no controlled dependency fetch | `ymer/factory/sandbox/docker.py`, `ymer/factory/sandbox/probe.py` |
| YM-02-06 Event persistence | Done (polling, no SSE) | `ymer/factory/events.py`, `ymer/factory/redact.py` |

## How it works

**States (YM-02-01).** A run is `queued`, `retry_wait`, `running`, `stopping`, or ends as
`passed`, `failed` or `stopped`. The allowed moves are written once in
`ymer/factory/states.py` (`EDGES`) and every status change in the code goes through
`move()`. The database enforces the same table with a `BEFORE UPDATE` trigger on
`factory_runs`: a move that is not allowed, or any change to a finished run's status,
summary, error, end reason, counts or finish time, is refused with a check violation. So
a worker that wakes up late cannot overwrite a result. Each finished run says why it
ended in `end_reason` (passed, stopped, blocked, out of steps / tokens / time, lost worker,
provider, sandbox, reconcile, error). The roadmap's other names map onto these: claimed
is the first moment of `running`, succeeded is `passed`, canceled is `stopped`;
`waiting_approval` belongs to releases, which already have their own gate.

**Retries with backoff (YM-02-03).** Three kinds of failure are worth trying again: a
worker that stopped responding (lease ran out), a provider outage (rate limits, timeouts,
lost connections, 5xx: `AiTransient`) and a sandbox failure. For these the run ends
`failed` and a new attempt is created in `retry_wait` with `retry_at` = now + backoff
(`YMER_FACTORY_RETRY_BASE_SECONDS` doubling per attempt, capped at
`YMER_FACTORY_RETRY_MAX_SECONDS`), at most `YMER_FACTORY_RUN_RETRIES` in a row. Workers
claim a waiting retry only once it is due. Permanent errors (a bad key, a refused
request) are not retried. Stopping a waiting retry ends it at once.

**Checkpoints.** After every merged task the run stores `checkpoint` (tasks done, a
digest of the files, the last event number). Because finished tasks are Done in the Tasks
database and their files are saved, a retry starts from there instead of from scratch,
and logs a "Resuming an earlier build" line. `input_digest` records what the run was
started from (tasks, plan, model).

**Outside changes are journaled before dispatch.** A connector tool that is not read-only can change
something outside Ymer, so it goes through a ledger (`factory_side_effects`, unique per
build chain and call). Before the call a `pending` row is committed; after it the row is
`done` with the answer. A retry that makes the same call gets the recorded answer back
instead of calling again. A transport error, malformed response or MCP tool error
does not prove that no mutation occurred. Such writes remain `pending`; legacy
`failed` rows also require reconciliation. A retry checks its entire chain before
starting the agent and ends with reason `reconcile` if any changes remain uncertain.
New manual builds and CI auto-fix builds are blocked by unresolved changes anywhere
in the factory; auto-fix leaves its fix task open. An editor checks the service and chooses
**It was made** or **It was not made** (`POST /side-effects/<id>`, audited).
The deduplication identity is scoped to the retry chain, not every future build.
This is not a guarantee of remote exactly-once execution.

**Cancellation and budgets (YM-02-04).** Pressing Stop asks for confirmation, then
moves the run to `stopping`. The worker's heartbeat sees that within 5 seconds, sets a
cancel signal, and the running sandbox command is killed (`docker kill`, Modal
`terminate`). Tasks then stop between steps, unfinished ones go back to To do, and the run
ends `stopped`. Pressing Stop again while it is stopping forces it. Each build also has a
wall-clock limit, `YMER_FACTORY_MAX_RUN_SECONDS`, checked between steps and enforced on
commands (their timeout is cut to the time left); reaching it ends the run with
`out_of_time`. Steps and tokens limits are unchanged.

**Sandbox boundary (YM-02-05).** Docker sandboxes now also limit processes
(`YMER_FACTORY_PIDS`), open files, file size and `/tmp`, and check the work directory's
size after each command (`YMER_FACTORY_DISK_MB`). `YMER_FACTORY_DOCKER_HOST` (with
`YMER_FACTORY_DOCKER_TLS_DIR`) runs build containers on another Docker host, so workers
no longer need the local Docker socket: files go in over stdin into a tmpfs and come back
the same way. `flask --app wsgi factory-sandbox-check` runs a probe inside a sandbox and
reports whether it can reach the network or DNS, see the Docker socket or host mounts,
runs as root or with extra capabilities, can write the root file system, and whether the
container and temp files are gone afterwards. It also checks that live previews are not
served from the same host as Ymer.

**Event history (YM-02-06).** Every log line has a number from a per-run counter
(`event_seq`), so lines are in order and none share a number even with parallel tasks.
Lines carry the task and attempt they belong to. Titles and details are redacted before
they are stored: known secret values from the settings, environment, connector
headers and the model catalog's keys, and common key and token shapes. What a model says
when it ends a task (kept on the attempt, handed to later tasks and the review as notes,
and the run's error when the task is blocked) is redacted the same way, except that a
word after `Bearer`, `Authorization:` or `token=` is masked there only when it looks like
a key ("Bearer authentication" stays). The database refuses updates to log lines.
`GET /runs/<id>?after=<n>` returns the next lines with `has_more`, and the page keeps
reading until it has caught up, so a reload replays the whole history. Lines of runs that
finished more than `YMER_FACTORY_EVENT_RETENTION_DAYS` ago are pruned hourly by the
worker (or `flask --app wsgi factory-prune-events`), keeping each run's first and last
lines and its start, finish, retry and reconcile lines.

## Settings

| Setting | Default | What it does |
|---|---|---|
| `YMER_FACTORY_RETRY_BASE_SECONDS` | `30` | First wait before a retry; doubles each attempt (0: retry at once) |
| `YMER_FACTORY_RETRY_MAX_SECONDS` | `900` | Longest wait before a retry |
| `YMER_FACTORY_MAX_RUN_SECONDS` | `7200` | Wall-clock limit per build (0: none) |
| `YMER_FACTORY_PIDS` | `256` | Processes per Docker sandbox |
| `YMER_FACTORY_DISK_MB` | `1024` | Largest work directory and file size in a Docker sandbox |
| `YMER_FACTORY_TMP_MB` | `256` | Size of `/tmp` in a Docker sandbox |
| `YMER_FACTORY_DOCKER_HOST` | unset | Run build containers on this Docker host (`tcp://…` or `ssh://…`) |
| `YMER_FACTORY_DOCKER_TLS_DIR` | unset | Client certificates for a `tcp://` Docker host |
| `YMER_FACTORY_EVENT_RETENTION_DAYS` | `90` | Days to keep full logs of finished builds (0: forever) |

## Rollback

- `YMER_FACTORY_RETRY_BASE_SECONDS=0` retries at once, as before; `YMER_FACTORY_RUN_RETRIES=0`
  turns retries off.
- `YMER_FACTORY_MAX_RUN_SECONDS=0` removes the time limit.
- `YMER_FACTORY_EVENT_RETENTION_DAYS=0` keeps every log line.
- `alembic downgrade 0035` drops the trigger, the ledger and the new columns, and turns
  waiting retries back into queued runs.

## Not done

- Controlled dependency fetching (a cache or proxy so builds can install packages without
  open network) and lock files from the sandbox.
- A human approval step before a merged task's files are saved (`waiting_approval`).
- Server-sent events: the page polls every 1.5 seconds, which is enough at current load.
- Testing the sandbox check against a hosted Modal sandbox and a remote Docker host in
  production; both are covered by unit tests only.
