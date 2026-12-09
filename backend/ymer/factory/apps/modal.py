"""Build and run a built app's own container on Modal, so the Ymer server needs no Docker.

- The image is built by Modal from the app's Dockerfile, with the app's files as the
  build context (``modal.Image.from_dockerfile(..., context_dir=...)``). Modal caches the
  layers, so building the same files again is quick.
- A server runs in a Modal Sandbox with its port behind an encrypted tunnel; the tunnel
  URL is the upstream Ymer's preview proxy forwards to. The sandbox has CPU and memory
  limits and a hard lifetime (``timeout``), so Modal stops it even if Ymer does not.
- A tool runs once in a Sandbox with no network.

Modal does not take the image's ENTRYPOINT and CMD from a Dockerfile build, so the
command is read from the Dockerfile here (:func:`dockerfile_command`).
"""

from __future__ import annotations

import contextlib
import json
import shlex
import tempfile
import time
from pathlib import Path
from typing import Any

from ymer.factory.apps import AppHostError, BuildResult, Deploy, Limits, Started
from ymer.factory.sandbox import clip
from ymer.factory.sandbox.docker import write_tree
from ymer.factory.sandbox.modal import parse_memory


def _instruction_args(value: str) -> list[str]:
    value = value.strip()
    if value.startswith("["):
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            parsed = None
        if isinstance(parsed, list) and all(isinstance(x, str) for x in parsed):
            return parsed
    return ["/bin/sh", "-c", value] if value else []


def dockerfile_command(text: str) -> tuple[list[str], list[str], str | None]:
    """(entrypoint, cmd, workdir) of the final stage of a Dockerfile."""
    entrypoint: list[str] = []
    cmd: list[str] = []
    workdir: str | None = None
    lines: list[str] = []
    buffer = ""
    for raw in text.splitlines():
        line = raw.rstrip()
        if not buffer and (not line.strip() or line.lstrip().startswith("#")):
            continue
        if line.endswith("\\"):
            buffer += line[:-1] + " "
            continue
        lines.append(buffer + line)
        buffer = ""
    for line in lines:
        word, _, rest = line.strip().partition(" ")
        word = word.upper()
        if word == "FROM":  # a new stage starts from scratch
            entrypoint, cmd, workdir = [], [], None
        elif word == "ENTRYPOINT":
            entrypoint, cmd = _instruction_args(rest), []
        elif word == "CMD":
            cmd = _instruction_args(rest)
        elif word == "WORKDIR":
            path = rest.strip()
            workdir = path if path.startswith("/") else f"{(workdir or '').rstrip('/')}/{path}"
    return entrypoint, cmd, workdir


class ModalAppHost:
    name = "modal"

    def __init__(
        self,
        *,
        app_name: str = "ymer-factory",
        token_id: str | None = None,
        token_secret: str | None = None,
        modal_module: Any = None,
    ) -> None:
        self.app_name = f"{app_name}-apps"
        self.token_id = token_id
        self.token_secret = token_secret
        self._modal = modal_module
        self._app = None
        self._client = None
        # Our image tag -> (modal Image, entrypoint, cmd, workdir), for this process.
        self._images: dict[str, tuple[Any, list[str], list[str], str | None]] = {}

    def _module(self) -> Any:
        if self._modal is None:
            try:
                import modal
            except ImportError as exc:
                raise AppHostError(
                    "Running apps on Modal needs the modal package: pip install -e '.[modal]'."
                ) from exc
            self._modal = modal
        return self._modal

    def _kwargs(self) -> dict:
        modal = self._module()
        if self._client is None and self.token_id and self.token_secret:
            self._client = modal.Client.from_credentials(self.token_id, self.token_secret)
        if self._app is None:
            extra = {"client": self._client} if self._client is not None else {}
            self._app = modal.App.lookup(self.app_name, create_if_missing=True, **extra)
        out: dict[str, Any] = {"app": self._app}
        if self._client is not None:
            out["client"] = self._client
        return out

    def has_image(self, image: str) -> bool:
        return image in self._images

    def build(
        self, files: dict[str, str], *, image: str, dockerfile: str, timeout: int
    ) -> BuildResult:
        if dockerfile not in files:
            return BuildResult(False, f"The app has no {dockerfile}.", image)
        modal = self._module()
        started = time.monotonic()
        entrypoint, cmd, workdir = dockerfile_command(files[dockerfile])
        try:
            with tempfile.TemporaryDirectory(prefix="ymer-image-") as tmp:
                write_tree(Path(tmp), files)
                built = modal.Image.from_dockerfile(
                    str(Path(tmp, *dockerfile.split("/"))), context_dir=tmp
                )
                kwargs = self._kwargs()
                built.build(kwargs["app"])
        except AppHostError:
            raise
        except Exception as exc:  # Modal reports a failed build as one of many error types
            return BuildResult(
                False,
                clip(f"Modal could not build the image: {exc}"),
                image,
                time.monotonic() - started,
            )
        self._images[image] = (built, entrypoint, cmd, workdir)
        return BuildResult(True, "Modal built the image.", image, time.monotonic() - started)

    def _image(self, image: str) -> tuple[Any, list[str], list[str], str | None]:
        if image not in self._images:
            raise AppHostError("The image is not built in this worker; build it again.")
        return self._images[image]

    def run_once(self, image: str, args: list[str], *, timeout: int) -> tuple[int, str]:
        built, entrypoint, cmd, workdir = self._image(image)
        command = [*entrypoint, *(args or cmd)]
        if not command:
            raise AppHostError("The Dockerfile names no ENTRYPOINT or CMD to run.")
        modal = self._module()
        try:
            sandbox = modal.Sandbox.create(
                *command,
                image=built,
                block_network=True,
                timeout=timeout,
                **({"workdir": workdir} if workdir else {}),
                **self._kwargs(),
            )
        except Exception as exc:
            raise AppHostError(f"Could not start a Modal sandbox: {exc}") from exc
        try:
            code = sandbox.wait() if callable(getattr(sandbox, "wait", None)) else None
            code = sandbox.returncode if code is None else code
            output = sandbox.stdout.read() + sandbox.stderr.read()
        finally:
            with contextlib.suppress(Exception):
                sandbox.terminate()
        return int(code or 0), clip(output)

    def start(
        self, image: str, *, name: str, port: int, limits: Limits, deploy: Deploy | None = None
    ) -> Started:
        if deploy is not None:
            # A Modal Sandbox lives at most a day, and its tunnel address changes each time.
            raise AppHostError(
                "Modal cannot keep an app running for good. Deploy server apps to a server "
                "over SSH, or run Ymer's apps on Docker (YMER_FACTORY_APPS=docker)."
            )
        built, entrypoint, cmd, workdir = self._image(image)
        command = [*entrypoint, *cmd]
        if not command:
            raise AppHostError("The Dockerfile names no ENTRYPOINT or CMD to run.")
        modal = self._module()
        try:
            sandbox = modal.Sandbox.create(
                *command,
                image=built,
                encrypted_ports=[port],
                cpu=float(limits.cpus),
                memory=parse_memory(limits.memory),
                timeout=limits.lifetime,
                **({"workdir": workdir} if workdir else {}),
                **self._kwargs(),
            )
            url = sandbox.tunnels(timeout=60)[port].url
        except Exception as exc:
            raise AppHostError(f"Modal could not start the app: {exc}") from exc
        return Started(
            handle=sandbox.object_id, upstream=url, meta={"command": shlex.join(command)}
        )

    def _sandbox(self, handle: str) -> Any:
        return self._module().Sandbox.from_id(
            handle, **({"client": self._client} if self._client else {})
        )

    def stop(self, handle: str) -> None:
        with contextlib.suppress(Exception):
            self._sandbox(handle).terminate()

    def alive(self, handle: str) -> bool:
        try:
            return self._sandbox(handle).poll() is None
        except Exception:
            return False

    def logs(self, handle: str, tail: int = 200) -> str:
        return "Modal keeps the app's output in its dashboard (app ymer-factory-apps)."

    def running(self) -> list[str]:
        return []  # every sandbox has a hard lifetime, so Modal cleans up strays itself
