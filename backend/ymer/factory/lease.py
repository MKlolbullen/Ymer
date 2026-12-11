"""Leases on Factory build and check runs, so a crashed worker cannot block a project.

A worker that claims a run takes a lease on it: its own name, an expiry in database time,
and a fencing token that goes up by one each time the run is claimed or taken away.

While the run executes, :func:`holding` keeps the lease alive in two ways (it takes the
token the worker got when it claimed the run, never whatever is current, so a worker
that lost the run before it started cannot adopt someone else's lease):

- a heartbeat thread renews it every third of the lease, on its own connection, so a
  long sandbox command or model call does not let it run out. It stops renewing when
  the worker has committed nothing for ``stall_seconds``, so a stuck thread in a live
  process still loses the run;
- every commit the worker makes first checks, in the same transaction, that its token is
  still the current one (the fence). That check locks the run's row, so recovery cannot
  take the run away between the check and the commit.

When a worker crashes or hangs, its lease runs out and ``ymer.factory.recovery`` marks the
run failed and bumps the token. If the worker comes back, its next commit finds the token
changed and raises :class:`LeaseLost` instead of writing over what came after.

All times come from the database clock (``clock_timestamp()``), so workers on other hosts
with a skewed clock agree on when a lease ran out.
"""

import logging
import os
import socket
import threading
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta
from typing import Any

from sqlalchemy import Engine, Table, and_, event, func, or_, select, update
from sqlalchemy.orm import Session

log = logging.getLogger(__name__)

DEFAULT_LEASE_SECONDS = 90
# How often a heartbeat that watches for cancellation looks (see Heartbeat.watch).
CANCEL_POLL_SECONDS = 5.0
# Names this process in lease_owner, e.g. "worker-1:4242:5f2c9a1b".
WORKER_ID = f"{socket.gethostname()[:80]}:{os.getpid()}:{uuid.uuid4().hex[:8]}"

_FENCE = "ymer_factory_fence"
_LOST = "ymer_factory_lease_lost"
_BEAT = "ymer_factory_heartbeat"


class LeaseLost(Exception):
    """This worker no longer holds the run: it ran out and someone else took over."""


def lease_until(seconds: int) -> Any:
    return func.clock_timestamp() + timedelta(seconds=seconds)


def take_lease(row: Any, seconds: int = DEFAULT_LEASE_SECONDS) -> None:
    """Give the claiming worker the lease on a run or check run it has locked.

    Call it on a row selected FOR UPDATE (or one only this worker can see), before the
    commit that marks it running."""
    model = type(row)
    row.lease_owner = WORKER_ID
    row.lease_token = model.lease_token + 1
    row.lease_expires_at = lease_until(seconds)
    row.heartbeat_at = func.clock_timestamp()


def held_here(row: Any) -> bool:
    """Whether this process holds the lease on a freshly loaded run row.

    Recovery clears the owner and bumps the token in one commit, and a run row is
    claimed once only, so a row read in one statement either still shows this worker's
    claim (and its token, which the fence then checks) or shows it was taken away. A row
    never claimed at all (token 0: a test, or a run marked running by hand) counts too."""
    return row.lease_owner == WORKER_ID or (row.lease_owner is None and row.lease_token == 0)


_executing: set[tuple[str, uuid.UUID]] = set()
_executing_lock = threading.Lock()


@contextmanager
def executing_here(model: Any, row_id: uuid.UUID) -> Iterator[bool]:
    """Let one thread of this process execute a run at a time.

    Every thread in a process shares ``WORKER_ID``, so :func:`held_here` cannot tell two
    of them apart: if a run is dispatched twice (inline mode starts a thread per run, and
    recovery may start one again), both would pass it. Yields False to the second."""
    key = (model.__tablename__, row_id)
    with _executing_lock:
        mine = key not in _executing
        if mine:
            _executing.add(key)
    try:
        yield mine
    finally:
        if mine:
            with _executing_lock:
                _executing.discard(key)


def give_up_lease(row: Any) -> None:
    """Take a run away from whoever holds it (recovery, or a forced stop): the holder's
    next commit fails its fence."""
    model = type(row)
    row.lease_owner = None
    row.lease_expires_at = None
    row.lease_token = model.lease_token + 1


def expired(model: Any, seconds: int = DEFAULT_LEASE_SECONDS) -> Any:
    """SQL condition: the run's lease ran out. A run with no lease at all (marked running
    some other way) counts as expired once it has gone a whole lease without a sign of
    life."""
    now = func.clock_timestamp()
    last_seen = func.coalesce(model.heartbeat_at, model.started_at, model.created_at)
    return or_(
        model.lease_expires_at < now,
        and_(model.lease_expires_at.is_(None), last_seen < now - timedelta(seconds=seconds)),
    )


def _renew(
    table: Table, row_id: uuid.UUID, token: int, seconds: int, *, strict_expiry: bool = False
) -> Any:
    statement = update(table).where(table.c.id == row_id, table.c.lease_token == token)
    if strict_expiry:
        statement = statement.where(table.c.lease_expires_at > func.clock_timestamp())
    return statement.values(
        lease_expires_at=lease_until(seconds), heartbeat_at=func.clock_timestamp()
    )


class Heartbeat(threading.Thread):
    """Renews one lease every ``seconds / 3`` until stopped or the lease is gone.

    It renews only while the worker shows progress: when the worker has not committed
    anything for ``stall_seconds`` (a thread stuck somewhere, though its process lives),
    the heartbeat stops and lets the lease run out, so recovery can take the run."""

    def __init__(
        self,
        engine: Engine,
        table: Table,
        row_id: uuid.UUID,
        token: int,
        seconds: int,
        stall_seconds: float | None = None,
        *,
        strict_expiry: bool = False,
    ):
        super().__init__(name=f"factory-heartbeat-{row_id}", daemon=True)
        self.engine, self.table, self.row_id = engine, table, row_id
        self.token, self.seconds = token, seconds
        self.stall_seconds = stall_seconds
        self.strict_expiry = strict_expiry
        self.last_progress = time.monotonic()
        self.stopped = threading.Event()
        self.lost = threading.Event()
        self.stalled = threading.Event()
        # Cancellation (see watch): set when the row reaches one of these statuses or
        # the deadline passes, with the reason ("stop" or "deadline").
        self.cancel: threading.Event | None = None
        self.stop_statuses: tuple[str, ...] = ()
        self.deadline: float | None = None
        self.cancel_reason: str | None = None

    def progress(self) -> None:
        self.last_progress = time.monotonic()

    def watch(
        self,
        cancel: threading.Event,
        *,
        stop_statuses: tuple[str, ...] = (),
        deadline: float | None = None,
    ) -> None:
        """Set ``cancel`` when the run's status becomes one of ``stop_statuses`` (someone
        pressed Stop) or ``time.monotonic()`` passes ``deadline``, checked on every beat,
        so a long sandbox command or model call learns of it without waiting for the
        worker's next step."""
        self.cancel, self.stop_statuses, self.deadline = cancel, stop_statuses, deadline

    def _check_cancel(self, status: str | None) -> None:
        if self.cancel is None or self.cancel.is_set():
            return
        if status is not None and status in self.stop_statuses:
            self.cancel_reason = "stop"
        elif self.deadline is not None and time.monotonic() >= self.deadline:
            self.cancel_reason = "deadline"
        else:
            return
        log.info("%s %s cancelled (%s)", self.table.name, self.row_id, self.cancel_reason)
        self.cancel.set()

    def _interval(self) -> float:
        interval = max(self.seconds / 3, 0.2)
        if self.cancel is not None:
            # Look for a stop at least every few seconds, whatever the lease length.
            interval = min(interval, CANCEL_POLL_SECONDS)
        return interval

    def run(self) -> None:
        while not self.stopped.wait(self._interval()):
            if (
                self.stall_seconds is not None
                and time.monotonic() - self.last_progress > self.stall_seconds
            ):
                log.warning(
                    "%s %s made no progress for %.0fs; letting its lease run out",
                    self.table.name,
                    self.row_id,
                    self.stall_seconds,
                )
                self.stalled.set()
                return
            status = None
            try:
                with self.engine.begin() as conn:
                    statement = _renew(
                        self.table,
                        self.row_id,
                        self.token,
                        self.seconds,
                        strict_expiry=self.strict_expiry,
                    )
                    if "status" in self.table.c:
                        row = conn.execute(statement.returning(self.table.c.status)).first()
                        renewed, status = (0, None) if row is None else (1, row[0])
                    else:
                        renewed = conn.execute(statement).rowcount
            except Exception:  # noqa: BLE001 - a database hiccup; try again next beat
                log.warning("Heartbeat for %s %s failed", self.table.name, self.row_id)
                self._check_cancel(None)
                continue
            self._check_cancel(status)
            if renewed == 0:
                log.warning("Lease on %s %s was taken away", self.table.name, self.row_id)
                self.lost.set()
                return

    def stop(self) -> None:
        self.stopped.set()
        if self.is_alive() and threading.current_thread() is not self:
            self.join(timeout=5)


@contextmanager
def holding(
    session: Session,
    model: Any,
    row_id: uuid.UUID,
    token: int,
    *,
    seconds: int = DEFAULT_LEASE_SECONDS,
    stall_seconds: float | None = None,
) -> Iterator[Heartbeat]:
    """Run a block as the holder of lease ``token`` on a run: heartbeat plus fenced
    commits. ``token`` is the one this worker got when it claimed the run; if it is no
    longer current, :class:`LeaseLost` is raised at once and nothing runs."""
    table = model.__table__
    session.commit()
    session.info[_FENCE] = (table, row_id, token, seconds)
    session.info.pop(_LOST, None)
    bind = session.get_bind()
    # Its own connection from the pool, never the worker's (which may be mid-transaction).
    engine = bind if isinstance(bind, Engine) else bind.engine
    beat = Heartbeat(engine, table, row_id, token, seconds, stall_seconds)
    session.info[_BEAT] = beat
    try:
        session.execute(select(table.c.id).where(table.c.id == row_id))
        session.commit()  # the fence checks the token before anything runs
        beat.start()
        yield beat
    finally:
        beat.stop()
        session.info.pop(_FENCE, None)
        session.info.pop(_LOST, None)
        session.info.pop(_BEAT, None)


def check_lease(session: Session) -> None:
    """Raise :class:`LeaseLost` now, without committing, if this worker's lease is gone.

    For a step with effects outside the database (a connector call): the renewal also
    locks the run row until the next commit, so recovery cannot take the run meanwhile.
    Does nothing outside :func:`holding`.
    """
    _check_fence(session)


@event.listens_for(Session, "before_commit")
def _check_fence(session: Session) -> None:
    fence = session.info.get(_FENCE)
    if fence is None:
        return
    table, row_id, token, seconds = fence
    if not session.info.get(_LOST):
        if session.execute(_renew(table, row_id, token, seconds)).rowcount == 1:
            if (beat := session.info.get(_BEAT)) is not None:
                beat.progress()
            return
        session.info[_LOST] = True
    raise LeaseLost(f"{table.name} {row_id}: lease {token} is no longer current")
