"""The state contract of a Factory build run (roadmap YM-02-01).

A run (``FactoryRun``) moves through these states, and only along these edges::

    queued ──────► running ──► stopping ──► stopped
      ▲  │           │  │         │  └────► passed | failed
      │  └► stopped  │  └► passed | failed | stopped
    retry_wait ──► stopped

- ``queued``: waiting for a worker. A run is claimed and started in one transaction
  (status ``running``, a lease, a fencing token), so the roadmap's separate "claimed"
  state is the first moment of ``running``.
- ``retry_wait``: a retry of a run that ended on a passing problem (its worker stopped
  responding, the model provider was overloaded, the sandbox failed). It becomes
  ``queued`` when its ``retry_at`` comes (database time), with exponential backoff.
- ``running`` / ``stopping``: a worker holds it; ``stopping`` means someone pressed
  Stop (the roadmap's cancel request) and the worker is cleaning up.
- ``passed`` (the roadmap's "succeeded"), ``failed``, ``stopped`` ("canceled"):
  terminal. A terminal run never changes state again, and what it ended with (summary,
  error, reason, usage, finish time) is frozen.

The roadmap's ``waiting_approval`` belongs to releases here (a passed build waits for a
person to approve it as a release), not to runs.

The same rules are enforced twice: :func:`move` refuses a bad edge in Python, before
anything is written, and a trigger on ``factory_runs`` (migration 0035) refuses it in the
database, so a buggy or stale writer cannot slip one through by any path.

Every run that ends gets an ``end_reason`` (:class:`EndReason`), and a run that ends for
a passing reason gets a ``retry_class`` (:class:`RetryClass`): the reason it may be
retried. A permanent failure (a budget, a plan problem, a crash in Ymer itself) is never
retried by itself.
"""

import enum
from datetime import timedelta
from typing import Any

from ymer.models import RunStatus


class InvalidTransition(Exception):
    """A run was asked to move along an edge the contract does not have."""


TERMINAL = frozenset({RunStatus.PASSED.value, RunStatus.FAILED.value, RunStatus.STOPPED.value})

EDGES: dict[str, frozenset[str]] = {
    RunStatus.QUEUED.value: frozenset({RunStatus.RUNNING.value, RunStatus.STOPPED.value}),
    RunStatus.RETRY_WAIT.value: frozenset({RunStatus.QUEUED.value, RunStatus.STOPPED.value}),
    RunStatus.RUNNING.value: frozenset(
        {
            RunStatus.STOPPING.value,
            RunStatus.PASSED.value,
            RunStatus.FAILED.value,
            RunStatus.STOPPED.value,
        }
    ),
    RunStatus.STOPPING.value: frozenset(
        {RunStatus.STOPPED.value, RunStatus.PASSED.value, RunStatus.FAILED.value}
    ),
    RunStatus.PASSED.value: frozenset(),
    RunStatus.FAILED.value: frozenset(),
    RunStatus.STOPPED.value: frozenset(),
}


class EndReason(enum.StrEnum):
    PASSED = "passed"
    STOPPED = "stopped"  # a person pressed Stop
    BLOCKED = "blocked"  # a task was blocked, out of steps or in conflict
    OUT_OF_STEPS = "out_of_steps"
    OUT_OF_TOKENS = "out_of_tokens"
    OUT_OF_TIME = "out_of_time"  # YMER_FACTORY_MAX_RUN_SECONDS
    LOST_WORKER = "lost_worker"  # the lease ran out (crash, restart, hang)
    PROVIDER = "provider"  # the model provider failed
    SANDBOX = "sandbox"  # the sandbox itself failed (not the command)
    RECONCILE = "reconcile"  # an outside change may or may not have happened
    ERROR = "error"  # anything else (a crash in Ymer, a bad configuration)


class RetryClass(enum.StrEnum):
    """Why a failed run may be tried again by itself."""

    LOST_WORKER = "lost_worker"
    PROVIDER = "provider"  # rate limited, overloaded or unreachable
    SANDBOX = "sandbox"


def can_move(old: str, new: str) -> bool:
    return old == new or new in EDGES.get(old, frozenset())


def move(run: Any, new: RunStatus | str) -> None:
    """Set ``run.status`` to ``new``, or raise :class:`InvalidTransition`."""
    value = new.value if isinstance(new, RunStatus) else new
    if not can_move(run.status, value):
        raise InvalidTransition(f"A build cannot go from {run.status} to {value}.")
    run.status = value


def is_terminal(status: str) -> bool:
    return status in TERMINAL


def backoff(attempt: int, base: int, cap: int) -> timedelta:
    """How long retry number ``attempt`` (2 for the first retry) waits: ``base``
    seconds, doubled for every retry before it, never more than ``cap``."""
    if base <= 0:
        return timedelta(0)
    return timedelta(seconds=min(cap, base * 2 ** max(0, attempt - 2)))
