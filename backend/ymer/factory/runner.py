"""Starting build runs and checks: in the worker process, or in a thread for development.

A build that passes is followed by its checks in the same thread, and checks that fail
with auto-fix on are followed by the fix build, and so on, until something passes, the
auto-fix limit is reached, or a run is stopped.
"""

import logging
import threading
import uuid

from flask import Flask

from ymer.app import settings_for
from ymer.factory.apps import AppHost, build_apphost
from ymer.factory.build import claim_next_run, execute_run
from ymer.factory.ci import after_build, claim_ci, claim_next_ci, execute_ci
from ymer.factory.recovery import (
    Recovered,
    orphaned_queued,
    recover_stale,
    release_due_retries,
)
from ymer.factory.sandbox import Sandbox, build_sandbox

log = logging.getLogger(__name__)


def sandbox_for(app: Flask) -> Sandbox | None:
    if "ymer_factory_sandbox" not in app.extensions:
        app.extensions["ymer_factory_sandbox"] = build_sandbox(settings_for(app))
    return app.extensions["ymer_factory_sandbox"]


def apphost_for(app: Flask) -> AppHost | None:
    """Where built apps' own containers are built and run (one per process)."""
    if "ymer_factory_apphost" not in app.extensions:
        app.extensions["ymer_factory_apphost"] = build_apphost(settings_for(app))
    return app.extensions["ymer_factory_apphost"]


def _lease(app: Flask) -> int:
    return settings_for(app).factory_lease_seconds


def recover(app: Flask, factory_id: uuid.UUID | None = None) -> Recovered:
    """Take back runs whose worker stopped responding (all, or one factory's). In inline
    mode, start the retries it queued in threads, since no worker will pick them up, and
    any queued run whose thread never started (the process stopped first).
    Call it inside an app context."""
    settings = settings_for(app)
    try:
        found = recover_stale(settings, factory_id=factory_id)
    except Exception:  # noqa: BLE001 - recovery must never break a request or a worker
        log.exception("Recovering stale Factory runs failed")
        return Recovered()
    try:
        # Build retries wait out their backoff in retry_wait; queue those that are due.
        due = release_due_retries(factory_id)
    except Exception:  # noqa: BLE001
        log.exception("Queueing Factory build retries failed")
        due = []
    if not settings.factory_run_inline:
        return found  # the workers pick up the retries
    try:
        builds, checks = orphaned_queued(settings, factory_id=factory_id)
    except Exception:  # noqa: BLE001
        log.exception("Looking for queued Factory runs without a thread failed")
        builds, checks = [], []
    for run_id in dict.fromkeys([*due, *builds]):
        start_inline(app, run_id)
    for ci_id in dict.fromkeys([*found.check_retries, *checks]):
        start_checks_inline(app, ci_id)
    return found


def _claim_run(session, run_id: uuid.UUID, lease_seconds: int) -> bool:
    from sqlalchemy import select

    from ymer.factory.build import now
    from ymer.factory.lease import take_lease
    from ymer.factory.states import move
    from ymer.models import FactoryRun, RunStatus

    run = session.scalars(
        select(FactoryRun)
        .where(FactoryRun.id == run_id, FactoryRun.status == RunStatus.QUEUED.value)
        .with_for_update(skip_locked=True)
    ).first()
    if run is None:
        session.rollback()
        return False
    move(run, RunStatus.RUNNING)
    run.started_at = now()
    take_lease(run, lease_seconds)
    session.commit()
    return True


def run_now(app: Flask, run_id: uuid.UUID) -> None:
    """Execute one build in this thread (the worker, an inline thread, or a test), then
    its checks, then any fix build the checks started."""
    from ymer.ai import get_ai
    from ymer.db import db_session

    with app.app_context():
        try:
            next_run: uuid.UUID | None = run_id
            while next_run is not None:
                ran = execute_run(
                    db_session,
                    next_run,
                    chat=get_ai().chat,
                    sandbox=sandbox_for(app),
                    settings=settings_for(app),
                )
                # Only the call that ran the build queues its checks, so a duplicate
                # dispatch that returns as the build passes cannot queue a second set.
                ci_id = after_build(db_session, next_run) if ran else None
                next_run = None
                if ci_id is not None and claim_ci(db_session, ci_id, _lease(app)):
                    fix = execute_ci(
                        db_session,
                        ci_id,
                        sandbox=sandbox_for(app),
                        settings=settings_for(app),
                        apphost=apphost_for(app),
                    )
                    if fix is not None and _claim_run(db_session, fix, _lease(app)):
                        log.info("Factory checks failed; fix build %s started", fix)
                        next_run = fix
        finally:
            db_session.remove()


def check_now(app: Flask, ci_id: uuid.UUID) -> None:
    """Run one queued check run in this thread, and the fix build it may start."""
    from ymer.db import db_session

    with app.app_context():
        try:
            if not claim_ci(db_session, ci_id, _lease(app)):
                return
            fix = execute_ci(
                db_session,
                ci_id,
                sandbox=sandbox_for(app),
                settings=settings_for(app),
                apphost=apphost_for(app),
            )
            claimed = fix is not None and _claim_run(db_session, fix, _lease(app))
        finally:
            db_session.remove()
    if claimed:
        run_now(app, fix)


def start_checks_inline(app: Flask, ci_id: uuid.UUID) -> None:
    thread = threading.Thread(
        target=check_now, args=(app, ci_id), name=f"factory-checks-{ci_id}", daemon=True
    )
    thread.start()


def start_inline(app: Flask, run_id: uuid.UUID) -> None:
    """Development mode: run the build in a background thread of the web process."""
    thread = threading.Thread(
        target=run_now, args=(app, run_id), name=f"factory-run-{run_id}", daemon=True
    )
    thread.start()


def preview_now(app: Flask, preview_id: uuid.UUID) -> None:
    """Build and start one live preview in this thread (the worker, or a thread)."""
    from ymer.db import db_session
    from ymer.factory import previews

    with app.app_context():
        try:
            previews.execute(db_session, preview_id, apphost_for(app), settings_for(app))
        except Exception:  # noqa: BLE001 - one broken preview must not stop the worker
            log.exception("Factory preview %s crashed", preview_id)
            db_session.rollback()
            row = db_session.get(previews.FactoryPreview, preview_id)
            if row is not None and row.status in previews.ACTIVE_PREVIEW_STATUSES:
                row.error = "Starting the preview crashed. The server log has the details."
                previews._ended(row, "failed", previews.PreviewStatus.FAILED)
                db_session.commit()
        finally:
            db_session.remove()


def start_preview_inline(app: Flask, preview_id: uuid.UUID) -> None:
    thread = threading.Thread(
        target=preview_now,
        args=(app, preview_id),
        name=f"factory-preview-{preview_id}",
        daemon=True,
    )
    thread.start()


_last_reap = 0.0
REAP_SECONDS = 30


def reap_previews(app: Flask, *, strays: bool = False, force: bool = False) -> None:
    """Stop idle and expired previews (at most every REAP_SECONDS unless ``force``)."""
    global _last_reap
    import time

    from ymer.db import db_session
    from ymer.factory import previews

    if not force and time.monotonic() - _last_reap < REAP_SECONDS:
        return
    _last_reap = time.monotonic()
    with app.app_context():
        try:
            previews.reap(db_session, apphost_for(app), settings_for(app), strays=strays)
        except Exception:  # noqa: BLE001
            log.exception("Stopping idle Factory previews failed")
            db_session.rollback()
        finally:
            db_session.remove()


def work_previews_once(app: Flask) -> bool:
    """Stop idle and expired previews, then build and start the next queued one. The
    worker runs this in a thread of its own, so a preview never waits behind a build."""
    from ymer.db import db_session
    from ymer.factory import previews

    reap_previews(app, strays=True)
    with app.app_context():
        try:
            preview_id = previews.claim_next(db_session)
        finally:
            db_session.remove()
    if preview_id is None:
        return False
    log.info("Factory preview %s started", preview_id)
    preview_now(app, preview_id)
    return True


_last_prune = 0.0
PRUNE_SECONDS = 3600


def prune_events(app: Flask, *, force: bool = False) -> int:
    """Delete old finished builds' log details (YMER_FACTORY_EVENT_RETENTION_DAYS), at
    most every PRUNE_SECONDS unless ``force``."""
    global _last_prune
    import time

    from ymer.db import db_session
    from ymer.factory.events import prune

    if not force and time.monotonic() - _last_prune < PRUNE_SECONDS:
        return 0
    _last_prune = time.monotonic()
    with app.app_context():
        try:
            return prune(db_session, settings_for(app).factory_event_retention_days)
        except Exception:  # noqa: BLE001 - pruning must never stop the worker
            log.exception("Pruning old Factory log lines failed")
            db_session.rollback()
            return 0
        finally:
            db_session.remove()


def work_once(app: Flask) -> bool:
    """Recover runs whose worker stopped responding, then claim and execute the next
    queued build, else the next queued checks. False when both queues were empty."""
    from ymer.db import db_session

    prune_events(app)
    with app.app_context():
        recover(app)
        try:
            run_id = claim_next_run(db_session, _lease(app))
            ci_id = None if run_id is not None else claim_next_ci(db_session, _lease(app))
        finally:
            db_session.remove()
    if run_id is not None:
        log.info("Factory run %s started", run_id)
        run_now(app, run_id)
        return True
    if ci_id is not None:
        log.info("Factory checks %s started", ci_id)
        _run_claimed_checks(app, ci_id)
        return True
    return False


def _run_claimed_checks(app: Flask, ci_id: uuid.UUID) -> None:
    from ymer.db import db_session

    with app.app_context():
        try:
            fix = execute_ci(
                db_session,
                ci_id,
                sandbox=sandbox_for(app),
                settings=settings_for(app),
                apphost=apphost_for(app),
            )
            claimed = fix is not None and _claim_run(db_session, fix, _lease(app))
        finally:
            db_session.remove()
    if claimed:
        run_now(app, fix)


# --- deploys -------------------------------------------------------------------------------


def deploy_targets_for(app: Flask):
    """The deploy targets (ymer.factory.deploy), built per process; tests replace them."""
    if "ymer_factory_deploy_targets" not in app.extensions:
        from ymer.factory.deploy import default_targets

        app.extensions["ymer_factory_deploy_targets"] = default_targets(
            settings_for(app), lambda: apphost_for(app)
        )
    return app.extensions["ymer_factory_deploy_targets"]


def deploy_now(app: Flask, deployment_id) -> None:
    """Deploy one release in this thread (the worker, or a thread in development), then
    the ones that wait behind it for the same factory. ``deployment_id`` is a claim from
    ``deploy.claim_next``, or a queued deployment's id to claim here."""
    held = deployment_id
    while held is not None:
        factory_id = _deploy_one(app, held)
        if factory_id is None:
            return
        held = _claim_waiting(app, factory_id)
        if held is not None:
            log.info("Factory deploy %s started", held.deployment_id)


def _claim_waiting(app: Flask, factory_id: uuid.UUID):
    """Claim the deploy that waited behind the one just done (None when there is none or
    another worker got it first)."""
    from ymer.db import db_session
    from ymer.factory import deploy

    with app.app_context():
        try:
            return deploy.claim_next(db_session, factory_id, seconds=_lease(app))
        except Exception:  # noqa: BLE001
            log.exception("Claiming the next Factory deploy failed")
            return None
        finally:
            db_session.remove()


def _deploy_one(app: Flask, held) -> uuid.UUID | None:
    """Run one deploy; returns its factory's id."""
    from ymer.db import db_session
    from ymer.factory import deploy, lease
    from ymer.models import DeployStatus, FactoryDeployment

    with app.app_context():
        if not isinstance(held, deploy.Claim):
            held = deploy.claim(db_session, held, seconds=_lease(app))
            if held is None:
                db_session.remove()
                return None
        deployment_id = held.deployment_id
        try:
            deploy.execute(db_session, held, deploy_targets_for(app), settings_for(app))
        except Exception:  # noqa: BLE001 - one broken deploy must not stop the worker
            log.exception("Factory deploy %s crashed", deployment_id)
            db_session.rollback()
            row = db_session.get(FactoryDeployment, deployment_id, with_for_update=True)
            if (
                row is not None
                and row.status == DeployStatus.DEPLOYING.value
                and row.lease_token == held.token
                and row.lease_owner == lease.WORKER_ID
            ):
                row.error = "The deploy crashed. The server log has the details."
                row.status, row.stopped_at = DeployStatus.FAILED.value, deploy.now()
                row.stop_reason = (
                    deploy.RECONCILE_REQUIRED
                    if row.kind == "ssh" and row.stop_reason == deploy.CUTOVER_PENDING
                    else "failed"
                )
                lease.give_up_lease(row)
                db_session.commit()
        try:
            row = db_session.get(FactoryDeployment, deployment_id)
            return row.factory_id if row is not None else None
        finally:
            db_session.remove()


def start_deploy_inline(app: Flask, deployment_id: uuid.UUID) -> None:
    thread = threading.Thread(
        target=deploy_now,
        args=(app, deployment_id),
        name=f"factory-deploy-{deployment_id}",
        daemon=True,
    )
    thread.start()


_last_deploy_check = 0.0


def check_deploys(app: Flask, *, force: bool = False) -> None:
    """Fail deploys whose worker vanished (and remove what they started), retry failed
    clean-ups, and look up again where hosted apps answer (at most every REAP_SECONDS
    unless ``force``)."""
    global _last_deploy_check
    import time

    from ymer.db import db_session
    from ymer.factory import deploy
    from ymer.factory.deploy.hosted import refresh_upstreams

    if not force and time.monotonic() - _last_deploy_check < REAP_SECONDS:
        return
    _last_deploy_check = time.monotonic()
    with app.app_context():
        try:
            targets = deploy_targets_for(app)
            lost = deploy.fail_stale(db_session, settings_for(app))
            deploy.clean_failed(db_session, lost, targets)
            deploy.retry_cleanups(db_session, targets)
            refresh_upstreams(db_session, apphost_for(app))
        except Exception:  # noqa: BLE001
            log.exception("Checking Factory deploys failed")
            db_session.rollback()
        finally:
            db_session.remove()


def work_deploys_once(app: Flask, *, raise_errors: bool = False) -> bool:
    """Check on deploys, then run the next queued one. The worker runs this in a thread
    of its own, so a long deploy never holds up builds or previews. A failure to claim is
    logged and counts as nothing to do, unless ``raise_errors`` (``--once``)."""
    from ymer.db import db_session
    from ymer.factory import deploy

    check_deploys(app)
    with app.app_context():
        try:
            held = deploy.claim_next(db_session, seconds=_lease(app))
        except Exception:  # noqa: BLE001 - a database hiccup must not end the deploy thread
            if raise_errors:
                raise
            log.exception("Claiming a Factory deploy failed")
            held = None
        finally:
            db_session.remove()
    if held is None:
        return False
    log.info("Factory deploy %s started", held.deployment_id)
    deploy_now(app, held)
    return True
