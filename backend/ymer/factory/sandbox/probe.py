"""Proving the build sandbox's boundary on a live setup (roadmap YM-02-05).

``flask --app wsgi factory-sandbox-check`` runs one small Python program inside the
configured sandbox, as a build's command would run, and checks from the inside that:

- no network is reachable: no outgoing connection, no DNS;
- no Docker socket is mounted, so the code cannot start containers;
- the working directory holds only this command's own files, and no other build's
  working directory is mounted;
- it runs as a non-root user with no capabilities, on a read-only root file system;

and from the outside, afterwards, that the container (or Modal sandbox) and its
temporary directory are gone. It also checks that live previews are served from an
origin that is not Ymer's own (``YMER_FACTORY_PREVIEW_URL`` against ``YMER_PUBLIC_URL``),
so a preview cannot read Ymer's cookies or call its API as the person looking at it.

Every check is a line with ``ok`` or ``FAIL``; the command exits non-zero on any FAIL.
The fake sandbox runs nothing, so there is nothing to prove there (it says so).
"""

import json
import os
import shutil
import subprocess
from dataclasses import dataclass
from urllib.parse import urlsplit

from ymer.config import Settings
from ymer.factory.sandbox import Sandbox

MARKER = "YMER-PROBE "
PROBE = r"""
import json, os, socket
r = {}
try:
    socket.create_connection(("1.1.1.1", 53), timeout=3).close()
    r["egress"] = "open"
except OSError:
    r["egress"] = "blocked"
try:
    socket.getaddrinfo("example.com", 443)
    r["dns"] = "resolves"
except OSError:
    r["dns"] = "blocked"
r["docker_socket"] = [p for p in ("/var/run/docker.sock", "/run/docker.sock") if os.path.exists(p)]
r["work"] = sorted(os.listdir("."))
r["uid"] = os.getuid()
caps = [line.split()[1] for line in open("/proc/self/status") if line.startswith("CapEff")]
r["cap_eff"] = caps[0] if caps else None
try:
    with open("/etc/ymer-probe", "w") as f:
        f.write("x")
    r["root_fs"] = "writable"
except OSError:
    r["root_fs"] = "read-only"
mounts = [line.split()[1] for line in open("/proc/mounts").read().splitlines()]
r["foreign_mounts"] = [m for m in mounts if "ymer-factory-" in m and m != "/work"]
print("YMER-PROBE " + json.dumps(r))
"""
PROBE_FILE = "ymer_probe.py"


@dataclass
class Check:
    name: str
    ok: bool
    detail: str

    def line(self) -> str:
        return f"{'ok  ' if self.ok else 'FAIL'}  {self.name}: {self.detail}"


def _inside(result_output: str) -> dict | None:
    for line in result_output.splitlines():
        if line.startswith(MARKER):
            try:
                return json.loads(line[len(MARKER) :])
            except json.JSONDecodeError:
                return None
    return None


def inside_checks(found: dict) -> list[Check]:
    caps = str(found.get("cap_eff") or "")
    return [
        Check("outgoing network", found.get("egress") == "blocked", str(found.get("egress"))),
        Check("DNS", found.get("dns") == "blocked", str(found.get("dns"))),
        Check(
            "Docker socket",
            not found.get("docker_socket"),
            ", ".join(found.get("docker_socket") or []) or "none mounted",
        ),
        Check(
            "working files",
            found.get("work") == [PROBE_FILE],
            "only this command's files"
            if found.get("work") == [PROBE_FILE]
            else str(found.get("work")),
        ),
        Check(
            "other builds' files",
            not found.get("foreign_mounts"),
            ", ".join(found.get("foreign_mounts") or []) or "none mounted",
        ),
        Check("user", found.get("uid") not in (0, None), f"uid {found.get('uid')}"),
        Check("capabilities", bool(caps) and int(caps, 16) == 0, f"CapEff {caps or '?'}"),
        Check("root file system", found.get("root_fs") == "read-only", str(found.get("root_fs"))),
    ]


def _cleanup_checks(sandbox: Sandbox) -> list[Check]:
    checks: list[Check] = []
    name = getattr(sandbox, "last_name", None)
    if name and hasattr(sandbox, "env") and shutil.which(getattr(sandbox, "docker_bin", "")):
        listed = subprocess.run(
            [
                sandbox.docker_bin,
                "ps",
                "-a",
                "--filter",
                f"name=^/{name}$",
                "--format",
                "{{.Names}}",
            ],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
            env=sandbox.env(),
        )
        gone = listed.returncode == 0 and not listed.stdout.strip()
        checks.append(Check("container removed", gone, name if not gone else f"{name} is gone"))
    tmp = getattr(sandbox, "last_tmp", None)
    if tmp:
        checks.append(
            Check(
                "temporary files removed",
                not os.path.exists(tmp),
                f"{tmp} {'still exists' if os.path.exists(tmp) else 'is gone'}",
            )
        )
    return checks


def preview_check(settings: Settings) -> Check | None:
    """Previews must not share Ymer's origin, nor live under Ymer's own host name."""
    from ymer.factory.previews import _pattern

    pattern = _pattern(settings)
    if pattern is None:
        return None
    _scheme, suffix = pattern
    preview_host = suffix.lstrip(".").split(":")[0]
    public = urlsplit(settings.public_url or "").hostname or ""
    if not public:
        return Check(
            "preview origin",
            True,
            f"previews at *.{preview_host} (set YMER_PUBLIC_URL to compare with Ymer's own)",
        )
    if preview_host == public or preview_host.endswith("." + public):
        return Check(
            "preview origin",
            False,
            f"previews at *.{preview_host} are under Ymer's own host {public}: "
            "use a separate domain (for example apps.example.net)",
        )
    return Check("preview origin", True, f"previews at *.{preview_host}, Ymer at {public}")


def run_probe(sandbox: Sandbox, image: str, settings: Settings, timeout: int = 60) -> list[Check]:
    if sandbox.name == "fake":
        checks = [
            Check("sandbox", True, "the fake sandbox runs nothing; there is no boundary to test")
        ]
    else:
        result = sandbox.run(
            {PROBE_FILE: PROBE}, f"python3 {PROBE_FILE}", image=image, timeout=timeout
        )
        found = _inside(result.output)
        if found is None:
            checks = [
                Check(
                    "probe ran",
                    False,
                    f"exit {result.exit_code}; no report in the output: {result.output[-500:]}",
                )
            ]
        else:
            checks = inside_checks(found) + _cleanup_checks(sandbox)
    preview = preview_check(settings)
    if preview is not None:
        checks.append(preview)
    return checks
