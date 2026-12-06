"""Build and run a built app's own container with the Docker CLI.

- **Image builds** run ``docker build`` on a fresh copy of the app's files. Unlike the
  build sandbox, a build may use the network (``YMER_FACTORY_IMAGE_NETWORK``, default
  ``default``), because installing the app's dependencies is what a Dockerfile does. Set
  it to ``none`` to allow only images that need nothing from the internet.
- **Running apps** get a container with memory, CPU and process limits, every Linux
  capability dropped, no privilege escalation and labels that say when it must stop. The
  app's port is published on ``YMER_FACTORY_PREVIEW_PUBLISH_HOST`` (127.0.0.1) only, so
  nothing but Ymer's preview proxy reaches it; or, with ``YMER_FACTORY_PREVIEW_NETWORK``,
  the container joins that Docker network and is reached by name.

``DOCKER_HOST`` works as usual, so the apps can run on a separate machine from Ymer: set
the publish and upstream hosts to an address of that machine Ymer can reach.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from ymer.factory.apps import DATA_DIR, AppHostError, BuildResult, Deploy, Limits, Started
from ymer.factory.sandbox import clip
from ymer.factory.sandbox.docker import write_tree

LABEL = "ymer.preview"
EXPIRES = "ymer.preview.expires"
BUILT = "ymer.factory.app"
DEPLOYED = "ymer.deploy"


class DockerAppHost:
    name = "docker"

    def __init__(
        self,
        *,
        docker_bin: str = "docker",
        build_network: str = "default",
        publish_host: str = "127.0.0.1",
        upstream_host: str = "127.0.0.1",
        network: str | None = None,
    ) -> None:
        self.docker_bin = docker_bin
        self.build_network = build_network
        self.publish_host = publish_host
        self.upstream_host = upstream_host
        self.network = network or None

    def _docker(self, *args: str, timeout: int = 60) -> subprocess.CompletedProcess:
        if shutil.which(self.docker_bin) is None:
            raise AppHostError(f"Docker was not found ({self.docker_bin}).")
        try:
            return subprocess.run(
                [self.docker_bin, *args], capture_output=True, text=True, timeout=timeout
            )
        except subprocess.TimeoutExpired as exc:
            raise AppHostError(f"docker {args[0]} took longer than {timeout} seconds.") from exc
        except OSError as exc:
            raise AppHostError(f"Could not start Docker: {exc}") from exc

    # --- images -----------------------------------------------------------------------

    def has_image(self, image: str) -> bool:
        return self._docker("image", "inspect", "--format", "{{.Id}}", image).returncode == 0

    def build(
        self, files: dict[str, str], *, image: str, dockerfile: str, timeout: int
    ) -> BuildResult:
        if dockerfile not in files:
            return BuildResult(False, f"The app has no {dockerfile}.", image)
        if shutil.which(self.docker_bin) is None:
            raise AppHostError(f"Docker was not found ({self.docker_bin}).")
        started = time.monotonic()
        with tempfile.TemporaryDirectory(prefix="ymer-image-") as tmp:
            write_tree(Path(tmp), files)
            command = [
                self.docker_bin,
                "build",
                "--progress",
                "plain",
                "--network",
                self.build_network,
                "--label",
                f"{BUILT}=1",
                "--file",
                str(Path(tmp, *dockerfile.split("/"))),
                "--tag",
                image,
                tmp,
            ]
            try:
                done = subprocess.run(
                    command,
                    capture_output=True,
                    text=True,
                    timeout=timeout,
                    env={**os.environ, "DOCKER_BUILDKIT": "1"},
                )
            except subprocess.TimeoutExpired as exc:
                out = (exc.stdout or "") + (exc.stderr or "")
                if isinstance(out, bytes):
                    out = out.decode(errors="replace")
                return BuildResult(
                    False,
                    clip(f"{out}\nThe image build stopped after {timeout} seconds."),
                    image,
                    time.monotonic() - started,
                )
            except OSError as exc:
                raise AppHostError(f"Could not start Docker: {exc}") from exc
        output = (done.stdout or "") + (done.stderr or "")
        return BuildResult(done.returncode == 0, clip(output), image, time.monotonic() - started)

    def remove_image(self, image: str) -> None:
        self._docker("image", "rm", "--force", image)

    # --- running ----------------------------------------------------------------------

    def _limits(self, limits: Limits) -> list[str]:
        return [
            "--memory",
            limits.memory,
            "--memory-swap",
            limits.memory,
            "--cpus",
            limits.cpus,
            "--pids-limit",
            "256",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
        ]

    def run_once(self, image: str, args: list[str], *, timeout: int) -> tuple[int, str]:
        name = f"ymer-try-{os.urandom(6).hex()}"
        command = [
            "run",
            "--rm",
            "--name",
            name,
            "--network",
            "none",
            *self._limits(Limits()),
            image,
            *args,
        ]
        try:
            done = self._docker(*command, timeout=timeout)
        except AppHostError:
            self._docker("rm", "--force", name, timeout=30)
            raise
        if done.returncode == 125:
            raise AppHostError(f"Docker could not run the image: {clip(done.stderr, 2000)}")
        return done.returncode, clip((done.stdout or "") + (done.stderr or ""))

    def start(
        self, image: str, *, name: str, port: int, limits: Limits, deploy: Deploy | None = None
    ) -> Started:
        if deploy is None:
            expires = int(time.time()) + limits.lifetime
            labels = ["--label", f"{LABEL}=1", "--label", f"{EXPIRES}={expires}"]
            extra = ["--restart", "no"]
        else:
            # A deployed app: no end of life, back up after a crash or a reboot, and a
            # volume for its data that outlives the container.
            labels = ["--label", f"{DEPLOYED}=1"]
            extra = ["--restart", "unless-stopped", "--volume", f"{deploy.volume}:{DATA_DIR}"]
            for key, value in sorted(deploy.env.items()):
                extra += ["--env", f"{key}={value}"]
        command = ["run", "--detach", "--name", name, *labels, *extra, *self._limits(limits)]
        if self.network:
            command += ["--network", self.network]
        else:
            command += ["--publish", f"{self.publish_host}::{port}"]
        done = self._docker(*command, image, timeout=120)
        if done.returncode != 0:
            self._docker("rm", "--force", name, timeout=30)
            raise AppHostError(f"Docker could not start the app: {clip(done.stderr, 2000)}")
        upstream = self.address(name, port)
        if upstream is None:
            with contextlib.suppress(AppHostError):
                self.stop(name)
            raise AppHostError("Docker started the app but did not publish its port.")
        return Started(handle=name, upstream=upstream)

    def address(self, handle: str, port: int) -> str | None:
        """Where the app answers now. A published port can change when Docker restarts
        the container (after a reboot), so a deployed app's address is looked up again."""
        if self.network:
            return f"http://{handle}:{port}"
        mapped = self._docker("port", handle, f"{port}/tcp", timeout=30)
        line = (mapped.stdout or "").strip().splitlines()
        if mapped.returncode != 0 or not line:
            return None
        return f"http://{self.upstream_host}:{line[0].rsplit(':', 1)[-1]}"

    def stop(self, handle: str) -> None:
        done = self._docker("rm", "--force", handle, timeout=60)
        if done.returncode != 0 and "No such container" not in (done.stderr or ""):
            raise AppHostError(f"Docker could not remove {handle}: {clip(done.stderr, 1000)}")

    def alive(self, handle: str) -> bool:
        done = self._docker("inspect", "--format", "{{.State.Running}}", handle, timeout=30)
        return done.returncode == 0 and done.stdout.strip() == "true"

    def logs(self, handle: str, tail: int = 200) -> str:
        done = self._docker("logs", "--tail", str(tail), handle, timeout=30)
        return clip((done.stdout or "") + (done.stderr or ""), 8000)

    def running(self) -> list[str]:
        done = self._docker(
            "ps", "--all", "--filter", f"label={LABEL}", "--format", "{{.Names}}", timeout=30
        )
        return [n for n in (done.stdout or "").split() if n]

    def expired(self, now: float | None = None) -> list[str]:
        """Preview containers whose own label says they should have stopped."""
        now = now or time.time()
        done = self._docker(
            "ps",
            "--all",
            "--filter",
            f"label={LABEL}",
            "--format",
            f'{{{{.Names}}}} {{{{.Label "{EXPIRES}"}}}}',
            timeout=30,
        )
        out = []
        for line in (done.stdout or "").splitlines():
            name, _, when = line.partition(" ")
            if name and when.strip().isdigit() and int(when) < now:
                out.append(name)
        return out
