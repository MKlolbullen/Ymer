"""SSH deploys: build and run the app on a Linux server with Docker, over SSH.

The server needs Docker, and a user who may use it (in the ``docker`` group) with
Ymer's deploy key in ``~/.ssh/authorized_keys``. Nothing else is installed there. For
each deploy Ymer, over one SSH connection:

1. checks that Docker answers;
2. streams the release to ``docker build -`` as a tar (the app's files and the
   Dockerfile it ships; a static web app gets a small nginx image instead);
3. stops the running release and keeps it aside as ``<name>-previous``, then starts the
   new one as ``<name>``, with ``--restart unless-stopped``, published on the target's
   public port, and a volume ``<name>-data`` at ``/data`` that is kept across deploys;
4. asks the app for its health path through an SSH tunnel to that port on the server
   itself, so a firewall in front of the server does not matter (or with curl or wget on
   the server, when it allows no tunnels);
5. once the new one answers and is recorded as live, retains the stopped predecessor
   until the next fenced cutover or take-down, and prunes old images. If the new one
   does not answer, or anything from the stop in step 3 on fails, it is removed and
   the previous one is started again (over a new connection if the old one was lost).
   Between steps 3 and 4 the app is down while the new release starts, and requests
   may reach the new release before it has been checked.

The server's host key is pinned on the first connection and checked on every one after.
Commands are built only from values Ymer controls (names derived from the factory id,
numbers), never from text a person typed.
"""

from __future__ import annotations

import base64
import io
import json
import logging
import re
import shlex
import socket
import tarfile
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from ymer.config import Settings
from ymer.factory.apps import DATA_DIR
from ymer.factory.artifacts import release_files
from ymer.factory.container import context_files
from ymer.factory.deploy import DeployError, Job, Outcome, ssh_url
from ymer.factory.deploy.hosted import app_env
from ymer.factory.deploy.secrets import decrypt, load
from ymer.factory.sandbox import clip
from ymer.models import DeployKind, FactoryDeployment, FactoryDeployTarget

STATIC_DOCKERFILE = "ymer.Dockerfile"
STATIC_IMAGE = "nginx:1.29-alpine"
KEEP_IMAGES = 3
CONNECT_TIMEOUT = 20
OUTPUT_LIMIT = 200_000  # bytes of a command's output kept (its end)
CONTAINER_ID = re.compile(r"[0-9a-f]{12,64}")

log = logging.getLogger(__name__)


class Remote(Protocol):
    """One connection to the server."""

    host_key: str  # "ssh-ed25519 AAAA..." of the server

    def run(
        self, command: str, *, stdin: bytes | None = None, timeout: int = 120
    ) -> tuple[int, str]: ...

    def http_status(self, port: int, path: str, *, timeout: int = 10) -> int | None:
        """GET ``path`` from 127.0.0.1:``port`` on the server; the status, or None when
        nothing answered. Raises :class:`DeployError` when the server allows no tunnels."""
        ...

    def close(self) -> None: ...


Connect = Callable[[FactoryDeployTarget, Settings], Remote]


def names(target: FactoryDeployTarget) -> tuple[str, str, str]:
    """(container, repository, volume) on the server; the same for every deploy."""
    base = f"ymer-{target.factory_id.hex[:12]}"
    return base, base, f"{base}-data"


def build_context(job: Job) -> tuple[dict[str, str], str, int, str]:
    """(files, dockerfile, container port, health path) of the image to build."""
    if job.mode == "static":
        files = dict(release_files(job.release))
        files[STATIC_DOCKERFILE] = (
            "# Written by Ymer: serves the static app with nginx.\n"
            f"FROM {STATIC_IMAGE}\n"
            "COPY . /usr/share/nginx/html\n"
            "EXPOSE 80\n"
        )
        files[".dockerignore"] = f"{STATIC_DOCKERFILE}\n.dockerignore\n"
        return files, STATIC_DOCKERFILE, 80, "/"
    spec = job.pack.container
    return (
        context_files(release_files(job.release), job.pack),
        spec["dockerfile"],
        spec["port"],
        spec.get("path", "/"),
    )


def tar_bytes(files: dict[str, str]) -> bytes:
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w") as tar:
        for path in sorted(files):
            data = files[path].encode()
            info = tarfile.TarInfo(path)
            info.size, info.mode, info.mtime = len(data), 0o644, 0
            tar.addfile(info, io.BytesIO(data))
    return out.getvalue()


@dataclass(frozen=True)
class RemoteGeneration:
    image: str
    generation: str | None
    running: bool

    def matches(self, row: FactoryDeployment | None) -> bool:
        if row is None or self.image != row.image:
            return False
        return self.generation == row.remote_generation


class IdentityUnknown(DeployError):
    """Docker answered, but not with which container is there."""


def inspect_generation(remote: Remote, name: str) -> RemoteGeneration | None:
    # Request only identity fields, never container environment or mounts.
    fmt = (
        '[{{json .Config.Image}},{{json (index .Config.Labels "ymer.generation")}},'
        "{{json .State.Running}}]"
    )
    code, output = remote.run(
        f"docker container inspect --format {shlex.quote(fmt)} {shlex.quote(name)}",
        timeout=30,
    )
    if code != 0:
        if "No such container" in output or "No such object" in output:
            return None
        raise IdentityUnknown("Could not verify the remote container identity.")
    try:
        identity = json.loads(output)
        if not isinstance(identity, list) or len(identity) != 3:
            raise ValueError("Invalid identity")
        image, generation, running = identity
        if (
            not isinstance(image, str)
            or (generation is not None and not isinstance(generation, str))
            or not isinstance(running, bool)
        ):
            raise ValueError("Invalid identity")
    except (ValueError, TypeError) as exc:
        raise IdentityUnknown("Could not decode the remote container identity.") from exc
    return RemoteGeneration(image, generation or None, running)


def remote_state(
    remote: Remote, target: FactoryDeployTarget, live: FactoryDeployment | None
) -> str:
    container, _, _ = names(target)
    current = inspect_generation(remote, container)
    previous = inspect_generation(remote, f"{container}-previous")
    if current is None:
        if previous is not None:
            return "predecessor-only"
        return "absent" if live is None else "missing"
    if not current.matches(live):
        return "drift"
    return "matched" if current.running else "stopped"


class SshTarget:
    kind = DeployKind.SSH.value

    def __init__(self, settings: Settings, connect: Connect | None = None) -> None:
        self.settings = settings
        self.connect = connect or paramiko_connect

    def _open(self, target: FactoryDeployTarget, say: Callable[[str], None] | None) -> Remote:
        if say:
            say(f"Connecting to {target.ssh_user}@{target.ssh_host}:{target.ssh_port}.")
        return self.connect(target, self.settings)

    def deploy(self, job: Job, say: Callable[[str], None]) -> Outcome:
        target = job.target
        container, repo, volume = names(target)
        files, dockerfile, port, path = build_context(job)
        tag = f"{repo}:r{job.release.number}-{job.deployment.id.hex[:8]}"
        q = shlex.quote
        remote = self._open(target, say)
        pinned = None if target.ssh_host_key else remote.host_key
        try:
            if pinned:
                # Kept now, so a deploy that fails later still checks this key next time.
                job.pin_host_key(pinned)
                say(f"First connection: pinned the server's host key ({pinned.split()[0]}).")
            code, out = remote.run("docker version --format '{{.Server.Version}}'", timeout=60)
            if code != 0:
                raise DeployError(
                    "Docker did not answer on the server. Install Docker there, and add "
                    f"{target.ssh_user} to the docker group.\n{clip(out, 1500)}"
                )
            say(f"Docker {out.strip()} on the server.")
            say(f"$ docker build -t {tag} -f {dockerfile} -  ({len(files)} files)")
            code, out = remote.run(
                f"docker build --label ymer.deploy=1 -t {q(tag)} -f {q(dockerfile)} -",
                stdin=tar_bytes(files),
                timeout=self.settings.factory_deploy_timeout,
            )
            say(clip(out, 6000))
            if code != 0:
                raise DeployError("The app's image did not build on the server. Its log is below.")
            job.begin_cutover()
            previous = f"{container}-previous"
            current = inspect_generation(remote, container)
            aside = inspect_generation(remote, previous)
            if current is not None:
                if not current.matches(job.expected_live) or (
                    aside is not None
                    and (aside.running or not aside.matches(job.expected_previous))
                ):
                    raise DeployError("Remote generation differs from recorded deployment state.")
            elif aside is not None:
                if aside.running or not aside.matches(job.expected_live):
                    raise DeployError("Remote predecessor differs from recorded deployment state.")
            elif job.expected_live is not None:
                raise DeployError("The recorded live deployment is missing on the SSH server.")
            self._recover(remote, container, previous, say)
            self._check(remote.run(f"docker rm -f {q(previous)}", timeout=60), "clear", previous)
            code, _ = remote.run(f"docker container inspect {q(container)}", timeout=30)
            had_previous = code == 0
            try:
                if had_previous:
                    self._check(
                        remote.run(f"docker stop -t 20 {q(container)}", timeout=90),
                        "stop",
                        container,
                    )
                    self._check(
                        remote.run(f"docker rename {q(container)} {q(previous)}", timeout=30),
                        "set aside",
                        container,
                    )
                self._cut_over(remote, job, say, container, volume, tag, port, path)
                # A release that answered and then exited (or is not the container this
                # deploy started) has not gone live: it is undone like any other failure
                # from here, so the release before it runs again.
                actual = inspect_generation(remote, container)
                if (
                    actual is None
                    or actual.image != tag
                    or actual.generation != str(job.deployment.id)
                    or not actual.running
                ):
                    raise DeployError("Candidate generation could not be verified after cutover.")
            except BaseException as exc:
                # From the stop on, whatever failed: remove the new release and start the
                # one before it again, and say so only when that worked.
                restored = self._restore(
                    target, remote, container, previous, had_previous, str(job.deployment.id)
                )
                if isinstance(exc, DeployError):
                    raise DeployError(f"{exc}\n{restored}") from exc
                raise
            # Retain the stopped predecessor until the next fenced cutover or
            # explicit take-down; no asynchronous cleanup by the shared name.
            try:
                self._prune(remote, repo, tag)
            except DeployError:
                say("Removing old images failed; they are tried again on the next deploy.")
        finally:
            remote.close()
        return Outcome(
            url=ssh_url(target),
            handle=container,
            image=tag,
            pinned_host_key=pinned,
            app_port=port,
            remote_generation=str(job.deployment.id),
        )

    @staticmethod
    def _check(result: tuple[int, str], what: str, name: str) -> None:
        code, out = result
        if code != 0 and "No such container" not in out:
            raise DeployError(f"Docker could not {what} {name}.\n{clip(out, 1500)}")

    def _cut_over(
        self,
        remote: Remote,
        job: Job,
        say: Callable[[str], None],
        container: str,
        volume: str,
        tag: str,
        port: int,
        path: str,
    ) -> None:
        """Start the new release and wait until it answers; raise when it does not."""
        q = shlex.quote
        target = job.target
        env = " ".join(f"--env {q(f'{k}={v}')}" for k, v in sorted(app_env(self.settings).items()))
        run = (
            f"docker run --detach --name {q(container)} --restart unless-stopped "
            f"--label ymer.deploy=1 --label ymer.generation={job.deployment.id} "
            f"--publish {int(target.public_port)}:{int(port)} "
            f"--volume {q(volume)}:{DATA_DIR} {env} {q(tag)}"
        )
        say(f"$ {run}")
        code, out = remote.run(run, timeout=120)
        if code != 0:
            raise DeployError(f"Docker could not start the new release.\n{clip(out, 2000)}")
        ready = 30
        if job.mode != "static":
            ready = (job.pack.container or {}).get("ready_seconds", 60)
        ok, message = self._wait(remote, container, target.public_port, path, ready)
        say(message)
        if not ok:
            _code, logs = remote.run(f"docker logs --tail 100 {q(container)}", timeout=30)
            say(clip(logs, 6000))
            raise DeployError("The new release started but did not answer. Its output is above.")

    def _recover(
        self, remote: Remote, container: str, previous: str, say: Callable[[str], None]
    ) -> None:
        """A deploy that failed half-way may have left the app only as <name>-previous.
        Put it back under its name before anything removes it."""
        q = shlex.quote
        code, _ = remote.run(f"docker container inspect {q(container)}", timeout=30)
        if code == 0:
            return
        code, _ = remote.run(f"docker container inspect {q(previous)}", timeout=30)
        if code != 0:
            return
        say(f"Found the release before kept as {previous}; it is put back first.")
        self._check(
            remote.run(f"docker rename {q(previous)} {q(container)}", timeout=30),
            "put back",
            previous,
        )

    def _restore(
        self,
        target: FactoryDeployTarget,
        remote: Remote,
        container: str,
        previous: str,
        had: bool,
        generation: str,
    ) -> str:
        """Remove the new release (the container labelled ``generation``) and start the
        one set aside again, looking at what is on the server first (a command that timed
        out may still have taken effect). Uses a new connection when the old one was
        lost. Returns what happened, for the log; never raises."""
        unknown = None
        try:
            return self._restore_on(remote, container, previous, had, generation)
        except IdentityUnknown as exc:
            unknown = str(exc)  # the connection held; it is Docker that did not say
        except DeployError:
            pass
        try:
            fresh = self._open(target, None)
        except DeployError as exc:
            return unknown or (
                f"Ymer lost the connection and could not reconnect ({exc}), so it could not "
                f"start the release before it again. It is kept on the server as {previous} "
                f"or {container}; deploy again, or start it with docker start."
            )
        try:
            # Unless Docker's answer stopped it, the first try may have changed the server.
            return self._restore_on(
                fresh, container, previous, had, generation, changed=unknown is None
            )
        except IdentityUnknown as exc:
            return str(exc)
        except DeployError as exc:
            return (
                f"Starting the release before it again failed ({exc}); it is kept on the "
                f"server as {previous} or {container}. Deploy again, or start it with "
                "docker start."
            )
        finally:
            fresh.close()

    def _restore_on(
        self,
        remote: Remote,
        container: str,
        previous: str,
        had: bool,
        generation: str,
        changed: bool = False,
    ) -> str:
        q = shlex.quote

        def exists(name: str) -> bool:
            return remote.run(f"docker container inspect {q(name)}", timeout=30)[0] == 0

        if had and not exists(previous):
            # The stop or rename failed: the release before is still under its own name.
            code, out = remote.run(f"docker start {q(container)}", timeout=60)
            if code == 0:
                return "The release before it is running again."
            return (
                f"Starting the release before it again failed; it is kept on the server as "
                f"{container}. Deploy again, or start it with docker start.\n{clip(out, 1000)}"
            )
        # A container someone else put under the name during the cutover is not this
        # deploy's to remove, and the name is taken, so the release before cannot be put
        # back.
        left = (
            f"A container that this deploy did not start is on the server as "
            f"{container}; it was left as it is"
            + (f", and the release before it is kept as {previous}" if had else "")
            + ". Look at the server, then reconcile the deployment."
        )
        try:
            found = inspect_generation(remote, container)
        except IdentityUnknown:
            # Docker did not say what holds the name, so nothing is removed by name. What
            # this deploy started carries its label under any name: only that goes, and
            # whatever still holds the name after it is someone else's.
            code, out = self._remove_labelled(remote, container, previous, had, generation, changed)
            if code == 0:
                held, said = remote.run(f"docker container inspect {q(container)}", timeout=30)
                if held == 0:
                    return left
                if "No such container" not in said and "No such object" not in said:
                    # Not a confirmed absence: someone else's container may hold the name.
                    return (
                        "Ymer removed only what this deploy started, but Docker on the server "
                        f"did not say whether a container is there as {container}, so Ymer "
                        "did not start the release before it again"
                        + (f"; that is kept, stopped, as {previous}" if had else "")
                        + ". Look at the server, then reconcile the deployment."
                    )
        else:
            if found is not None and found.generation != generation:
                return left
            code, out = remote.run(f"docker rm -f {q(container)}", timeout=60)
        if code != 0 and "No such container" not in out:
            return (
                f"Removing the new release failed, so it may still run as {container}"
                + (f"; the release before it is kept as {previous}" if had else "")
                + f". Take the app down or deploy again.\n{clip(out, 1000)}"
            )
        if not had:
            return "Nothing was running before, so nothing runs now."
        code, out = remote.run(f"docker rename {q(previous)} {q(container)}", timeout=30)
        if code != 0:
            return (
                f"Starting the release before it again failed; it is kept on the server as "
                f"{previous}, and the next deploy puts it back first.\n{clip(out, 1000)}"
            )
        code, out = remote.run(f"docker start {q(container)}", timeout=60)
        if code == 0:
            return "The release before it is running again."
        return (
            f"Starting the release before it again failed; it is kept on the server as "
            f"{container}. Deploy again, or start it with docker start.\n{clip(out, 1000)}"
        )

    @staticmethod
    def _remove_labelled(
        remote: Remote,
        container: str,
        previous: str,
        had: bool,
        generation: str,
        changed: bool = False,
    ) -> tuple[int, str]:
        """Remove the containers labelled ``generation``, whatever their names, and return
        Docker's answer. Raises IdentityUnknown, with what to tell the person, when Docker
        does not say which those are either: then this changes nothing on the server, and
        neither did anything before it unless ``changed`` (an earlier try that lost its
        connection part-way)."""
        label = shlex.quote(f"label=ymer.generation={generation}")
        code, out = remote.run(f"docker ps --all --quiet --no-trunc --filter {label}", timeout=30)
        ids = out.split()
        if code != 0 or not all(CONTAINER_ID.fullmatch(one) for one in ids):
            log.warning(
                "Deploy %s: Docker did not say which container is %s, so the failed "
                "cutover was not undone",
                generation,
                container,
            )
            raise IdentityUnknown(
                f"Docker on the server did not say which container is there as {container}, "
                + (
                    "so Ymer did not start the release before it again: before the connection "
                    "was lost, it may already have removed the new release, or that may still "
                    "run under that name"
                    if changed
                    else "so Ymer removed nothing and did not start the release before it "
                    "again: the new release may still run under that name"
                )
                + (f", and the release before it is kept, stopped, as {previous}" if had else "")
                + ". Look at the server, then reconcile the deployment."
            )
        log.warning(
            "Deploy %s: Docker did not say which container is %s; removing what this "
            "deploy started by its label instead (%d found)",
            generation,
            container,
            len(ids),
        )
        if not ids:
            return 0, ""
        return remote.run(f"docker rm -f {' '.join(ids)}", timeout=60)

    def _wait(
        self, remote: Remote, container: str, port: int, path: str, seconds: int
    ) -> tuple[bool, str]:
        """Wait until the app answers HTTP with a status below 500: through an SSH tunnel,
        or, when the server allows none, with curl or wget on the server."""
        deadline = time.monotonic() + seconds
        last = "no answer"
        tunnels = True
        while time.monotonic() < deadline:
            code, out = remote.run(
                f"docker inspect --format '{{{{.State.Running}}}}' {shlex.quote(container)}",
                timeout=30,
            )
            if code != 0 or out.strip() != "true":
                return False, "The app stopped right after it started."
            status = None
            if tunnels:
                try:
                    status = remote.http_status(port, path)
                except DeployError:
                    tunnels = False
            if not tunnels:
                status, why = self._probe(remote, port, path)
                if why:
                    return False, why
            if status is not None and status < 500:
                return True, f"GET {path} on the server answered {status}."
            if status is not None:
                last = f"GET {path} answered {status}"
            time.sleep(2)
        return False, f"The app did not answer within {seconds} seconds ({last})."

    @staticmethod
    def _probe(remote: Remote, port: int, path: str) -> tuple[int | None, str | None]:
        """(status, None), or (None, why) when the server has no way to ask."""
        url = shlex.quote(f"http://127.0.0.1:{int(port)}{path}")
        code, out = remote.run(
            f"if command -v curl >/dev/null; then curl -s -o /dev/null -m 5 -w '%{{http_code}}' "
            f"{url}; elif command -v wget >/dev/null; then wget -q -S -O /dev/null -T 5 {url} "
            "2>&1 | awk '/^  HTTP/{print $2}' | tail -1; else echo no-client; fi",
            timeout=30,
        )
        text = out.strip().split()[-1] if out.strip() else ""
        if text == "no-client":
            return None, (
                "The server allows no SSH tunnels and has neither curl nor wget, so Ymer "
                "cannot check that the app answers. Allow TCP forwarding for the deploy user "
                "(AllowTcpForwarding in sshd_config), or install curl."
            )
        if text.isdigit() and text != "000":
            return int(text), None
        return None, None

    def _prune(self, remote: Remote, repo: str, keep: str) -> None:
        code, out = remote.run(
            f"docker image ls {shlex.quote(repo)} --format '{{{{.Repository}}}}:{{{{.Tag}}}}'",
            timeout=60,
        )
        if code != 0:
            return
        tags = [t for t in out.split() if t.startswith(f"{repo}:") and t != keep]
        for old in tags[KEEP_IMAGES - 1 :]:
            remote.run(f"docker image rm {shlex.quote(old)}", timeout=60)

    def retire(self, old: FactoryDeployment, target: FactoryDeployTarget) -> None:
        """The new release is recorded as live: remove the one kept aside for a rollback.
        A failure is retried (``retry_cleanups``); the next deploy also clears it."""
        container, _repo, _volume = names(target)
        previous = f"{container}-previous"
        remote = self._open(target, None)
        try:
            code, out = remote.run(f"docker rm -f {shlex.quote(previous)}", timeout=90)
            if code != 0 and "No such container" not in out:
                raise DeployError(clip(out, 1000))
        finally:
            remote.close()

    def take_down(self, row: FactoryDeployment, target: FactoryDeployTarget) -> None:
        container, _repo, _volume = names(target)
        remote = self._open(target, None)
        try:
            for name in (container, f"{container}-previous"):
                code, out = remote.run(f"docker rm -f {shlex.quote(name)}", timeout=90)
                if code != 0 and "No such container" not in out:
                    raise DeployError(clip(out, 1000))
        finally:
            remote.close()


# --- the real connection ---------------------------------------------------------------------


class ParamikoRemote:
    def __init__(self, client, host_key: str) -> None:
        self.client = client
        self.host_key = host_key

    def run(self, command: str, *, stdin: bytes | None = None, timeout: int = 120):
        transport = self.client.get_transport()
        channel = transport.open_session(timeout=CONNECT_TIMEOUT)
        channel.set_combine_stderr(True)
        channel.settimeout(timeout)
        deadline = time.monotonic() + timeout
        expired = threading.Event()

        def expire() -> None:
            # Paramiko waits for some answers (to exec_command, for the exit status)
            # without a timeout; closing the connection is what ends those waits.
            expired.set()
            channel.close()
            transport.close()

        watchdog = threading.Timer(timeout + 5, expire)
        watchdog.daemon = True
        watchdog.start()
        tail = bytearray()

        def keep(data: bytes) -> None:
            tail.extend(data)
            if len(tail) > OUTPUT_LIMIT:
                del tail[: len(tail) - OUTPUT_LIMIT]

        try:
            channel.exec_command(command)
            if stdin is not None:
                view = memoryview(stdin)
                while view:
                    sent = channel.send(view[:32768])
                    view = view[sent:]
                    while channel.recv_ready():
                        keep(channel.recv(65536))
                channel.shutdown_write()
            while True:
                if time.monotonic() > deadline:
                    raise TimeoutError
                data = channel.recv(65536)
                if not data:
                    break
                keep(data)
            code = channel.recv_exit_status()
            if expired.is_set():
                raise TimeoutError
        except (TimeoutError, EOFError) as exc:
            raise DeployError(f"A command on the server took longer than {timeout}s.") from exc
        except OSError as exc:
            if expired.is_set():
                raise DeployError(f"A command on the server took longer than {timeout}s.") from exc
            raise DeployError(f"The SSH connection failed: {exc}") from exc
        except Exception as exc:  # paramiko.SSHException after the watchdog closed it
            if expired.is_set():
                raise DeployError(f"A command on the server took longer than {timeout}s.") from exc
            raise
        finally:
            watchdog.cancel()
            channel.close()
        return code, bytes(tail).decode(errors="replace")

    def http_status(self, port: int, path: str, *, timeout: int = 10) -> int | None:
        import paramiko

        transport = self.client.get_transport()
        try:
            channel = transport.open_channel(
                "direct-tcpip", ("127.0.0.1", port), ("127.0.0.1", 0), timeout=timeout
            )
        except paramiko.ChannelException as exc:
            if exc.code == 1:  # administratively prohibited: no forwarding allowed
                raise DeployError(
                    "The server allows no SSH tunnels, so the app was not asked over HTTP."
                ) from exc
            return None  # connection refused: nothing listens yet
        except (paramiko.SSHException, OSError):
            return None
        try:
            channel.settimeout(timeout)
            channel.sendall(
                f"GET {path} HTTP/1.0\r\nHost: localhost\r\n"
                "User-Agent: ymer-deploy\r\n\r\n".encode()
            )
            head = b""
            while b"\r\n" not in head and len(head) < 4096:
                data = channel.recv(1024)
                if not data:
                    break
                head += data
            parts = head.split(b"\r\n", 1)[0].split()
            return int(parts[1]) if len(parts) >= 2 and parts[1].isdigit() else None
        except (OSError, TimeoutError):
            return None
        finally:
            channel.close()

    def close(self) -> None:
        self.client.close()


def paramiko_connect(target: FactoryDeployTarget, settings: Settings) -> Remote:
    import paramiko

    from ymer.factory.deploy import check_ssh_host

    try:
        host = check_ssh_host(target.ssh_host or "", settings)
    except ValueError as exc:
        raise DeployError(str(exc)) from exc
    # Resolve once and connect to the address that was checked, so a name that answers
    # differently the second time (DNS rebinding) cannot reach a private address.
    try:
        infos = socket.getaddrinfo(host, target.ssh_port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise DeployError(f"{host} could not be found ({exc.strerror or exc}).") from exc
    address = infos[0][4]
    try:
        check_ssh_host(address[0], settings)
    except ValueError as exc:
        raise DeployError(str(exc)) from exc
    try:
        pkey = load(decrypt(settings, target))
    except ValueError as exc:
        raise DeployError(f"The deploy key cannot be used: {exc}") from exc
    seen: list[paramiko.PKey] = []

    class Pin(paramiko.MissingHostKeyPolicy):
        def missing_host_key(self, client, hostname, key):
            if target.ssh_host_key:
                raise DeployError(
                    "The server's host key is not the one pinned on the first deploy. If the "
                    "server was rebuilt, clear the pinned key in the server settings."
                )
            seen.append(key)

    client = paramiko.SSHClient()
    if target.ssh_host_key:
        kind, _, rest = target.ssh_host_key.partition(" ")
        blob = rest.split()[0] if rest.split() else ""
        try:
            key = paramiko.PKey.from_type_string(kind, base64.b64decode(blob))
        except Exception as exc:  # noqa: BLE001
            raise DeployError(
                "The pinned host key is not valid. Clear it and deploy again."
            ) from exc
        name = host if target.ssh_port == 22 else f"[{host}]:{target.ssh_port}"
        client.get_host_keys().add(name, key.get_name(), key)
    client.set_missing_host_key_policy(Pin())
    try:
        sock = socket.create_connection(address[:2], timeout=CONNECT_TIMEOUT)
    except OSError as exc:
        client.close()
        raise DeployError(f"Could not connect to {host}:{target.ssh_port}: {exc}") from exc
    try:
        client.connect(
            host,
            port=target.ssh_port,
            sock=sock,
            username=target.ssh_user,
            pkey=pkey,
            timeout=CONNECT_TIMEOUT,
            banner_timeout=CONNECT_TIMEOUT,
            auth_timeout=CONNECT_TIMEOUT,
            allow_agent=False,
            look_for_keys=False,
        )
    except DeployError:
        sock.close()
        client.close()
        raise
    except paramiko.BadHostKeyException as exc:
        client.close()
        raise DeployError(
            "The server's host key changed since the first deploy. If the server was "
            "rebuilt, clear the pinned key in the server settings; otherwise someone may be "
            "in the way."
        ) from exc
    except paramiko.AuthenticationException as exc:
        client.close()
        raise DeployError(
            f"The server did not accept Ymer's deploy key for {target.ssh_user}. Add the "
            "public key shown in the server settings to that user's ~/.ssh/authorized_keys."
        ) from exc
    except (paramiko.SSHException, OSError) as exc:
        client.close()
        raise DeployError(f"Could not connect to {host}:{target.ssh_port}: {exc}") from exc
    server_key = client.get_transport().get_remote_server_key()
    return ParamikoRemote(client, f"{server_key.get_name()} {server_key.get_base64()}")
