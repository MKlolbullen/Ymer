"""Recovering Factory runs whose worker crashed or hung.

A build or check run stays ``running`` only while its worker holds a live lease (see
``ymer.factory.lease``). :func:`recover_stale` finds runs whose lease ran out and:

1. takes the run away (bumps its fencing token) and marks it failed, or stopped when
   someone had asked it to stop, with a message saying the worker stopped responding
   (all of it in one transaction per run);
2. puts the task the build was working on back to To do;
3. queues the run again as a new attempt, at most ``factory_run_retries`` times in a row,
   so the project carries on by itself instead of staying blocked.

The worker loop calls it on every poll, and the Factory API calls it for one factory on
every request, so recovery also happens where builds run inline in the web process.
It works in its own session, so it never commits half of someone else's request.
"""

import logging
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ymer.config import Settings
from ymer.db import SessionLocal
from ymer.factory.lease import expired, give_up_lease
from ymer.models import (
    ACTIVE_RUN_STATUSES,
    CiStatus,
    CiTrigger,
    FactoryCiRun,
    FactoryProject,
    FactoryRun,
    FactoryRunEvent,
    FactoryStage,
    RunStatus,
)

log = logging.getLogger(__name__)

LOST_BUILD = "The worker running this build stopped responding (it crashed or was restarted)."
LOST_CHECKS = "The worker running these checks stopped responding (it crashed or was restarted)."
BUILDABLE = {FactoryStage.PLANNED.value, FactoryStage.BUILT.value, FactoryStage.RELEASED.value}


@dataclass
class Recovered:
    builds: list[uuid.UUID] = field(default_factory=list)  # runs taken away
    checks: list[uuid.UUID] = field(default_factory=list)
    build_retries: list[uuid.UUID] = field(default_factory=list)  # queued again
    check_retries: list[uuid.UUID] = field(default_factory=list)

    def __bool__(self) -> bool:
        return bool(self.builds or self.checks)


def _now() -> datetime:
    return datetime.now(UTC)


def recover_stale(settings: Settings, *, factory_id: uuid.UUID | None = None) -> Recovered:
    """Take back every run (of one factory, or all) whose lease ran out.

    Each run is recovered in one transaction: its new status, the token bump that fences
    out the old worker, the task reset, the retry and the log line commit together, so a
    recovery that dies halfway leaves the run to be recovered again next time."""
    out = Recovered()
    seconds = settings.factory_lease_seconds
    # A session of its own (not the request's or the worker's scoped one).
    with SessionLocal() as session:
        builds = select(FactoryRun.id).where(
            FactoryRun.status.in_((RunStatus.RUNNING.value, RunStatus.STOPPING.value)),
            expired(FactoryRun, seconds),
        )
        checks = select(FactoryCiRun.id).where(
            FactoryCiRun.status == CiStatus.RUNNING.value, expired(FactoryCiRun, seconds)
        )
        if factory_id is not None:
            builds = builds.where(FactoryRun.factory_id == factory_id)
            checks = checks.where(FactoryCiRun.factory_id == factory_id)
        stale_runs = list(session.scalars(builds))
        stale_checks = list(session.scalars(checks))
        session.rollback()
        for run_id in stale_runs:
            try:
                retry = _recover_build(session, run_id, settings)
            except Exception:
                session.rollback()
                log.exception("Could not recover Factory run %s", run_id)
                continue
            if retry is False:
                continue  # alive after all, or someone else recovered it
            log.warning("Factory run %s: worker stopped responding; recovered", run_id)
            out.builds.append(run_id)
            if retry is not None:
                out.build_retries.append(retry)
        for ci_id in stale_checks:
            try:
                retry = _recover_checks(session, ci_id, settings)
            except Exception:
                session.rollback()
                log.exception("Could not recover Factory checks %s", ci_id)
                continue
            if retry is False:
                continue
            log.warning("Factory checks %s: worker stopped responding; recovered", ci_id)
            out.checks.append(ci_id)
            if retry is not None:
                out.check_retries.append(retry)
    return out


def orphaned_queued(
    settings: Settings, *, factory_id: uuid.UUID | None = None
) -> tuple[list[uuid.UUID], list[uuid.UUID]]:
    """Builds and checks still queued a whole lease after they were queued. In inline
    mode every queued run gets its thread at once, so these lost theirs (the process
    stopped first); the caller starts them again. Claiming is atomic, so a run that was
    only slow to start is never run twice."""
    since = func.clock_timestamp() - timedelta(seconds=settings.factory_lease_seconds)
    with SessionLocal() as session:
        builds = select(FactoryRun.id).where(
            FactoryRun.status == RunStatus.QUEUED.value, FactoryRun.created_at < since
        )
        checks = select(FactoryCiRun.id).where(
            FactoryCiRun.status == CiStatus.QUEUED.value, FactoryCiRun.created_at < since
        )
        if factory_id is not None:
            builds = builds.where(FactoryRun.factory_id == factory_id)
            checks = checks.where(FactoryCiRun.factory_id == factory_id)
        return list(session.scalars(builds)), list(session.scalars(checks))


def _lock_stale(session: Session, model, row_id: uuid.UUID, statuses, seconds: int):
    # SKIP LOCKED: a worker that is committing right now holds its run's row, and a
    # worker that can commit is alive. Its run is looked at again next time.
    return session.scalars(
        select(model)
        .where(model.id == row_id, model.status.in_(statuses), expired(model, seconds))
        .with_for_update(skip_locked=True)
        .execution_options(populate_existing=True)
    ).first()


def _add_event(session: Session, run: FactoryRun, kind: str, title: str, detail: str | None):
    """A log line, in the caller's transaction (log_event commits on its own)."""
    seq = session.scalar(
        select(func.max(FactoryRunEvent.seq)).where(FactoryRunEvent.run_id == run.id)
    )
    session.add(
        FactoryRunEvent(
            run_id=run.id, seq=(seq or 0) + 1, kind=kind, title=title[:500], detail=detail
        )
    )


def _active_build(session: Session, factory_id: uuid.UUID) -> bool:
    return (
        session.scalar(
            select(FactoryRun.id)
            .where(
                FactoryRun.factory_id == factory_id,
                FactoryRun.status.in_(ACTIVE_RUN_STATUSES),
            )
            .limit(1)
        )
        is not None
    )


def _recover_build(
    session: Session, run_id: uuid.UUID, settings: Settings
) -> uuid.UUID | None | bool:
    """Recover one build; returns its retry's id, None (no retry) or False (not stale)."""
    from ymer.factory.build import IN_PROGRESS, TO_DO, read_tasks, set_task_status

    active = (RunStatus.RUNNING.value, RunStatus.STOPPING.value)
    run = _lock_stale(session, FactoryRun, run_id, active, settings.factory_lease_seconds)
    if run is None:
        session.rollback()
        return False
    give_up_lease(run)  # from the commit below on, the old worker is fenced out
    run.finished_at = _now()
    if run.status == RunStatus.STOPPING.value:
        run.status = RunStatus.STOPPED.value
        run.summary = "Stopped by a person (the build had stopped responding)."
    else:
        run.status = RunStatus.FAILED.value
        run.error = LOST_BUILD
    session.flush()

    project = session.get(FactoryProject, run.factory_id)
    tasks: list[dict] = []
    if project is not None and project.tasks_page_id is not None:
        tasks = read_tasks(session, project.tasks_page_id)
        # One build at a time per factory, so whatever is In progress was this build's.
        for task in tasks:
            if task["status"] == IN_PROGRESS:
                set_task_status(session, project.tasks_page_id, task["row_id"], TO_DO)
                task["status"] = TO_DO

    retry = None
    if (
        run.status == RunStatus.FAILED.value
        and run.attempt <= settings.factory_run_retries
        and project is not None
        and project.stage in BUILDABLE
        and tasks
        and not _active_build(session, run.factory_id)
    ):
        context = {**run.context, "tasks": tasks}
        if context.get("max_tokens") is not None:
            context["max_tokens"] = max(0, int(context["max_tokens"]) - run.tokens)
        retry = FactoryRun(
            factory_id=run.factory_id,
            status=RunStatus.QUEUED.value,
            started_by_id=run.started_by_id,
            context=context,
            tasks_total=len(tasks),
            tasks_done=sum(t["status"] == "Done" for t in tasks),
            attempt=run.attempt + 1,
            retry_of_id=run.id,
        )
        session.add(retry)
        session.flush()
        run.error = f"{LOST_BUILD} It was started again automatically."
    if run.status == RunStatus.STOPPED.value:
        _add_event(session, run, "finish", "Build stopped", run.summary)
    else:
        _add_event(session, run, "finish", "Build failed", run.error)
    session.commit()
    return retry.id if retry is not None else None


def _recover_checks(
    session: Session, ci_id: uuid.UUID, settings: Settings
) -> uuid.UUID | None | bool:
    """Recover one check run; returns its retry's id, None (no retry) or False."""
    from ymer.factory.ci import ACTIVE_CI, queue_ci, record_history

    ci = _lock_stale(
        session, FactoryCiRun, ci_id, (CiStatus.RUNNING.value,), settings.factory_lease_seconds
    )
    if ci is None:
        session.rollback()
        return False
    give_up_lease(ci)
    ci.status, ci.summary, ci.finished_at = CiStatus.ERROR.value, LOST_CHECKS, _now()
    session.flush()

    project = session.get(FactoryProject, ci.factory_id)
    retry = None
    busy = session.scalar(
        select(FactoryCiRun.id)
        .where(FactoryCiRun.factory_id == ci.factory_id, FactoryCiRun.status.in_(ACTIVE_CI))
        .limit(1)
    )
    # A build running now queues fresh checks of its own when it passes, so these are
    # only retried when nothing else is running.
    if (
        project is not None
        and ci.attempt <= settings.factory_run_retries
        and busy is None
        and not _active_build(session, ci.factory_id)
    ):
        new = queue_ci(
            session,
            project,
            trigger=CiTrigger(ci.trigger),
            run_id=ci.run_id,
            user_id=ci.started_by_id,
            stack_pack=ci.stack_pack,
        )
        new.attempt, new.retry_of_id = ci.attempt + 1, ci.id
        ci.summary = f"{LOST_CHECKS} They were started again as checks #{new.number}."
        retry = new.id
    if project is not None:
        try:
            with session.begin_nested():
                record_history(session, project, ci)
        except Exception:
            log.exception("Could not add checks %s to the history database", ci.id)
    if ci.run_id is not None:
        build = session.get(FactoryRun, ci.run_id)
        if build is not None:
            _add_event(session, build, "checks", f"Checks #{ci.number} could not run", ci.summary)
    session.commit()
    return retry
