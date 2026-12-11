"""The local development entry points: install.sh, the Makefile and the uv version they need."""

import os
import re
import shutil
import subprocess
import tempfile
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
UV_MESSAGE = "uv 0.13.12 or newer is required"


def recipe(target: str) -> list[str]:
    """The command lines of one Makefile target."""
    lines = (ROOT / "Makefile").read_text().splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith(f"{target}:"))
    body = []
    for line in lines[start + 1 :]:
        if not line.startswith("\t"):
            break
        body.append(line.strip())
    return body


def compose_services() -> dict[str, str]:
    """Each service in docker-compose.yml with its own block of text."""
    text = (ROOT / "docker-compose.yml").read_text()
    services = text.split("\nservices:\n", 1)[1].split("\nvolumes:\n", 1)[0]
    blocks: dict[str, str] = {}
    name = None
    for line in services.splitlines():
        match = re.match(r"^  ([a-z0-9-]+):\s*$", line)
        if match:
            name = match.group(1)
            blocks[name] = ""
        elif name:
            blocks[name] += line + "\n"
    return blocks


class InfraUpTests(unittest.TestCase):
    def test_infra_up_waits_only_for_services_that_keep_running(self):
        # `docker compose up --wait` exits 1 as soon as a container exits, also with
        # status 0, so the one-shot bucket job must not be part of it.
        services = compose_services()
        one_shot = {name for name, block in services.items() if 'restart: "no"' in block}
        self.assertEqual(one_shot, {"minio-init"})
        lines = recipe("infra-up")
        waits = [line for line in lines if "--wait" in line]
        self.assertEqual(len(waits), 1, lines)
        waited = set(waits[0].split("--wait", 1)[1].split("&&")[0].split())
        self.assertEqual(waited, set(services) - one_shot)
        self.assertTrue(
            any(re.search(r"docker compose run --rm --no-deps minio-init\b", line) for line in lines),
            lines,
        )


class UvVersionTests(unittest.TestCase):
    def test_pyproject_makes_uv_itself_refuse_an_older_uv(self):
        # The bound is the oldest uv that can read the project, not the version CI pins:
        # uv refuses to run at all below it, and tools that bring their own uv
        # (Dependabot updates backend/, with uv 0.13.7 when this was written) run an
        # older one than CI does.
        project = tomllib.loads((ROOT / "backend" / "pyproject.toml").read_text())
        self.assertEqual(project["tool"]["uv"]["required-version"], ">=0.12.16")

    def run_install(self, uv_version_output: str) -> subprocess.CompletedProcess:
        """Run a copy of install.sh in an empty directory with a stand-in `uv` first on PATH."""
        with tempfile.TemporaryDirectory() as tmp:
            checkout = Path(tmp) / "checkout"
            checkout.mkdir()
            shutil.copy(ROOT / "install.sh", checkout / "install.sh")
            shutil.copy(ROOT / ".env.example", checkout / ".env.example")
            fake_bin = Path(tmp) / "bin"
            fake_bin.mkdir()
            uv = fake_bin / "uv"
            # Only `uv --version` works, so a run that gets past the check stops at once.
            uv.write_text(f'#!/bin/sh\n[ "$1" = --version ] && echo "{uv_version_output}" && exit 0\nexit 97\n')
            uv.chmod(0o755)
            env = {**os.environ, "PATH": f"{fake_bin}{os.pathsep}{os.environ['PATH']}"}
            return subprocess.run(
                ["bash", str(checkout / "install.sh"), "--install-only"],
                env=env,
                capture_output=True,
                text=True,
                timeout=60,
            )

    def test_install_names_the_problem_when_uv_is_too_old(self):
        for old in ("uv 0.11.32 (x86_64-unknown-linux-gnu)", "uv 0.13.11", "uv 0.9.0 (abc1234 2025-01-01)", "nonsense"):
            with self.subTest(uv=old):
                result = self.run_install(old)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn(UV_MESSAGE, result.stderr)

    def test_install_accepts_the_required_uv_and_newer(self):
        for new in ("uv 0.13.12", "uv 0.13.12 (x86_64-unknown-linux-gnu)", "uv 0.14.0 (abc1234 2026-11-01)", "uv 1.0.0"):
            with self.subTest(uv=new):
                self.assertNotIn(UV_MESSAGE, self.run_install(new).stderr)


if __name__ == "__main__":
    unittest.main()
