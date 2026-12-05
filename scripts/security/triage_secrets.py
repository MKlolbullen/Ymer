#!/usr/bin/env python3
"""Privately locate historical Gitleaks findings without printing their values.

Run from a trusted, full local clone on Linux x86_64. This is diagnostic only:
it uses the CI scanner version and rule policy and never grants an exception.
A report is written only to a new, owner-readable file outside the repository.
Do not upload even this metadata to public logs, issues, or chat.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
from pathlib import Path

VERSION = "8.30.1"
DIGEST = "551f6fc83ea457d62a0d98237cbad105af8d557003051f41f3e7ca7b3f2470eb"
ARCHIVE_URL = (
    f"https://github.com/gitleaks/gitleaks/releases/download/v{VERSION}/"
    f"gitleaks_{VERSION}_linux_x64.tar.gz"
)
MAX_ARCHIVE_BYTES = 64 * 1024 * 1024


def git(repo: Path, *args: str) -> str:
    return subprocess.check_output(
        ["git", "-C", str(repo), *args], stderr=subprocess.DEVNULL, text=True, timeout=30
    ).strip()


def metadata(data: object, status: int) -> list[dict]:
    """Strictly project known location fields. Never include a match or fingerprint."""
    if not isinstance(data, list) or status not in (0, 23):
        raise ValueError("invalid scanner report")
    if bool(data) != (status == 23):
        raise ValueError("inconsistent scanner exit status")
    result = []
    for finding in data:
        if not isinstance(finding, dict):
            raise ValueError("invalid finding")
        rule = finding["RuleID"]
        commit = finding["Commit"]
        filename = finding["File"]
        start, end = finding["StartLine"], finding["EndLine"]
        if (
            not isinstance(rule, str)
            or not re.fullmatch(r"[a-zA-Z0-9._-]{1,120}", rule)
            or not isinstance(commit, str)
            or not re.fullmatch(r"[a-f0-9]{40,64}", commit)
            or not isinstance(filename, str)
            or not filename
            or len(filename) > 4096
            or type(start) is not int
            or type(end) is not int
            or not 1 <= start <= end
        ):
            raise ValueError("invalid finding location")
        result.append({
            "rule": rule, "commit": commit, "path": filename,
            "start_line": start, "end_line": end,
        })
    return sorted(result, key=lambda x: (x["commit"], x["path"], x["start_line"], x["rule"]))


def write_private_report(output: Path, repo: Path, result: dict) -> None:
    output = output.expanduser().absolute()
    # Resolve the parent to prevent a symlinked directory from bypassing the boundary.
    parent = output.parent.resolve(strict=True)
    target = parent / output.name
    if target.is_relative_to(repo.resolve()):
        raise ValueError("report must be outside the repository")
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(result, handle, indent=2, ensure_ascii=True)
            handle.write("\n")
    except BaseException:
        target.unlink(missing_ok=True)
        raise


def install_scanner(work: Path, archive: Path | None) -> Path:
    if platform.system() != "Linux" or platform.machine() not in ("x86_64", "AMD64"):
        raise ValueError("pinned scanner is Linux x86_64 only")
    # Work with a private copy even for offline input: verify the same bytes we extract.
    package = work / "scanner.tgz"
    with package.open("xb") as dest:
        if archive is None:
            source = urllib.request.urlopen(ARCHIVE_URL, timeout=60)
        else:
            source = archive.open("rb")
        with source:
            if archive is None and not source.geturl().startswith("https://"):
                raise ValueError("unexpected archive transport")
            remaining = MAX_ARCHIVE_BYTES
            while chunk := source.read(min(1024 * 1024, remaining + 1)):
                remaining -= len(chunk)
                if remaining < 0:
                    raise ValueError("scanner archive too large")
                dest.write(chunk)
    with package.open("rb") as handle:
        if hashlib.file_digest(handle, "sha256").hexdigest() != DIGEST:
            raise ValueError("scanner checksum mismatch")
    tool = work / "gitleaks"
    with tarfile.open(package, "r:gz") as tar:
        member = tar.getmember("gitleaks")
        if not member.isfile() or not 0 < member.size <= MAX_ARCHIVE_BYTES:
            raise ValueError("unexpected archive member")
        stream = tar.extractfile(member)
        if stream is None:
            raise ValueError("missing scanner")
        with stream, tool.open("xb") as out:
            shutil.copyfileobj(stream, out)
    tool.chmod(0o700)
    return tool


def run(repo: Path, output: Path, archive: Path | None) -> int:
    root = Path(git(repo, "rev-parse", "--show-toplevel")).resolve()
    if git(root, "rev-parse", "--is-shallow-repository") != "false":
        raise ValueError("use a full clone")
    if git(root, "rev-parse", "--is-inside-work-tree") != "true":
        raise ValueError("use a normal working clone")
    head = git(root, "rev-parse", "HEAD")
    with tempfile.TemporaryDirectory(prefix="ymer-secret-triage-") as directory:
        work = Path(directory)
        tool = install_scanner(work, archive)
        config = work / "trusted.toml"
        config.write_text("[extend]\nuseDefault = true\n", encoding="utf-8")
        ignore = work / ".gitleaksignore"
        ignore.touch()
        raw = work / "report.json"
        status = subprocess.run(
            [
                str(tool), "git", "--config", str(config), "--gitleaks-ignore-path",
                str(ignore), "--ignore-gitleaks-allow", "--redact=100",
                "--exit-code", "23", "--no-banner", "--report-format", "json",
                "--report-path", str(raw), "--log-opts=--all", str(root),
            ],
            cwd=work, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=600, check=False,
        ).returncode
        data = [] if status == 0 and not raw.exists() else json.loads(raw.read_text(encoding="utf-8"))
        findings = metadata(data, status)
        write_private_report(output, root, {
            "scanner_version": VERSION,
            "scope": "all locally reachable Git refs",
            "head": head,
            "count": len(findings),
            "findings": findings,
        })
    print(f"Private metadata report written: {len(findings)} potential finding(s). No values printed.")
    return int(bool(findings))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    parser.add_argument("--output", type=Path, required=True, help="New file outside the Git repository")
    parser.add_argument("--archive", type=Path, help="Optional offline copy of the exact pinned release archive")
    args = parser.parse_args()
    try:
        return run(args.repo, args.output, args.archive)
    except (OSError, ValueError, TypeError, KeyError, tarfile.TarError, subprocess.SubprocessError):
        print("Private triage failed; diagnostic output suppressed. Check full clone, archive and output location.", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
