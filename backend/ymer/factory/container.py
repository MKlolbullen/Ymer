"""The container check: build the Dockerfile a built app ships with, and try it.

Stacks delivered as a container (their pack has a ``container`` section) get one more
check after lint, build, tests and the smoke run: the image is built from the app's
files plus the pack's delivery files (so it is the image the team gets), then

- a server is started with the app host's limits and must answer HTTP on its port (any
  status below 500) within the pack's ``ready_seconds``;
- a tool is run once with the pack's ``args`` (like ``--help``) and must exit with 0.

The image is tagged by the app's files and the pack's digest, so a live preview of a
release with those same files reuses it instead of building again.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import time
import uuid

from ymer.config import Settings
from ymer.factory.apps import AppHost, AppHostError, BuildResult, Limits, wait_http
from ymer.factory.packs import Pack
from ymer.factory.sandbox import clip

STEP = ("container", "Container")
OUTPUT = 8_000


def files_digest(files: dict[str, str]) -> str:
    digest = hashlib.sha256()
    for path in sorted(files):
        digest.update(path.encode() + b"\0" + hashlib.sha256(files[path].encode()).digest())
    return digest.hexdigest()


def image_tag(factory_id: uuid.UUID, files: dict[str, str], pack: Pack) -> str:
    key = hashlib.sha256(f"{files_digest(files)}:{pack.digest}".encode()).hexdigest()
    return f"ymer-app-{factory_id.hex[:12]}:{key[:16]}"


def context_files(files: dict[str, str], pack: Pack) -> dict[str, str]:
    """The build context: the app's files, plus the pack's delivery files it lacks (the
    Dockerfile, .gitignore), exactly as a delivered release has them."""
    return {**pack.deliver_files(), **files}


def ensure_image(
    host: AppHost, factory_id: uuid.UUID, files: dict[str, str], pack: Pack, settings: Settings
) -> BuildResult:
    tag = image_tag(factory_id, files, pack)
    if host.has_image(tag):
        return BuildResult(True, f"Reused the image {tag}.", tag)
    return host.build(
        context_files(files, pack),
        image=tag,
        dockerfile=pack.container["dockerfile"],
        timeout=settings.factory_image_timeout,
    )


def check_container(
    host: AppHost | None,
    factory_id: uuid.UUID,
    files: dict[str, str],
    pack: Pack,
    settings: Settings,
) -> dict | None:
    """Run the container check; the step as the checks record it, or None when the stack
    ships no container. A host that is off or broken skips the step (it is not the app's
    fault), and the step says why."""
    if not pack.container:
        return None
    key, name = STEP
    step = {"key": key, "name": name, "command": "docker build && docker run", "exit_code": 0}
    started = time.monotonic()

    def done(status: str, output: str, exit_code: int = 0) -> dict:
        return step | {
            "status": status,
            "exit_code": exit_code,
            "timed_out": False,
            "seconds": round(time.monotonic() - started, 1),
            "output": clip(output, OUTPUT),
        }

    if host is None:
        return done("skipped", "Container checks are off on this server (YMER_FACTORY_APPS).")
    spec = pack.container
    try:
        built = ensure_image(host, factory_id, files, pack, settings)
        log = [f"$ docker build -f {spec['dockerfile']} -t {built.image} .", built.output.strip()]
        if not built.ok:
            log.append("The image did not build.")
            return done("failed", "\n".join(log), 1) | {"simulated": built.simulated}
        if "args" in spec:
            code, output = host.run_once(
                built.image, spec["args"], timeout=settings.factory_command_timeout
            )
            log += [f"$ docker run {built.image} {' '.join(spec['args'])}", output.strip()]
            if code != 0:
                log.append(f"The tool exited with {code}.")
                return done("failed", "\n".join(log), code)
            return done("passed", "\n".join(log)) | {"simulated": built.simulated}
        name_ = f"ymer-check-{os.urandom(6).hex()}"
        limits = Limits(
            memory=settings.factory_app_memory,
            cpus=settings.factory_app_cpus,
            lifetime=spec["ready_seconds"] + 300,
        )
        app = host.start(built.image, name=name_, port=spec["port"], limits=limits)
        try:
            log.append(f"$ docker run -p {spec['port']} {built.image}")
            if app.upstream is None:
                log.append("Demo app host: nothing ran.")
                return done("passed", "\n".join(log)) | {"simulated": True}
            ok, message = wait_http(
                app.upstream.rstrip("/") + spec["path"],
                seconds=spec["ready_seconds"],
                alive=lambda: host.alive(app.handle),
            )
            log.append(message)
            if not ok:
                log += ["The app's output:", host.logs(app.handle).strip()]
                return done("failed", "\n".join(log), 1)
            return done("passed", "\n".join(log))
        finally:
            with contextlib.suppress(AppHostError):
                host.stop(app.handle)
    except AppHostError as exc:
        return done("skipped", f"The container check could not run: {exc}")
