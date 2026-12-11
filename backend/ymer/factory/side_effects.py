"""Changes a build makes outside Ymer, made at most once (roadmap YM-02-03).

A connector tool that is not read-only (``Effect.EXTERNAL_WRITE``) can change something
in another service: open an issue, write a file, post a message. A build that is retried
(its worker died, the provider was overloaded) replays the task from its last
checkpoint, and the agent will often ask for the same change again. This ledger makes
sure the service sees it once:

1. Before the call, a row is written and committed, keyed by the chain of retries (the
   first run's id), the task, the connector, the tool and the call's input (sha256), with
   status ``pending``. The key is unique, so two workers cannot both send it.
2. After the call, the row becomes ``done`` (with what the service answered, clipped and
   redacted) or ``failed`` (the service answered with an error, so nothing happened).
3. A retry that asks for a change already ``done`` gets the recorded answer back without
   calling the service. One still ``pending`` means the earlier attempt died between
   sending and hearing back: nobody knows whether the change happened. The call is not
   sent again; the run fails with end reason ``reconcile`` and the build page asks a
   person to check the service and mark the change as made or not made
   (``POST /side-effects/<id>``). Then the build can be started again: a change marked
   made is answered from the ledger, one marked not made is sent.

Read-only tools are never recorded: repeating a read changes nothing.
"""

import hashlib
import json
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ymer.factory.redact import redact
from ymer.models import FactoryRun, FactorySideEffect, SideEffectStatus

RESULT_CHARS = 20_000


class ReconcileRequired(Exception):
    """An outside change from an earlier attempt may or may not have happened."""

    def __init__(self, effect: FactorySideEffect) -> None:
        super().__init__(
            f"An earlier attempt of this build asked {effect.connector} to run {effect.tool} "
            "and stopped before it heard back, so Ymer does not know whether that change "
            "was made. Check the service, mark the change as made or not made on the build "
            "page, then start the build again."
        )
        self.effect_id = effect.id


@dataclass
class Prior:
    """What the ledger says about a call before it is sent."""

    effect: FactorySideEffect
    replay: str | None  # the recorded answer of a change already made


def digest(value: object) -> str:
    body = json.dumps(value, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(body.encode()).hexdigest()


def root_run_id(run: FactoryRun) -> uuid.UUID:
    root = (run.context or {}).get("root_run")
    return uuid.UUID(root) if root else run.id


def begin(
    session: Session,
    run: FactoryRun,
    *,
    task_key: int | None,
    connector: str,
    tool: str,
    arguments: dict,
) -> Prior:
    """Record a call as pending (committed before it is sent), or return what an earlier
    attempt recorded. Raises :class:`ReconcileRequired` for a call left pending."""
    input_digest = digest(arguments)
    key = digest([task_key, connector, tool, input_digest])
    root = root_run_id(run)
    found = session.scalars(
        select(FactorySideEffect)
        .where(FactorySideEffect.root_run_id == root, FactorySideEffect.key == key)
        .with_for_update()
    ).first()
    if found is not None:
        if found.status in (SideEffectStatus.DONE.value, SideEffectStatus.CONFIRMED.value):
            return Prior(found, found.result or "The change was made by an earlier attempt.")
        if found.status == SideEffectStatus.PENDING.value:
            raise ReconcileRequired(found)
        # failed or not_done: nothing happened, so it may be sent (again).
        found.status = SideEffectStatus.PENDING.value
        found.run_id, found.finished_at = run.id, None
        session.commit()
        return Prior(found, None)
    effect = FactorySideEffect(
        factory_id=run.factory_id,
        root_run_id=root,
        run_id=run.id,
        key=key,
        task_key=task_key,
        connector=connector,
        tool=tool,
        input_digest=input_digest,
        status=SideEffectStatus.PENDING.value,
    )
    session.add(effect)
    try:
        session.commit()
    except IntegrityError:
        # Another worker recorded the same call first: whatever it is doing, it is not ours.
        session.rollback()
        raise
    return Prior(effect, None)


def finish(session: Session, effect: FactorySideEffect, *, ok: bool, result: str) -> None:
    effect.status = SideEffectStatus.DONE.value if ok else SideEffectStatus.FAILED.value
    effect.result = (redact(result) or "")[:RESULT_CHARS]
    effect.finished_at = datetime.now(UTC)
    session.commit()


def resolve(effect: FactorySideEffect, *, made: bool, user_id: uuid.UUID) -> None:
    """A person checked a pending change by hand."""
    effect.status = (SideEffectStatus.CONFIRMED if made else SideEffectStatus.NOT_DONE).value
    effect.resolved_by_id = user_id
    effect.finished_at = datetime.now(UTC)
    if made and not effect.result:
        effect.result = "A person confirmed this change was made."


def effect_json(effect: FactorySideEffect) -> dict:
    return {
        "id": str(effect.id),
        "run_id": str(effect.run_id) if effect.run_id else None,
        "task_key": effect.task_key,
        "connector": effect.connector,
        "tool": effect.tool,
        "status": effect.status,
        "created_at": effect.created_at.isoformat() if effect.created_at else None,
        "finished_at": effect.finished_at.isoformat() if effect.finished_at else None,
    }
