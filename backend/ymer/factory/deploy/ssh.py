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
   itself, so a firewall in front of the server does not matter;
5. removes the previous release once the new one answers, and older images but the
   last three. If the new one does not answer, it is removed and the previous one is
   started again, so the app stays as it was. (Between steps 3 and 4 the app is down for
   as long as the new release takes to start.)

The server's host key is pinned on the first connection and checked on every one after.
Commands are built only from values Ymer controls (names derived from the factory id,
numbers), never from text a person typed.
"""

from __future__ import annotations

import base64
import io
import shlex
import tarfile
import time
from collections.abc import Callable
from typing import Protocol

from ymer.config import Settings
from ymer.factory.apps import DATA_DIR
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
        files = dict(job.release.files)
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
        context_files(job.release.files, job.pack),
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
        if pinned:
            say(f"First connection: pinned the server's host key ({pinned.split()[0]}).")
        try:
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
            previous = f"{container}-previous"
            remote.run(f"docker rm -f {q(previous)}", timeout=60)
            code, _ = remote.run(f"docker container inspect {q(container)}", timeout=30)
            had_previous = code == 0
            if had_previous:
                remote.run(f"docker stop -t 20 {q(container)}", timeout=90)
                remote.run(f"docker rename {q(container)} {q(previous)}", timeout=30)
            env = " ".join(
                f"--env {q(f'{k}={v}')}" for k, v in sorted(app_env(self.settings).items())
            )
            run = (
                f"docker run --detach --name {q(container)} --restart unless-stopped "
                f"--label ymer.deploy=1 --publish {int(target.public_port)}:{int(port)} "
                f"--volume {q(volume)}:{DATA_DIR} {env} {q(tag)}"
            )
            say(f"$ {run}")
            code, out = remote.run(run, timeout=120)
            if code != 0:
                self._restore(remote, container, previous, had_previous)
                raise DeployError(
                    f"Docker could not start the new release; the one before it is back.\n"
                    f"{clip(out, 2000)}"
                )
            ready = 30
            if job.mode != "static":
                ready = (job.pack.container or {}).get("ready_seconds", 60)
            ok, message = self._wait(remote, container, target.public_port, path, ready)
            say(message)
            if not ok:
                _code, logs = remote.run(f"docker logs --tail 100 {q(container)}", timeout=30)
                say(clip(logs, 6000))
                remote.run(f"docker rm -f {q(container)}", timeout=60)
                self._restore(remote, container, previous, had_previous)
                raise DeployError(
                    "The new release started but did not answer, so the one before it is "
                    "running again. Its output is below."
                )
            remote.run(f"docker rm -f {q(previous)}", timeout=60)
            self._prune(remote, repo, tag)
        finally:
            remote.close()
        return Outcome(url=ssh_url(target), handle=container, image=tag, pinned_host_key=pinned)

    def _restore(self, remote: Remote, container: str, previous: str, had: bool) -> None:
        if not had:
            return
        q = shlex.quote
        remote.run(f"docker rm -f {q(container)}", timeout=60)
        remote.run(f"docker rename {q(previous)} {q(container)}", timeout=30)
        remote.run(f"docker start {q(container)}", timeout=60)

    def _wait(
        self, remote: Remote, container: str, port: int, path: str, seconds: int
    ) -> tuple[bool, str]:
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
            if tunnels:
                try:
                    status = remote.http_status(port, path)
                except DeployError as exc:
                    tunnels, last = False, str(exc)
                    status = None
                if status is not None and status < 500:
                    return True, f"GET {path} on the server answered {status}."
                if status is not None:
                    last = f"GET {path} answered {status}"
            elif time.monotonic() + seconds / 2 > deadline:
                # Without tunnels, a container that stays up for half the wait counts.
                return True, f"The app is running ({last}; it was not asked over HTTP)."
            time.sleep(2)
        return False, f"The app did not answer within {seconds} seconds ({last})."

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
        # The deploy itself replaced the container; nothing is left to clean up.
        return None

    def take_down(self, row: FactoryDeployment, target: FactoryDeployTarget) -> None:
        container, _repo, _volume = names(target)
        remote = self._open(target, None)
        try:
            code, out = remote.run(f"docker rm -f {shlex.quote(container)}", timeout=90)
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
        channel.set_combined_stderr(True)
        channel.settimeout(timeout)
        deadline = time.monotonic() + timeout
        chunks: list[bytes] = []
        try:
            channel.exec_command(command)
            if stdin is not None:
                view = memoryview(stdin)
                while view:
                    sent = channel.send(view[:32768])
                    view = view[sent:]
                    while channel.recv_ready():
                        chunks.append(channel.recv(65536))
                channel.shutdown_write()
            while True:
                if time.monotonic() > deadline:
                    raise DeployError(f"A command on the server took longer than {timeout}s.")
                data = channel.recv(65536)
                if not data:
                    break
                chunks.append(data)
            code = channel.recv_exit_status()
        except TimeoutError as exc:
            raise DeployError(f"A command on the server took longer than {timeout}s.") from exc
        except OSError as exc:
            raise DeployError(f"The SSH connection failed: {exc}") from exc
        finally:
            channel.close()
        output = b"".join(chunks)
        return code, output[-200_000:].decode(errors="replace")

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
        client.connect(
            host,
            port=target.ssh_port,
            username=target.ssh_user,
            pkey=pkey,
            timeout=CONNECT_TIMEOUT,
            banner_timeout=CONNECT_TIMEOUT,
            auth_timeout=CONNECT_TIMEOUT,
            allow_agent=False,
            look_for_keys=False,
        )
    except DeployError:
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
