"""A build's log: append-only, numbered, redacted lines (roadmap YM-02-06).

Every line (``FactoryRunEvent``) carries its run, the task of the run's plan and the
attempt it is about (when it is about one), a number that goes up by one per run, and
its time. Lines are written once: the database refuses updates (migration 0035).

- **Numbering.** The next number comes from the run's own counter
  (``factory_runs.event_seq``), taken with one ``UPDATE ... RETURNING``, so the worker,
  its task threads and recovery can never pick the same number, and numbers are never
  reused even after old lines are pruned.
- **Replay.** The page asks for the lines after the last number it has
  (``GET /runs/<id>?after=<seq>``); after a lost connection it asks again from there and
  gets what it missed, in order.
- **Redaction.** Titles and details go through ``ymer.factory.redact`` before they are
  stored, so no secret Ymer holds, and nothing shaped like a credential, reaches the log.
- **Retention.** :func:`prune` deletes the details of finished runs after
  ``YMER_FACTORY_EVENT_RETENTION_DAYS`` (0 keeps them forever). The first and last lines
  of each run (how it started and how it ended) are kept.
"""

import logging
import uuid
from datetime import timedelta

from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from ymer.factory.redact import redact
from ymer.models import ACTIVE_RUN_STATUSES, FactoryRun, FactoryRunEvent
from ymer.text import storable_text

log = logging.getLogger(__name__)

TITLE_CHARS = 500
DETAIL_CHARS = 40_000
# Kept by retention: how a run started, and how it ended.
KEPT_KINDS = ("start", "finish", "retry", "reconcile")


def next_seq(session: Session, run_id: uuid.UUID) -> int:
    return session.execute(
        update(FactoryRun)
        .where(FactoryRun.id == run_id)
        .values(event_seq=FactoryRun.event_seq + 1)
        .returning(FactoryRun.event_seq)
        .execution_options(synchronize_session=False)
    ).scalar_one()


def add_event(
    session: Session,
    run_id: uuid.UUID,
    kind: str,
    title: str,
    detail: str | None = None,
    *,
    task_key: int | None = None,
    attempt_id: uuid.UUID | None = None,
) -> FactoryRunEvent:
    """Add a line in the caller's transaction (it commits it, or not)."""
    # What a command printed is text from outside (a test may dump a binary file):
    # without what PostgreSQL cannot store, or the line would fail to save. That comes
    # out before secrets do: one with NUL between its letters (UTF-16 output) matches
    # nothing until then, and would be left readable once they are gone.
    title = redact(storable_text(title or "")) or ""
    if detail is not None:
        detail = redact(storable_text(detail)) or ""
        if len(detail) > DETAIL_CHARS:
            detail = detail[:DETAIL_CHARS] + "\n… [cut]"
    event = FactoryRunEvent(
        run_id=run_id,
        seq=next_seq(session, run_id),
        kind=kind[:20],
        title=title[:TITLE_CHARS],
        detail=detail,
        task_key=task_key,
        attempt_id=attempt_id,
    )
    session.add(event)
    return event


def prune(session: Session, days: int) -> int:
    """Delete the lines of runs that finished more than ``days`` ago, except each run's
    first and last lines and those of kinds in ``KEPT_KINDS``. Returns how many went."""
    if days <= 0:
        return 0
    cutoff = func.clock_timestamp() - timedelta(days=days)
    old_runs = select(FactoryRun.id).where(
        FactoryRun.status.not_in(ACTIVE_RUN_STATUSES),
        FactoryRun.finished_at.is_not(None),
        FactoryRun.finished_at < cutoff,
    )
    bounds = (
        select(
            FactoryRunEvent.run_id.label("run_id"),
            func.min(FactoryRunEvent.seq).label("lo"),
            func.max(FactoryRunEvent.seq).label("hi"),
        )
        .where(FactoryRunEvent.run_id.in_(old_runs))
        .group_by(FactoryRunEvent.run_id)
        .subquery()
    )
    statement = (
        delete(FactoryRunEvent)
        .where(
            FactoryRunEvent.run_id == bounds.c.run_id,
            FactoryRunEvent.seq != bounds.c.lo,
            FactoryRunEvent.seq != bounds.c.hi,
            FactoryRunEvent.kind.not_in(KEPT_KINDS),
        )
        .execution_options(synchronize_session=False)
    )
    count = session.execute(statement).rowcount or 0
    session.commit()
    if count:
        log.info("Pruned %d Factory log line(s) older than %d days", count, days)
    return count
