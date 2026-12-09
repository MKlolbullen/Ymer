"""Where a built app's own container is built and run: the image check and live previews.

The build sandbox (``ymer.factory.sandbox``) runs one command over the app's files with
no network. Trying the container the app ships with needs more: building the image
fetches the app's dependencies, and a preview keeps the app running and reachable for a
while. An :class:`AppHost` does that, separately from the sandbox:

- ``build``: build an image from the app's files and its Dockerfile, tagged so a later
  preview of the same files can reuse it;
- ``run_once``: run a tool's image once with some arguments (``--help``) and return;
- ``start`` / ``stop`` / ``alive`` / ``logs``: keep a server's image running with limits
  and a lifetime, and say where it answers (``upstream``, a base URL Ymer's preview proxy
  forwards to). With ``deploy``, it is a hosted deploy instead
  (``ymer.factory.deploy``): it has no lifetime, restarts by itself and keeps a volume.

Backends (``YMER_FACTORY_APPS``; ``auto`` follows ``YMER_FACTORY_SANDBOX``):

- ``docker``: the Docker daemon the ``docker`` command reaches (``DOCKER_HOST`` may point
  at another machine), see ``ymer.factory.apps.docker``;
- ``modal``: Modal builds the image and runs it in a Sandbox with an encrypted tunnel;
- ``fake``: nothing runs; for development and tests;
- ``off``: no image checks and no live previews.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Protocol

from ymer.config import Settings


class AppHostError(Exception):
    """The host itself failed (no Docker, Modal down); the message is safe to show."""


@dataclass
class BuildResult:
    ok: bool
    output: str
    image: str
    seconds: float = 0.0
    simulated: bool = False


@dataclass
class Started:
    # What stop/alive/logs need to find the running app again (container name, sandbox id).
    handle: str
    # Base URL the preview proxy forwards to, like http://127.0.0.1:49153. None when nothing
    # really runs (the fake host).
    upstream: str | None
    simulated: bool = False
    meta: dict = field(default_factory=dict)


@dataclass
class Limits:
    memory: str = "512m"
    cpus: str = "0.5"
    # Hard lifetime of a running app, in seconds; the host stops it even if Ymer does not.
    lifetime: int = 4 * 3600


@dataclass
class Deploy:
    """What a deployed app gets that a preview does not."""

    # A named volume mounted at /data, kept across deploys of the factory.
    volume: str
    env: dict[str, str] = field(default_factory=dict)


# Where a deployed app's volume is mounted, and what it is told about it.
DATA_DIR = "/data"


class AppHost(Protocol):
    name: str

    def has_image(self, image: str) -> bool: ...

    def build(
        self, files: dict[str, str], *, image: str, dockerfile: str, timeout: int
    ) -> BuildResult: ...

    def run_once(self, image: str, args: list[str], *, timeout: int) -> tuple[int, str]: ...

    def start(
        self,
        image: str,
        *,
        name: str,
        port: int,
        limits: Limits,
        deploy: Deploy | None = None,
    ) -> Started:
        """Start ``image``. With ``deploy`` it is a deployed app: it keeps running (and
        starts again after a crash or a reboot) until :meth:`stop`, with a volume for its
        data. Hosts that cannot keep an app running raise :class:`AppHostError`."""
        ...

    def stop(self, handle: str) -> None: ...

    def alive(self, handle: str) -> bool: ...

    def logs(self, handle: str, tail: int = 200) -> str: ...

    def running(self) -> list[str]:
        """Handles of every preview this host is running (to clean up strays)."""
        ...


def resolve_kind(settings: Settings) -> str:
    kind = settings.factory_apps
    if kind == "auto":
        return settings.factory_sandbox if settings.factory_sandbox != "off" else "off"
    return kind


def build_apphost(settings: Settings) -> AppHost | None:
    kind = resolve_kind(settings)
    if kind == "docker":
        from ymer.factory.apps.docker import DockerAppHost

        return DockerAppHost(
            docker_bin=settings.factory_docker_bin,
            build_network=settings.factory_image_network,
            publish_host=settings.factory_preview_publish_host,
            upstream_host=settings.factory_preview_upstream_host,
            network=settings.factory_preview_network,
        )
    if kind == "modal":
        from ymer.factory.apps.modal import ModalAppHost

        return ModalAppHost(
            app_name=settings.factory_modal_app,
            token_id=settings.factory_modal_token_id,
            token_secret=settings.factory_modal_token_secret,
        )
    if kind == "fake":
        from ymer.factory.apps.fake import FakeAppHost

        return FakeAppHost()
    return None


def limits_for(settings: Settings) -> Limits:
    return Limits(
        memory=settings.factory_app_memory,
        cpus=settings.factory_app_cpus,
        lifetime=settings.factory_preview_max_minutes * 60 + 300,
    )


def wait_http(url: str, *, seconds: int, alive=None) -> tuple[bool, str]:
    """Poll ``url`` until a server answers with anything below 500, or time runs out.
    ``alive`` (optional) says whether the app is still running, to stop early."""
    import http.client
    from urllib.parse import urlsplit

    parts = urlsplit(url)
    deadline = time.monotonic() + seconds
    last = "no answer"
    while time.monotonic() < deadline:
        if alive is not None and not alive():
            return False, "The app stopped before it answered."
        conn_cls = (
            http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
        )
        try:
            conn = conn_cls(parts.hostname, parts.port, timeout=5)
            conn.request("GET", (parts.path or "/") + (f"?{parts.query}" if parts.query else ""))
            status = conn.getresponse().status
            conn.close()
            if status < 500:
                return True, f"GET {parts.path or '/'} answered {status}."
            last = f"GET {parts.path or '/'} answered {status}"
        except OSError as exc:
            last = str(exc) or exc.__class__.__name__
        time.sleep(1)
    return False, f"The app did not answer within {seconds} seconds ({last})."
