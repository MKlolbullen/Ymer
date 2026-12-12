"""Run commands in a throwaway Docker container.

Every command gets a new container from the stack's image with:

- no network (``--network none``), so generated code cannot reach anything;
- a read-only root file system, a non-root user and every Linux capability dropped;
- memory, CPU, process-count (``YMER_FACTORY_PIDS``), open-file and file-size limits,
  and a wall-clock timeout;
- the files copied into a fresh working directory at ``/work``, at most
  ``YMER_FACTORY_DISK_MB`` of them (a command that grows them past that fails);
- a ``/tmp`` of ``YMER_FACTORY_TMP_MB``.

The files are copied in, never mounted from the database or from Ymer's own tree, and
the container is removed when it exits (``--rm``), or killed when it runs too long or
the run is cancelled.

**A dedicated Docker host** (roadmap YM-02-05). With ``YMER_FACTORY_DOCKER_HOST`` set
(``ssh://builder@10.0.0.5``, or ``tcp://builder:2376`` with the client certificates in
``YMER_FACTORY_DOCKER_TLS_DIR``), the containers run on that machine, so the Ymer server
and worker need no Docker socket at all, and a container that escaped would find a
machine with nothing of Ymer's on it. A remote daemon cannot mount this machine's
directories, so the files then go in as a tar stream on stdin, unpacked into a ``/work``
held in memory (``tmpfs``) of ``YMER_FACTORY_DISK_MB``. The variables are passed to the
docker CLI of the sandbox only, not to the rest of Ymer. ``flask factory-sandbox-check``
proves the boundary on a live setup (``ymer.factory.sandbox.probe``).
"""

import io
import os
import shutil
import subprocess
import tarfile
import tempfile
import threading
import uuid
from pathlib import Path, PurePosixPath

from ymer.factory.sandbox import CANCELLED, ExecResult, SandboxError, clip

# Unpack the tar on stdin into /work, then run the command (in $1) there.
_UNPACK_AND_RUN = 'tar -xf - -C /work && cd /work && exec sh -c "$1"'


def safe_path(path: str) -> PurePosixPath:
    """A relative path that stays inside the work directory, or ValueError."""
    p = PurePosixPath(path)
    if (
        not path
        or "\x00" in path
        or p.is_absolute()
        or not p.parts
        or any(part in ("..", "") for part in p.parts)
        or p.parts[0] == ".git"
    ):
        raise ValueError(f"Not a safe relative path: {path!r}")
    return p


def write_tree(root: Path, files: dict[str, str]) -> None:
    for path, content in files.items():
        target = root.joinpath(*safe_path(path).parts)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")


class DockerSandbox:
    name = "docker"

    def __init__(
        self,
        *,
        docker_bin: str = "docker",
        memory: str = "1g",
        cpus: str = "1",
        pids: int = 256,
        disk_mb: int = 1024,
        tmp_mb: int = 256,
        docker_host: str | None = None,
        tls_dir: str | None = None,
    ) -> None:
        self.docker_bin = docker_bin
        self.memory = memory
        self.cpus = cpus
        self.pids = pids
        self.disk_mb = disk_mb
        self.tmp_mb = tmp_mb
        self.docker_host = (docker_host or "").strip() or None
        self.tls_dir = (tls_dir or "").strip() or None
        self.last_name: str | None = None
        self.last_tmp: str | None = None

    @property
    def remote(self) -> bool:
        """The files go in on stdin (a daemon on another machine cannot mount ours)."""
        return self.docker_host is not None

    def env(self) -> dict[str, str]:
        """The docker CLI's environment: this process's, pointed at the sandbox host."""
        env = dict(os.environ)
        if self.docker_host:
            env["DOCKER_HOST"] = self.docker_host
            if self.tls_dir:
                env["DOCKER_TLS_VERIFY"] = "1"
                env["DOCKER_CERT_PATH"] = self.tls_dir
        return env

    def command_line(self, workdir: str | None, image: str, command: str, name: str) -> list[str]:
        """``workdir`` is the local directory mounted at /work, or None to stream the
        files in on stdin (a remote daemon)."""
        line = [
            self.docker_bin,
            "run",
            "--rm",
            "--name",
            name,
            "--network",
            "none",
            "--memory",
            self.memory,
            "--memory-swap",
            self.memory,
            "--cpus",
            self.cpus,
            "--pids-limit",
            str(self.pids),
            "--ulimit",
            "nofile=1024:1024",
            "--ulimit",
            f"fsize={self.disk_mb * 1024 * 1024}",
            "--read-only",
            "--tmpfs",
            f"/tmp:rw,size={self.tmp_mb}m",
            "--user",
            "65534:65534",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--env",
            "HOME=/tmp",
            "--env",
            "PYTHONDONTWRITEBYTECODE=1",
        ]
        if workdir is None:
            line += [
                "--interactive",
                "--tmpfs",
                f"/work:rw,exec,size={self.disk_mb}m,uid=65534,gid=65534,mode=0755",
                "--workdir",
                "/work",
                image,
                "sh",
                "-c",
                _UNPACK_AND_RUN,
                "sh",
                command,
            ]
        else:
            line += [
                "--volume",
                f"{workdir}:/work:rw",
                "--workdir",
                "/work",
                image,
                "sh",
                "-c",
                command,
            ]
        return line

    def _kill(self, name: str) -> None:
        subprocess.run(
            [self.docker_bin, "kill", name],
            capture_output=True,
            timeout=30,
            check=False,
            env=self.env(),
        )

    def run(
        self,
        files: dict[str, str],
        command: str,
        *,
        image: str,
        timeout: int,
        cancel: threading.Event | None = None,
    ) -> ExecResult:
        if shutil.which(self.docker_bin) is None:
            raise SandboxError(f"Docker was not found ({self.docker_bin}).")
        if cancel is not None and cancel.is_set():
            return CANCELLED
        name = f"ymer-factory-{uuid.uuid4().hex[:12]}"
        self.last_name = name  # for the boundary check (ymer.factory.sandbox.probe)
        finished = threading.Event()
        killed = threading.Event()

        def watch() -> None:
            # Kills the container the moment the run is cancelled.
            while not finished.is_set():
                if cancel is not None and cancel.wait(0.5):
                    if not finished.is_set():
                        killed.set()
                        self._kill(name)
                    return

        watcher = threading.Thread(target=watch, name=f"{name}-cancel", daemon=True)
        with tempfile.TemporaryDirectory(prefix="ymer-factory-") as tmp:
            self.last_tmp = tmp
            stdin = None
            if self.remote:
                stdin = tar_bytes(files)
                workdir = None
            else:
                write_tree(Path(tmp), files)
                # The container runs as nobody and must be able to write test caches/output.
                for dirpath, _dirs, _files in os.walk(tmp):
                    os.chmod(dirpath, 0o777)
                workdir = tmp
            if cancel is not None:
                watcher.start()
            try:
                done = subprocess.run(
                    self.command_line(workdir, image, command, name),
                    input=stdin,
                    capture_output=True,
                    timeout=timeout,
                    env=self.env(),
                )
            except subprocess.TimeoutExpired as exc:
                self._kill(name)
                out = _text(exc.stdout) + _text(exc.stderr)
                return ExecResult(
                    124, clip(f"{out}\nStopped after {timeout} seconds."), timed_out=True
                )
            except OSError as exc:
                raise SandboxError(f"Could not start Docker: {exc}") from exc
            finally:
                finished.set()
            used = 0 if workdir is None else tree_size(Path(tmp))
        output = _text(done.stdout) + _text(done.stderr)
        if killed.is_set():
            return ExecResult(130, clip(f"{output}\n{CANCELLED.output}"), cancelled=True)
        if done.returncode == 125:  # docker itself failed (bad image, daemon down)
            raise SandboxError(f"Docker could not run the command: {clip(output, 2000)}")
        if used > self.disk_mb * 1024 * 1024:
            return ExecResult(
                1,
                clip(
                    f"{output}\nThe command grew the files to {used // (1024 * 1024)} MB, "
                    f"past the {self.disk_mb} MB limit (YMER_FACTORY_DISK_MB)."
                ),
            )
        return ExecResult(done.returncode, clip(output))


def _text(value: bytes | str | None) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value


def tar_bytes(files: dict[str, str]) -> bytes:
    """The files as an uncompressed tar, every entry checked with safe_path."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as tar:
        dirs: set[str] = set()
        for path, content in sorted(files.items()):
            parts = safe_path(path).parts
            for depth in range(1, len(parts)):
                directory = "/".join(parts[:depth])
                if directory not in dirs:
                    dirs.add(directory)
                    info = tarfile.TarInfo(directory)
                    info.type, info.mode = tarfile.DIRTYPE, 0o777
                    tar.addfile(info)
            data = content.encode("utf-8")
            info = tarfile.TarInfo("/".join(parts))
            info.size, info.mode = len(data), 0o666
            tar.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def tree_size(root: Path) -> int:
    total = 0
    for dirpath, _dirs, names in os.walk(root):
        for name in names:
            try:
                total += os.lstat(os.path.join(dirpath, name)).st_size
            except OSError:
                continue
    return total
