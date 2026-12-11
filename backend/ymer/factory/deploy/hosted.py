"""Hosted deploys: Ymer serves the app itself, at ``<name>.YMER_DEPLOY_DOMAIN``.

- A static web app needs nothing to run: Ymer's deploy proxy (``ymer.api.deployed``)
  serves the live release's files.
- A server app runs in its own container on Ymer's app host (``ymer.factory.apps``),
  built from the Dockerfile it ships (the same image the container check built, when the
  files are the same). The container restarts by itself after a crash or a reboot, has
  the server's deploy limits, and keeps a Docker volume mounted at ``/data`` across
  deploys; ``DATA_DIR`` and ``DATABASE_URL`` (SQLite in it) tell the app where that is.
  The new release must answer before it takes over, so a broken release never replaces
  a working one.

  The new release mounts the same ``/data`` as the one live while it starts, so both run
  side by side for a moment. A release must therefore change its data only in ways the
  release before it still understands (add tables and columns; do not rename or drop
  them in the same release), or a release that then fails its check leaves the live one
  with data it cannot read.
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable

from sqlalchemy import func, or_, select

from ymer.config import Settings
from ymer.db import db_session
from ymer.factory.apps import DATA_DIR, AppHost, AppHostError, Deploy, Limits, wait_http
from ymer.factory.artifacts import release_files
from ymer.factory.container import ensure_image
from ymer.factory.deploy import DeployError, Job, Outcome, hosted_url
from ymer.models import DeployKind, DeployStatus, FactoryDeployment, FactoryDeployTarget

CAPACITY_LOCK = 0x59_4D_44_45  # pg advisory lock key for hosted capacity ("YMDE")


def volume_name(job_or_factory) -> str:
    factory_id = getattr(job_or_factory, "factory_id", job_or_factory)
    return f"ymer-deploy-{factory_id.hex[:12]}-data"


def app_env(settings: Settings) -> dict[str, str]:
    return {
        "DATA_DIR": DATA_DIR,
        "DATABASE_URL": f"sqlite:///{DATA_DIR}/app.db",
        "YMER_DEPLOYED": "1",
    }


class HostedTarget:
    kind = DeployKind.HOSTED.value

    def __init__(self, host: AppHost | None, settings: Settings) -> None:
        self.host = host
        self.settings = settings

    def deploy(self, job: Job, say: Callable[[str], None]) -> Outcome:
        name = job.target.name or ""
        url = hosted_url(self.settings, name)
        if url is None:
            raise DeployError("Hosting on this server is off (YMER_DEPLOY_DOMAIN).")
        if job.mode == "static":
            say(f"A static app: Ymer serves release {job.release.number}'s files at {url}.")
            return Outcome(url=url, static=True)
        host = self.host
        if host is None:
            raise DeployError(
                "This server runs no app containers (YMER_FACTORY_APPS is off), so it can "
                "host static apps only. Deploy this app to your own server over SSH."
            )
        spec = job.pack.container
        try:
            built = ensure_image(
                host, job.release.factory_id, release_files(job.release), job.pack, self.settings
            )
        except AppHostError as exc:
            raise DeployError(str(exc)) from exc
        say(built.output)
        if not built.ok:
            raise DeployError("The app's image did not build. Its log is below.")
        handle = f"ymer-deploy-{name}-{job.deployment.id.hex[:8]}"
        # Counting the apps and saving this one's handle happen under one lock, so two
        # deploys at once cannot both take the last place; the saved handle also lets a
        # failed or lost deploy's container be found and removed.
        self._reserve(job, handle)
        say(f"Starting {built.image} as {handle}.")
        try:
            started = host.start(
                built.image,
                name=handle,
                port=spec["port"],
                limits=Limits(
                    memory=self.settings.factory_deploy_memory,
                    cpus=self.settings.factory_deploy_cpus,
                ),
                deploy=Deploy(volume=volume_name(job.release), env=app_env(self.settings)),
            )
        except AppHostError as exc:
            with contextlib.suppress(AppHostError):
                host.stop(handle)  # in case it was created before the error
            raise DeployError(str(exc)) from exc
        try:
            if started.handle != handle:
                job.started(started.handle)
            if started.upstream is not None:
                ok, message = wait_http(
                    started.upstream.rstrip("/") + spec.get("path", "/"),
                    seconds=spec.get("ready_seconds", 60),
                    alive=lambda: host.alive(started.handle),
                )
                say(message)
                if not ok:
                    say(host.logs(started.handle))
                    raise DeployError(
                        "The new release started but did not answer, so the one before it "
                        "stays live. Its output is below."
                    )
            else:
                say("Demo app host: nothing really runs.")
        except BaseException as exc:
            # Whatever went wrong, the new container must not keep running on its own.
            # (If removing it fails too, the deploy's saved handle is retried later.)
            with contextlib.suppress(AppHostError):
                host.stop(started.handle)
            if isinstance(exc, AppHostError):
                raise DeployError(str(exc)) from exc
            raise
        return Outcome(
            url=url,
            handle=started.handle,
            upstream=started.upstream,
            image=built.image,
            simulated=built.simulated or started.simulated,
            app_port=spec["port"],
        )

    def _reserve(self, job: Job, handle: str) -> None:
        """Take one of the server's YMER_FACTORY_DEPLOY_MAX places for this deploy. Apps of
        other factories count when live or deploying with a container (static apps take
        no place; a factory replacing its own app does not need a second one)."""
        db_session.execute(select(func.pg_advisory_xact_lock(CAPACITY_LOCK)))
        running = db_session.scalar(
            select(func.count()).where(
                FactoryDeployment.kind == self.kind,
                FactoryDeployment.factory_id != job.release.factory_id,
                or_(
                    (FactoryDeployment.status == DeployStatus.LIVE.value)
                    & FactoryDeployment.static.is_(False),
                    (FactoryDeployment.status == DeployStatus.DEPLOYING.value)
                    & FactoryDeployment.handle.is_not(None),
                ),
            )
        )
        if running >= self.settings.factory_deploy_max:
            db_session.rollback()
            raise DeployError(
                f"This server already hosts {running} running apps, its limit "
                "(YMER_FACTORY_DEPLOY_MAX). Take one down, or deploy to your own server."
            )
        job.started(handle)  # commits, which releases the lock

    def _stop(self, row: FactoryDeployment) -> None:
        if not row.handle or row.simulated:
            return
        if self.host is None:
            raise DeployError(
                f"App containers are off on this server (YMER_FACTORY_APPS), so {row.handle} "
                "could not be removed. Turn the app host on again, or remove it with "
                "docker rm -f."
            )
        try:
            self.host.stop(row.handle)
        except AppHostError as exc:
            raise DeployError(str(exc)) from exc

    def retire(self, old: FactoryDeployment, target: FactoryDeployTarget) -> None:
        self._stop(old)

    def take_down(self, row: FactoryDeployment, target: FactoryDeployTarget) -> None:
        self._stop(row)


def refresh_upstreams(session, host: AppHost | None) -> int:
    """Look up again where hosted apps answer (Docker may publish another port after a
    reboot). Returns how many changed."""
    address = getattr(host, "address", None)
    if address is None:
        return 0
    changed = 0
    rows = session.scalars(
        select(FactoryDeployment).where(
            FactoryDeployment.kind == DeployKind.HOSTED.value,
            FactoryDeployment.status == DeployStatus.LIVE.value,
            FactoryDeployment.handle.is_not(None),
            FactoryDeployment.simulated.is_(False),
        )
    ).all()
    for row in rows:
        port = row.app_port
        if not port:
            continue
        try:
            upstream = address(row.handle, port)
        except AppHostError:
            continue
        if upstream and upstream != row.upstream:
            row.upstream = upstream
            changed += 1
    if changed:
        session.commit()
    return changed
