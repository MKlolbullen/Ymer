"""The usage ledger: every model call of a build or a review role, reserved then settled
(roadmap YM-03-06).

Before a call goes out, a :class:`Meter` *reserves* tokens against the run's own cap and
the workspace's monthly budget, holding a row lock on the workspace while it adds up
what is used and what other calls have reserved. Builds running side by side (tasks of
one run, other runs, other workers, review roles) therefore cannot together reserve
more than is left: a call that finds nothing left is not sent. When the model answers,
the reservation is *settled* with what the call actually used (in the same transaction
that adds it to the run's tokens), which model version answered, and what that cost at
the model's configured price, with the price's source. A call that fails is *released*.

A reservation is at least ``YMER_FACTORY_CALL_RESERVE_TOKENS``, or more when the
conversation's last turn cost more, but never more than what is left: the last call
before a limit gets the remainder, and can use more than it reserved by at most its own
overrun. A reservation a crashed worker never settled stops counting after
``YMER_FACTORY_RESERVATION_TTL_SECONDS``; a run that ends releases its own at once.

Prices come from the model catalog (``ymer.ai.catalog.price_for``). An unknown price is
recorded as NULL and reported as unknown, never as zero; a total with unpriced calls in
it says so.
"""

import uuid
from collections.abc import Callable
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from ymer.ai.catalog import Price, price_for
from ymer.factory.budget import month_start, monthly_limit, used_this_month
from ymer.factory.runtime.protocol import AgentTurn, Usage
from ymer.models import AiUsage, UsageState, Workspace

# A reservation grows to the conversation's last turn times this, since every turn
# resends the whole conversation and so costs a little more than the one before.
GROWTH = 1.25


class BudgetExceeded(Exception):
    """No tokens left to reserve for the next call; ``scope`` is ``run`` or ``workspace``."""

    def __init__(self, message: str, scope: str) -> None:
        super().__init__(message)
        self.scope = scope


def _now() -> datetime:
    return datetime.now(UTC)


def open_reserved(
    session: Session,
    settings: Any,
    *,
    workspace_id: uuid.UUID | None = None,
    run_id: uuid.UUID | None = None,
) -> int:
    """Tokens reserved by calls still out (not settled, released or past the TTL)."""
    ttl = timedelta(seconds=settings.factory_reservation_ttl_seconds)
    query = select(func.coalesce(func.sum(AiUsage.reserved), 0)).where(
        AiUsage.state == UsageState.RESERVED.value, AiUsage.created_at >= _now() - ttl
    )
    if workspace_id is not None:
        query = query.where(AiUsage.workspace_id == workspace_id)
    if run_id is not None:
        query = query.where(AiUsage.run_id == run_id)
    return int(session.scalar(query) or 0)


def release_open(
    session: Session, *, run_id: uuid.UUID | None = None, ci_run_id: uuid.UUID | None = None
) -> None:
    """Release the reservations a run (or check run) still holds, when it ends."""
    query = update(AiUsage).where(AiUsage.state == UsageState.RESERVED.value)
    if run_id is not None:
        query = query.where(AiUsage.run_id == run_id)
    elif ci_run_id is not None:
        query = query.where(AiUsage.ci_run_id == ci_run_id)
    else:
        return
    session.execute(query.values(state=UsageState.RELEASED.value, settled_at=_now()))


@dataclass
class Meter:
    """Reserves and settles the model calls of one build run or one review role.

    ``run_cap`` is the run's own token cap (``None``: none), checked together with what
    the run's other calls have reserved. ``spent`` returns what the owner has already
    counted (the run's tokens): settled calls are in it, open reservations are not.
    """

    session: Session
    settings: Any
    workspace_id: uuid.UUID
    chat: Any
    role: str  # build or review
    factory_id: uuid.UUID | None = None
    run_id: uuid.UUID | None = None
    ci_run_id: uuid.UUID | None = None
    run_cap: int | None = None
    spent: Callable[[], int] = lambda: 0
    price: Price | None = field(default=None, init=False)

    def __post_init__(self) -> None:
        self.price = price_for(self.chat, self.settings)

    def reserve(self, last: int = 0) -> uuid.UUID:
        """Reserve for the next call and commit. Raises :class:`BudgetExceeded`."""
        want = max(self.settings.factory_call_reserve_tokens, int(last * GROWTH))
        session = self.session
        # One workspace at a time: every reservation in it waits for this lock, so two
        # calls never both see the same tokens as free.
        workspace = session.execute(
            select(Workspace).where(Workspace.id == self.workspace_id).with_for_update()
        ).scalar_one()
        amount = want
        if self.run_cap is not None and self.run_id is not None:
            left = (
                self.run_cap
                - self.spent()
                - open_reserved(session, self.settings, run_id=self.run_id)
            )
            if left <= 0:
                session.commit()  # let go of the lock
                raise BudgetExceeded(
                    f"The build used its budget of {self.run_cap:,} tokens.", "run"
                )
            amount = min(amount, left)
        limit = monthly_limit(workspace, self.settings)
        if limit > 0:
            used = used_this_month(session, self.workspace_id) + open_reserved(
                session, self.settings, workspace_id=self.workspace_id
            )
            left = limit - used
            if left <= 0:
                session.commit()  # let go of the lock
                raise BudgetExceeded(
                    "The workspace's monthly Factory budget is used up "
                    "(including what running builds have reserved).",
                    "workspace",
                )
            amount = min(amount, left)
        row = AiUsage(
            workspace_id=self.workspace_id,
            factory_id=self.factory_id,
            run_id=self.run_id,
            ci_run_id=self.ci_run_id,
            role=self.role,
            provider=str(getattr(self.chat, "name", "unknown"))[:40],
            model=str(getattr(self.chat, "model", "unknown"))[:200],
            catalog_id=getattr(self.chat, "catalog_id", None),
            state=UsageState.RESERVED.value,
            reserved=amount,
            input_tokens=0,
            output_tokens=0,
            cache_read_tokens=0,
            cache_write_tokens=0,
            weighted=0,
        )
        session.add(row)
        session.commit()  # visible to every other worker, and the lock is let go
        return row.id

    def settle(self, ticket: uuid.UUID, turn: AgentTurn) -> None:
        """Record what the call used and cost (the caller commits, with its tokens)."""
        row = self.session.get(AiUsage, ticket)
        if row is None:
            return
        usage = turn.usage or Usage(input=turn.tokens, reported=False)
        row.input_tokens = usage.input
        row.output_tokens = usage.output
        row.cache_read_tokens = usage.cache_read
        row.cache_write_tokens = usage.cache_write
        row.weighted = turn.tokens
        row.reported = usage.reported
        row.model_version = (turn.model_version or "")[:200] or None
        if self.price is not None:
            row.cost_usd = self.price.cost(
                input=usage.input,
                output=usage.output,
                cache_read=usage.cache_read,
                cache_write=usage.cache_write,
            )
            row.price_source = self.price.source
        row.state = UsageState.SETTLED.value
        row.settled_at = _now()

    def release(self, ticket: uuid.UUID) -> None:
        """The call failed: nothing was used (the caller commits)."""
        row = self.session.get(AiUsage, ticket)
        if row is not None and row.state == UsageState.RESERVED.value:
            row.state = UsageState.RELEASED.value
            row.settled_at = _now()


def metered_step(
    meter: "Meter | None",
    agent: Any,
    last: int,
    guard: Callable[[], AbstractContextManager[Any]] | None = None,
) -> tuple[AgentTurn, uuid.UUID | None]:
    """One step of ``agent`` with its reservation taken first. The caller settles the
    returned ticket with :meth:`Meter.settle`; a failed step's reservation is released
    here. ``guard`` serialises the database work when tasks run side by side."""
    guard = guard or nullcontext
    if meter is None:
        return agent.step(), None
    with guard():
        ticket = meter.reserve(last)
    try:
        return agent.step(), ticket
    except BaseException:
        with guard():
            meter.release(ticket)
            meter.session.commit()
        raise


# --- reporting -----------------------------------------------------------------------------


def _summary(rows: list[AiUsage]) -> dict[str, Any]:
    settled = [r for r in rows if r.state == UsageState.SETTLED.value]
    priced = [r for r in settled if r.cost_usd is not None]
    return {
        "calls": len(settled),
        "input_tokens": sum(r.input_tokens for r in settled),
        "output_tokens": sum(r.output_tokens for r in settled),
        "cache_read_tokens": sum(r.cache_read_tokens for r in settled),
        "cache_write_tokens": sum(r.cache_write_tokens for r in settled),
        "tokens": sum(r.weighted for r in settled),
        # Known costs only; ``cost_complete`` is False when some calls have no price.
        "cost_usd": round(sum(r.cost_usd or 0 for r in priced), 6) if priced else None,
        "unpriced_calls": len(settled) - len(priced),
        "cost_complete": len(priced) == len(settled),
        "estimated_calls": sum(1 for r in settled if r.reported is False),
        "reserved_open": sum(r.reserved for r in rows if r.state == UsageState.RESERVED.value),
    }


def usage_json(session: Session, *, run_id: uuid.UUID | None = None, ci_run_id=None) -> dict:
    """What one build (or check run) used and cost, from the ledger."""
    query = select(AiUsage)
    if run_id is not None:
        query = query.where(AiUsage.run_id == run_id)
    else:
        query = query.where(AiUsage.ci_run_id == ci_run_id)
    return _summary(list(session.scalars(query)))


def workspace_usage(session: Session, workspace_id: uuid.UUID) -> dict[str, Any]:
    """This month's model calls of a workspace's builds and reviews, per model."""
    rows = list(
        session.scalars(
            select(AiUsage).where(
                AiUsage.workspace_id == workspace_id, AiUsage.created_at >= month_start()
            )
        )
    )
    groups: dict[tuple, list[AiUsage]] = {}
    for row in rows:
        groups.setdefault((row.provider, row.model, row.catalog_id), []).append(row)
    models = []
    for (provider, model, catalog_id), items in sorted(groups.items(), key=lambda kv: kv[0]):
        sources = sorted({r.price_source for r in items if r.price_source})
        versions = sorted({r.model_version for r in items if r.model_version})
        models.append(
            {
                "provider": provider,
                "model": model,
                "catalog_id": catalog_id,
                "versions": versions,
                "price_sources": sources,
                "roles": sorted({r.role for r in items}),
                **_summary(items),
            }
        )
    return {"period_start": month_start().isoformat(), "models": models, **_summary(rows)}
