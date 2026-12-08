#!/usr/bin/env python3
"""Emit only allowlisted dependency metadata or aggregate secret counts.

Never dump raw scanner reports, exception messages, secret values or locations.
A missing/malformed report or unexpected tool exit is an infrastructure failure.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path


def safe(value: object) -> str:
    text = str(value)
    return text if re.fullmatch(r"[A-Za-z0-9@._/+:-]{1,160}", text) else "[omitted]"


def summarize(kind: str, data: object, status: int, label: str = "") -> int:
    if kind == "lint":
        if not isinstance(data, list) or not data:
            raise ValueError("missing lint diagnostics")
        for finding in data:
            # Never include the source snippet or arbitrary diagnostic message.
            codes = sorted(set(re.findall(r"\bSC[0-9]{4}\b", finding.get("message", ""))))
            suffix = " " + ",".join(codes) if codes else ""
            print(
                f"Workflow lint: {safe(finding['filepath'])}:"
                f"{int(finding['line'])}:{int(finding['column'])} "
                f"[{safe(finding['kind'])}]{suffix}"
            )
        return 1

    if kind == "secrets":
        if not isinstance(data, list) or status not in (0, 23):
            raise ValueError("invalid secret report")
        count = len(data)
        if bool(count) != (status == 23):
            raise ValueError("inconsistent secret report")
        print(f"{safe(label)}: {count} potential secret finding(s); details suppressed")
        return int(count > 0)

    if status not in (0, 1) or not isinstance(data, dict):
        raise ValueError("unexpected scanner status or format")

    findings = 0
    if kind == "python":
        dependencies = data["dependencies"]
        if not isinstance(dependencies, list) or not dependencies:
            raise ValueError("empty dependency report")
        for dep in dependencies:
            if "skip_reason" in dep:
                raise ValueError("dependency not audited")
            for vuln in dep["vulns"]:
                findings += 1
                print(f"{safe(dep['name'])} {safe(dep['version'])}: {safe(vuln['id'])}")
    elif kind == "npm":
        vulnerabilities = data["vulnerabilities"]
        counts = data["metadata"]["vulnerabilities"]
        findings = counts["total"]
        if not isinstance(findings, int) or findings < 0:
            raise ValueError("invalid vulnerability count")
        if findings != len(vulnerabilities):
            raise ValueError("inconsistent npm report")
        for name, vuln in sorted(vulnerabilities.items()):
            print(f"{safe(name)}: {safe(vuln['severity'])}")
            for advisory in vuln.get("via", []):
                if isinstance(advisory, dict) and "source" in advisory:
                    print(f"  npm advisory {safe(advisory['source'])}")
    elif kind == "rust":
        vulnerabilities = data["vulnerabilities"]
        findings = vulnerabilities["count"]
        entries = vulnerabilities["list"]
        if findings != len(entries):
            raise ValueError("inconsistent Rust report")
        for entry in entries:
            package = entry["package"]
            print(f"{safe(package['name'])} {safe(package['version'])}: "
                  f"{safe(entry['advisory']['id'])}")
        for category, warnings in sorted(data.get("warnings", {}).items()):
            # Accept both the list-shaped report and count/list wrapper.
            if isinstance(warnings, dict):
                entries = warnings["list"]
                count = warnings["count"]
                if type(count) is not int or count < 0 or count != len(entries):
                    raise ValueError("inconsistent Rust warning count")
            else:
                entries = warnings
            if not isinstance(entries, list):
                raise ValueError("invalid Rust warning report")
            print(f"RustSec {safe(category)} warnings: {len(entries)}")
            for warning in entries:
                package = warning.get("package", {})
                advisory = warning.get("advisory") or {}
                print(
                    f"  {safe(package.get('name', 'unknown'))} "
                    f"{safe(package.get('version', 'unknown'))}: "
                    f"{safe(advisory.get('id', 'no-advisory-id'))}"
                )
    else:
        raise ValueError("unknown audit type")

    print(f"{kind}: {findings} vulnerability finding(s)")
    if status != 0 and findings == 0:
        raise ValueError("scanner failed without a vulnerability finding")
    return int(status != 0 or findings > 0)


FINGERPRINT = re.compile(r"[0-9a-f]{40}:[A-Za-z0-9][A-Za-z0-9._/@+-]{0,200}:[a-z0-9-]{1,80}:[0-9]{1,7}")


def baseline(text: str) -> list[str]:
    """Reviewed secret-scan exceptions: exact Gitleaks fingerprints, nothing broader.

    Each entry names one finding in one commit (commit:file:rule:line). Patterns,
    paths without a commit and duplicates are rejected, so the list cannot grow
    into a blanket allowlist.
    """
    entries = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if not FINGERPRINT.fullmatch(line) or ".." in line:
            raise ValueError("invalid secret baseline entry")
        entries.append(line)
    if len(set(entries)) != len(entries) or len(entries) > 50:
        raise ValueError("duplicate or excessive secret baseline entries")
    return entries


def write_baseline(source: Path, target: Path) -> int:
    entries = baseline(source.read_text(encoding="utf-8")) if source.exists() else []
    target.write_text("".join(entry + "\n" for entry in entries), encoding="utf-8")
    print(f"Secret scan: {len(entries)} reviewed historical exception(s) loaded")
    return 0


def main() -> int:
    try:
        if sys.argv[1:2] == ["baseline"]:
            _, source, target = sys.argv[1:]
            return write_baseline(Path(source), Path(target))
        kind, filename, raw_status, *extra = sys.argv[1:]
        status = int(raw_status)
        path = Path(filename)
        if kind == "secrets" and status == 0 and not path.exists():
            # Gitleaks may omit an empty report when no findings exist.
            data = []
        else:
            data = json.loads(path.read_text(encoding="utf-8"))
        return summarize(kind, data, status, extra[0] if extra else "")
    except (OSError, ValueError, TypeError, KeyError, AttributeError, IndexError):
        print("::error::Audit infrastructure or report validation failed; raw output suppressed")
        return 2


if __name__ == "__main__":
    sys.exit(main())
