"""What a delivered release carries so the customer owns it without Ymer (roadmap YM-05).

Every download and push of a release adds, next to the app's own files:

- ``.ymer/product.yaml``, the product manifest (YM-05-01): which factory and release this
  is, the digest of the approved files, the exact stack pack, the commands that set up,
  check and run the app, the environment variables it reads (names only, never values)
  and where its architecture is described. Ymer owns this file and rewrites it.
- a reproducible environment (YM-05-02): ``.devcontainer/devcontainer.json``, a
  ``README.md`` with the setup and check commands, ``compose.yaml`` for a server app, and
  ``.env.example``.
- the handoff bundle (YM-05-06): ``AGENTS.md``, ``docs/ARCHITECTURE.md``, an ADR for the
  stack, ``docs/RUNBOOK.md``, ``THIRD_PARTY_NOTICES.md`` and a CycloneDX SBOM of the
  declared dependencies (``docs/sbom.cdx.json``).

All of them except the manifest are added only when the app does not already have a file
with that name, so a customer's own README or docs win. They are generated from the
release alone (no clock, no server version), so the same release always produces the
same bytes: that is what lets a later upgrade find what Ymer delivered last time
(``ymer.factory.upgrade``).

``find_credentials`` is the gate every delivery passes: a release whose files look like
they hold a key, a token or a private key is not handed out.

YAML: the manifest is written in YAML's JSON-compatible flow style, which every YAML
parser reads, so Ymer needs no YAML library to read it back.
"""

from __future__ import annotations

import json
import re
import tomllib
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import PurePosixPath
from typing import Any

from ymer.factory.merge import tree_digest
from ymer.factory.packs import CI_DIR, STEP_KEYS, Pack

MANIFEST_PATH = ".ymer/product.yaml"
SCHEMA = "ymer.product/v1"
SBOM_PATH = "docs/sbom.cdx.json"
DOCS = {
    "architecture": "docs/ARCHITECTURE.md",
    "decisions": "docs/adr/0001-stack.md",
    "runbook": "docs/RUNBOOK.md",
    "agents": "AGENTS.md",
    "notices": "THIRD_PARTY_NOTICES.md",
    "sbom": SBOM_PATH,
}
# Files Ymer owns in a delivered repository: rewritten on every delivery, and not taken
# back into the factory when a repository is imported.
YMER_OWNED_PREFIXES = (f"{CI_DIR}/", ".ymer/")


def ymer_owned(path: str) -> bool:
    return path.startswith(YMER_OWNED_PREFIXES)


# --- ecosystems: how the app is set up, and what it depends on -------------------------

MAX_SCAN_DEPTH = 3


@dataclass(frozen=True)
class Project:
    """One package manifest in the app (an app can have several, like backend/ + frontend/)."""

    ecosystem: str  # python, node, go, rust, dotnet
    folder: str  # "" for the root
    manifest: str  # its path


def _depth(path: str) -> int:
    return path.count("/")


def projects(files: dict[str, str]) -> list[Project]:
    found = []
    for path in sorted(files):
        if _depth(path) > MAX_SCAN_DEPTH or "node_modules/" in path or ymer_owned(path):
            continue
        p = PurePosixPath(path)
        folder = str(p.parent) if str(p.parent) != "." else ""
        name = p.name
        eco = None
        if name in ("pyproject.toml", "requirements.txt"):
            eco = "python"
        elif name == "package.json":
            eco = "node"
        elif name == "go.mod":
            eco = "go"
        elif name == "Cargo.toml":
            eco = "rust"
        elif name.endswith(".csproj"):
            eco = "dotnet"
        if eco and not any(x.ecosystem == eco and x.folder == folder for x in found):
            found.append(Project(eco, folder, path))
    return found


LOCKFILES = {
    "python": ("uv.lock", "poetry.lock", "requirements.lock", "Pipfile.lock"),
    "node": ("package-lock.json", "pnpm-lock.yaml", "yarn.lock", "npm-shrinkwrap.json"),
    "go": ("go.sum",),
    "rust": ("Cargo.lock",),
    "dotnet": ("packages.lock.json",),
}


def _in(folder: str, name: str) -> str:
    return f"{folder}/{name}" if folder else name


def _pinned_requirements(text: str) -> bool:
    lines = [ln.split("#")[0].strip() for ln in text.splitlines()]
    lines = [ln for ln in lines if ln and not ln.startswith("-")]
    return bool(lines) and all("==" in ln for ln in lines)


def lockfiles(files: dict[str, str]) -> dict[str, list[str]]:
    """Which projects have a lock file (``present``) and which do not (``missing``).

    A Go module with no dependencies needs no go.sum, and a requirements.txt that pins
    every line with ``==`` counts as locked."""
    present, missing = [], []
    for proj in projects(files):
        names = [_in(proj.folder, n) for n in LOCKFILES[proj.ecosystem]]
        have = [n for n in names if n in files]
        if proj.ecosystem == "python" and not have:
            req = _in(proj.folder, "requirements.txt")
            if req in files and _pinned_requirements(files[req]):
                have = [req]
        if proj.ecosystem == "go" and not have and not _go_requires(files[proj.manifest]):
            continue
        if have:
            present.extend(have)
        else:
            missing.append(proj.manifest)
    return {"present": sorted(set(present)), "missing": sorted(set(missing))}


def _go_requires(text: str) -> list[tuple[str, str]]:
    out, block = [], False
    for raw in text.splitlines():
        line = raw.split("//")[0].strip()
        if line.startswith("require ("):
            block = True
            continue
        if block and line == ")":
            block = False
            continue
        if line.startswith("require "):
            line, block_line = line[len("require ") :].strip(), True
        else:
            block_line = block
        parts = line.split()
        if block_line and len(parts) >= 2 and parts[1].startswith("v"):
            out.append((parts[0], parts[1]))
    return out


_REQ = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)(\[[^\]]*\])?\s*(.*)$")


def _python_reqs(lines: list[str]) -> list[tuple[str, str]]:
    out = []
    for raw in lines:
        line = raw.split("#")[0].split(";")[0].strip()
        if not line or line.startswith("-"):
            continue
        m = _REQ.match(line)
        if m:
            out.append((m.group(1).lower(), m.group(3).strip()))
    return out


def dependencies(files: dict[str, str]) -> list[dict]:
    """The direct dependencies the app declares, with the version each one asks for.

    Declared, not resolved: a lock file (when present) pins the exact versions."""
    deps: list[dict] = []

    def add(eco: str, name: str, version: str, source: str, scope: str = "required") -> None:
        version = version.strip()
        deps.append(
            {"ecosystem": eco, "name": name, "version": version, "scope": scope, "source": source}
        )

    for proj in projects(files):
        folder = proj.folder
        try:
            if proj.ecosystem == "python":
                req = _in(folder, "requirements.txt")
                if req in files:
                    for name, ver in _python_reqs(files[req].splitlines()):
                        add("pypi", name, ver, req)
                pyproject = _in(folder, "pyproject.toml")
                if pyproject in files:
                    data = tomllib.loads(files[pyproject]).get("project", {})
                    for name, ver in _python_reqs(list(data.get("dependencies", []))):
                        add("pypi", name, ver, pyproject)
                    for group in (data.get("optional-dependencies") or {}).values():
                        for name, ver in _python_reqs(list(group)):
                            add("pypi", name, ver, pyproject, "optional")
            elif proj.ecosystem == "node":
                data = json.loads(files[proj.manifest])
                for key, scope in (("dependencies", "required"), ("devDependencies", "optional")):
                    for name, ver in sorted((data.get(key) or {}).items()):
                        add("npm", name, str(ver), proj.manifest, scope)
            elif proj.ecosystem == "go":
                for name, ver in _go_requires(files[proj.manifest]):
                    add("golang", name, ver, proj.manifest)
            elif proj.ecosystem == "rust":
                data = tomllib.loads(files[proj.manifest])
                for key, scope in (("dependencies", "required"), ("dev-dependencies", "optional")):
                    for name, spec in sorted((data.get(key) or {}).items()):
                        ver = spec if isinstance(spec, str) else str(spec.get("version", ""))
                        add("cargo", name, ver, proj.manifest, scope)
            elif proj.ecosystem == "dotnet":
                for m in re.finditer(
                    r'<PackageReference\s+Include="([^"]+)"(?:\s+Version="([^"]*)")?',
                    files[proj.manifest],
                ):
                    add("nuget", m.group(1), m.group(2) or "", proj.manifest)
        except (ValueError, TypeError, AttributeError, tomllib.TOMLDecodeError):
            continue  # a manifest the app has broken is reported by its own checks
    return deps


def _purl(dep: dict) -> str:
    version = re.sub(r"^[=~^<>!v ]+", "", dep["version"]).split(",")[0].strip()
    name = dep["name"]
    if dep["ecosystem"] == "npm" and name.startswith("@"):
        name = "%40" + name[1:]
    return f"pkg:{dep['ecosystem']}/{name}" + (f"@{version}" if version else "")


# --- environment: the variables the app reads ------------------------------------------

ENV_PATTERNS = (
    re.compile(r"""os\.(?:environ\.get|getenv)\(\s*["']([A-Za-z_][A-Za-z0-9_]*)["']"""),
    re.compile(r"""os\.environ\[\s*["']([A-Za-z_][A-Za-z0-9_]*)["']\s*\]"""),
    re.compile(r"""process\.env\.([A-Za-z_][A-Za-z0-9_]*)"""),
    re.compile(r"""process\.env\[\s*["']([A-Za-z_][A-Za-z0-9_]*)["']\s*\]"""),
    re.compile(r"""import\.meta\.env\.([A-Z_][A-Z0-9_]*)"""),
    re.compile(r"""os\.(?:Getenv|LookupEnv)\(\s*"([A-Za-z_][A-Za-z0-9_]*)\""""),
    re.compile(r"""env::var(?:_os)?\(\s*"([A-Za-z_][A-Za-z0-9_]*)\""""),
    re.compile(r"""GetEnvironmentVariable\(\s*"([A-Za-z_][A-Za-z0-9_]*)\""""),
)
CODE_SUFFIXES = (".py", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".go", ".rs", ".cs")
SECRET_NAME = re.compile(r"(KEY|SECRET|TOKEN|PASSWORD|PASSWD|CREDENTIAL|PRIVATE|DSN)", re.I)
# Variables every runtime sets for itself; not part of the app's configuration.
RUNTIME_VARS = frozenset(
    {"NODE_ENV", "PATH", "HOME", "PWD", "MODE", "DEV", "PROD", "SSR", "BASE_URL"}
)


def environment(files: dict[str, str]) -> list[dict]:
    """The environment variables the app's code reads: name, where, and whether it looks
    like a secret. Values are never looked at or written down."""
    seen: dict[str, set[str]] = {}
    for path, text in files.items():
        if not path.endswith(CODE_SUFFIXES) or ymer_owned(path) or "/tests/" in f"/{path}":
            continue
        for pattern in ENV_PATTERNS:
            for name in pattern.findall(text):
                if name not in RUNTIME_VARS:
                    seen.setdefault(name, set()).add(path)
    return [
        {"name": name, "secret": bool(SECRET_NAME.search(name)), "used_in": sorted(paths)[:5]}
        for name, paths in sorted(seen.items())
    ]


# --- credentials: what must never leave in a delivery ----------------------------------

SECRET_FILES = (
    re.compile(r"(^|/)\.env(\.[A-Za-z0-9_-]+)?$"),
    re.compile(r"\.(pem|key|p12|pfx|jks|keystore)$", re.I),
    re.compile(r"(^|/)id_(rsa|dsa|ecdsa|ed25519)(\.pub)?$"),
    re.compile(r"(^|/)\.git-credentials$"),
    re.compile(r"(^|/)\.netrc$"),
    re.compile(r"(^|/)(credentials|service-account)[^/]*\.json$", re.I),
)
SAFE_ENV_FILES = re.compile(r"(^|/)\.env\.(example|sample|template|defaults|dist)$")
SECRET_CONTENT = (
    ("a private key", re.compile(r"-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----")),
    ("an AWS access key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    (
        "a GitHub token",
        re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{40,})"),
    ),
    ("a GitLab token", re.compile(r"\bglpat-[A-Za-z0-9_-]{20,}")),
    ("a Slack token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}")),
    ("a Stripe live key", re.compile(r"\b[sr]k_live_[A-Za-z0-9]{16,}")),
    ("an Anthropic API key", re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}")),
    ("an OpenAI API key", re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9]{32,}")),
    ("a Google API key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("a token in a URL", re.compile(r"https?://[^/\s:@\"']+:[^/\s@\"']{8,}@")),
    ("a registry auth token", re.compile(r"_authToken\s*=\s*[^\s$]{8,}")),
)


def find_credentials(files: dict[str, str]) -> list[dict]:
    """Paths that look like they hold a credential, and why. Empty when the files are clean.

    The scan is a gate, not a proof: it finds the common shapes of keys and tokens, and
    files that by name only ever hold secrets (``.env``, private keys)."""
    found = []
    for path in sorted(files):
        if any(p.search(path) for p in SECRET_FILES) and not SAFE_ENV_FILES.search(path):
            found.append({"path": path, "reason": "a file that holds secrets"})
            continue
        text = files[path]
        for label, pattern in SECRET_CONTENT:
            if pattern.search(text):
                found.append({"path": path, "reason": f"looks like it contains {label}"})
                break
    return found


# --- the product manifest --------------------------------------------------------------


@dataclass(frozen=True)
class ReleaseInfo:
    """What the handoff files are made from: one release, frozen."""

    factory_id: uuid.UUID | str
    app: str
    number: int
    when: datetime
    pack: Pack
    files: dict[str, str]  # the app as approved, without packaging
    architecture: str = ""  # the architecture page's text when the release was built


def setup_commands(files: dict[str, str]) -> list[str]:
    cmds = []
    for proj in projects(files):
        cd = f"cd {proj.folder} && " if proj.folder else ""
        if proj.ecosystem == "python":
            req = _in(proj.folder, "requirements.txt")
            if req in files:
                cmds.append(f"{cd}python -m pip install -r requirements.txt")
            else:
                cmds.append(f"{cd}python -m pip install -e .")
        elif proj.ecosystem == "node":
            lock = _in(proj.folder, "package-lock.json") in files
            cmds.append(f"{cd}npm {'ci' if lock else 'install'}")
        elif proj.ecosystem == "go":
            cmds.append(f"{cd}go mod download")
        elif proj.ecosystem == "rust":
            cmds.append(f"{cd}cargo fetch")
        elif proj.ecosystem == "dotnet":
            cmds.append(f"{cd}dotnet restore")
    return cmds


def run_command(pack: Pack) -> str | None:
    spec = pack.container
    if not spec:
        return None
    if spec.get("port"):
        port = int(spec["port"])
        return (
            f"docker compose up --build  # then open http://localhost:{port}{spec.get('path', '/')}"
        )
    args = " ".join(spec.get("args") or [])
    return f"docker build -t app . && docker run --rm app {args}".rstrip()


def product_manifest(info: ReleaseInfo) -> dict:
    pack = info.pack
    commands: dict[str, Any] = {"setup": setup_commands(info.files)}
    for step in STEP_KEYS:
        commands[step] = f"sh {CI_DIR}/{step}.sh"
    run = run_command(pack)
    if run:
        commands["run"] = run
    return {
        "schema": SCHEMA,
        "project": {"id": str(info.factory_id), "name": info.app or "App"},
        "release": {
            "number": info.number,
            "baseline_digest": f"sha256:{tree_digest(info.files)}",
            "file_count": len(info.files),
            "approved_on": f"{info.when:%Y-%m-%d}",
        },
        "stack": {
            "key": pack.key,
            "version": pack.version,
            "digest": pack.digest,
            "name": pack.name,
            "languages": pack.languages,
            "check_image": pack.image,
        },
        "commands": commands,
        "environment": environment(info.files),
        "lockfiles": lockfiles(info.files),
        "architecture": {
            "docs": [DOCS["architecture"], DOCS["decisions"], DOCS["runbook"], DOCS["agents"]],
            "components": [{"name": n, "kind": k} for n, k, _ in pack.components],
        },
        "sbom": SBOM_PATH,
        "owned_by_ymer": [MANIFEST_PATH, f"{CI_DIR}/"],
    }


def dump_manifest(data: dict) -> str:
    return (
        "# Ymer product manifest (schema ymer.product/v1). Ymer rewrites this file on every\n"
        "# delivery; edit the app, not this file. Valid YAML (JSON-compatible flow style).\n"
        + json.dumps(data, indent=2, ensure_ascii=False)
        + "\n"
    )


class ManifestError(ValueError):
    """The manifest cannot be read or is not valid; the message is safe to show."""


DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")
ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def validate_manifest(data: Any) -> list[str]:
    """What is wrong with a v1 manifest (empty when it is valid)."""
    errors: list[str] = []
    if not isinstance(data, dict):
        return ["The manifest must be a mapping."]
    if data.get("schema") != SCHEMA:
        errors.append(f"schema must be {SCHEMA}.")
    project = data.get("project")
    try:
        uuid.UUID(str((project or {}).get("id")))
    except ValueError:
        errors.append("project.id must be the factory's id.")
    release = data.get("release") or {}
    if not isinstance(release.get("number"), int) or release.get("number") < 1:
        errors.append("release.number must be a whole number from 1.")
    if not DIGEST.match(str(release.get("baseline_digest", ""))):
        errors.append("release.baseline_digest must be sha256:<64 hex>.")
    stack = data.get("stack") or {}
    if not stack.get("key") or not isinstance(stack.get("version"), int):
        errors.append("stack must name the pack's key and version.")
    if not DIGEST.match(str(stack.get("digest", ""))):
        errors.append("stack.digest must be sha256:<64 hex>.")
    commands = data.get("commands")
    if not isinstance(commands, dict) or not all(
        isinstance(commands.get(s), str) for s in STEP_KEYS
    ):
        errors.append("commands must give lint, build, test and smoke.")
    env = data.get("environment")
    if not isinstance(env, list):
        errors.append("environment must be a list.")
    else:
        for entry in env:
            if not isinstance(entry, dict) or not ENV_NAME.match(str(entry.get("name", ""))):
                errors.append("Each environment entry needs a variable name.")
            elif {"value", "default"} & set(entry):
                errors.append(f"environment.{entry['name']} must not carry a value.")
    if find_credentials({MANIFEST_PATH: json.dumps(data)}):
        errors.append("The manifest contains what looks like a credential.")
    return errors


def parse_manifest(text: str) -> dict:
    """Read a manifest Ymer wrote (comment lines, then JSON-compatible YAML)."""
    body = "\n".join(ln for ln in text.splitlines() if not ln.lstrip().startswith("#"))
    try:
        data = json.loads(body)
    except ValueError as exc:
        raise ManifestError(
            "The product manifest is not in the form Ymer writes (JSON-compatible YAML)."
        ) from exc
    errors = validate_manifest(data)
    if errors:
        raise ManifestError("The product manifest is not valid: " + " ".join(errors))
    return data


# Explicit compatibility adapters, for repositories Ymer delivered before the manifest
# existed. Each returns a v1-shaped summary with ``adapted_from`` set, or None.
LEGACY_TITLE = re.compile(r"^# .*, release (\d+)\s*$", re.M)


def _legacy_release_md(files: dict[str, str]) -> dict | None:
    """Ymer 1.0.x: a RELEASE.md headed '# <app>, release N' next to .ymer-ci/."""
    text = files.get("RELEASE.md")
    if not text or not any(p.startswith(f"{CI_DIR}/") for p in files):
        return None
    m = LEGACY_TITLE.search(text)
    if not m:
        return None
    return {
        "schema": SCHEMA,
        "adapted_from": "release-md",
        "project": {"id": None},
        "release": {"number": int(m.group(1))},
    }


ADAPTERS = (("release-md", _legacy_release_md),)


def read_delivered(files: dict[str, str]) -> dict | None:
    """The manifest of a delivered tree: v1 when it has one, else what a compatibility
    adapter can tell, else None (not a tree Ymer delivered)."""
    if MANIFEST_PATH in files:
        return parse_manifest(files[MANIFEST_PATH])
    for _name, adapter in ADAPTERS:
        found = adapter(files)
        if found:
            return found
    return None


# --- the generated files ---------------------------------------------------------------

DEVCONTAINER_IMAGES = {
    "python": "mcr.microsoft.com/devcontainers/python:1-3.12-bookworm",
    "node": "mcr.microsoft.com/devcontainers/javascript-node:1-22-bookworm",
    "go": "mcr.microsoft.com/devcontainers/go:1-1.23-bookworm",
    "rust": "mcr.microsoft.com/devcontainers/rust:1-1-bookworm",
    "dotnet": "mcr.microsoft.com/devcontainers/dotnet:1-8.0-bookworm",
}
DEVCONTAINER_FEATURES = {
    "python": ("ghcr.io/devcontainers/features/python:1", {"version": "3.12"}),
    "node": ("ghcr.io/devcontainers/features/node:1", {"version": "22"}),
    "go": ("ghcr.io/devcontainers/features/go:1", {"version": "1.23"}),
    "rust": ("ghcr.io/devcontainers/features/rust:1", {}),
    "dotnet": ("ghcr.io/devcontainers/features/dotnet:2", {"version": "8.0"}),
}


def devcontainer(info: ReleaseInfo) -> str:
    ecos = []
    for proj in projects(info.files):
        if proj.ecosystem not in ecos:
            ecos.append(proj.ecosystem)
    main = ecos[0] if ecos else "node"
    features = {DEVCONTAINER_FEATURES[e][0]: DEVCONTAINER_FEATURES[e][1] for e in ecos[1:]}
    if info.pack.container:
        features["ghcr.io/devcontainers/features/docker-in-docker:2"] = {}
    spec: dict[str, Any] = {
        "name": info.app or "App",
        "image": DEVCONTAINER_IMAGES[main],
    }
    if features:
        spec["features"] = features
    setup = setup_commands(info.files)
    if setup:
        spec["postCreateCommand"] = " && ".join(f"({c})" for c in setup)
    port = (info.pack.container or {}).get("port")
    if port:
        spec["forwardPorts"] = [int(port)]
    return json.dumps(spec, indent=2) + "\n"


def compose(info: ReleaseInfo) -> str | None:
    spec = info.pack.container or {}
    if not spec.get("port"):
        return None
    port = int(spec["port"])
    lines = [
        "# Run the app as its container: docker compose up --build",
        "services:",
        "  app:",
        "    build: .",
        "    ports:",
        f'      - "{port}:{port}"',
    ]
    if environment(info.files):
        lines += ["    env_file:", "      - path: .env", "        required: false"]
    return "\n".join(lines) + "\n"


def env_example(info: ReleaseInfo) -> str | None:
    env = environment(info.files)
    if not env:
        return None
    out = [
        "# The environment variables the app reads. Copy to .env and fill in; never commit .env."
    ]
    for entry in env:
        note = "secret, " if entry["secret"] else ""
        out.append(f"# {note}used in {', '.join(entry['used_in'])}")
        out.append(f"{entry['name']}=")
    return "\n".join(out) + "\n"


def _commands_block(info: ReleaseInfo) -> str:
    setup = setup_commands(info.files)
    lines = ["```sh", *(setup or ["# nothing to install"])]
    lines += [f"sh {CI_DIR}/{s}.sh   # {s}" for s in STEP_KEYS]
    lines.append("```")
    return "\n".join(lines)


def readme(info: ReleaseInfo) -> str:
    pack = info.pack
    run = run_command(pack)
    parts = [
        f"# {info.app or 'App'}\n",
        f"{pack.summary} Built with {pack.languages}.\n",
        "This repository is yours: edit it by hand or with any tool. Ymer Factory reads it "
        "back when you import it and keeps your changes when it builds the next release.\n",
        "## Get started\n",
        "Open the folder in a dev container (`.devcontainer/`, works with VS Code, "
        "GitHub Codespaces and the `devcontainer` CLI), or install the tools for "
        f"{pack.languages} yourself and run:\n",
        _commands_block(info) + "\n",
    ]
    if run:
        parts.append(f"## Run it\n\n```sh\n{run}\n```\n")
    parts.append(f"More: {pack.run_text().strip()}\n" if pack.run_text().strip() else "")
    if environment(info.files):
        parts.append("## Configuration\n\nCopy `.env.example` to `.env` and fill it in.\n")
    parts.append(
        "## Documentation\n\n"
        f"- [Architecture]({DOCS['architecture']}) and [the stack decision]({DOCS['decisions']})\n"
        f"- [Runbook]({DOCS['runbook']}): run, check, deploy and roll back\n"
        f"- [For coding agents]({DOCS['agents']})\n"
        f"- [Third-party notices]({DOCS['notices']}) and the [SBOM]({SBOM_PATH})\n"
        f"- `{MANIFEST_PATH}`: the product manifest (release, stack, commands, environment)\n"
    )
    return "\n".join(p for p in parts if p)


def agents_md(info: ReleaseInfo) -> str:
    pack = info.pack
    return "\n".join(
        [
            f"# Working on {info.app or 'this app'}\n",
            "Notes for coding agents (and people) changing this repository.\n",
            "## Layout\n",
            pack.layout.strip() + "\n",
            "## Commands\n",
            _commands_block(info) + "\n",
            "Run all four checks before you commit; CI runs the same scripts.\n",
            "## Rules\n",
            f"- `{CI_DIR}/` and `{MANIFEST_PATH}` belong to Ymer: it rewrites them on every "
            "delivery. Change the app, not these.",
            "- Configuration comes from environment variables (see `.env.example`). Never "
            "commit `.env`, keys or tokens.",
            f"- Keep the architecture in `{DOCS['architecture']}` true when you change how the "
            "parts fit together, and add an ADR under `docs/adr/` for a decision that is hard "
            "to undo.",
            "",
        ]
    )


def architecture_md(info: ReleaseInfo) -> str:
    rows = "\n".join(f"| {n} | {k} | {d} |" for n, k, d in info.pack.components)
    body = (
        info.architecture.strip() or "The architecture page was empty when this release was built."
    )
    return (
        f"# Architecture of {info.app or 'the app'}\n\n"
        f"Release {info.number}, built on the {info.pack.name} stack.\n\n"
        "## Components\n\n| Component | Kind | What it does |\n|---|---|---|\n"
        f"{rows}\n\n"
        "## Design\n\nAs designed in Ymer Factory when this release was built:\n\n"
        f"{body}\n"
    )


def adr_md(info: ReleaseInfo) -> str:
    pack = info.pack
    return (
        "# ADR 0001: Build on the "
        f"{pack.name} stack\n\n"
        "Status: accepted\n\n"
        "## Context\n\n"
        f"{info.app or 'The app'} was planned and built in Ymer Factory, which builds every "
        "app on a reviewed stack pack: a fixed set of languages, layout, check scripts and "
        "delivery files.\n\n"
        "## Decision\n\n"
        f"Use {pack.name} ({pack.languages}), pack `{pack.ref}` "
        f"(`{pack.digest}`). {pack.summary} Good for: {pack.good_for}\n\n"
        "## Consequences\n\n"
        f"- The app ships as: {pack.delivers.lower()}.\n"
        f"- Checks are the scripts in `{CI_DIR}/`; CI runs them on every change.\n"
        "- Changing the stack later is a rewrite, not an upgrade: record it as a new ADR.\n"
    )


def runbook_md(info: ReleaseInfo) -> str:
    run = run_command(info.pack)
    parts = [
        f"# Runbook: {info.app or 'the app'}\n",
        "## Set up and check\n",
        _commands_block(info) + "\n",
    ]
    if run:
        parts += [
            "## Run and deploy\n",
            f"```sh\n{run}\n```\n",
            "The `Dockerfile` is the deployable unit: build it in CI, push the image "
            "to your registry, and run it with the variables in `.env.example`.\n",
        ]
    parts += [
        "## Roll back\n",
        "Every Ymer release is one commit (`<app>: release N`). To roll back, revert to the "
        "previous release's commit, or redeploy the image built from it. Data changes "
        "(migrations) are not undone by a code rollback: check the release notes first.\n",
        "## When something fails\n",
        f"- A check fails: run the same script locally (`sh {CI_DIR}/test.sh`) and read its "
        "output.\n"
        "- The app will not start: compare your environment with `.env.example`.\n"
        f"- To see exactly what was released: `{MANIFEST_PATH}` names the release and the "
        "digest of its files.\n",
    ]
    return "\n".join(parts)


def notices_md(info: ReleaseInfo) -> str:
    deps = dependencies(info.files)
    lines = [
        "# Third-party notices\n",
        f"{info.app or 'This app'} uses the open-source packages below. Their licences are "
        "set by their authors and published with each package in its registry; review them "
        "before you redistribute the app. The same list, machine readable, is in "
        f"[`{SBOM_PATH}`]({SBOM_PATH}).\n",
    ]
    if not deps:
        lines.append("The app declares no third-party packages.\n")
    else:
        lines.append("| Package | Ecosystem | Version asked for | Declared in |\n|---|---|---|---|")
        lines += [
            f"| {d['name']} | {d['ecosystem']} | {d['version'] or 'any'} | {d['source']} |"
            for d in deps
        ]
        lines.append("")
    return "\n".join(lines)


def sbom(info: ReleaseInfo) -> str:
    digest = tree_digest(info.files)
    serial = uuid.uuid5(uuid.NAMESPACE_URL, f"ymer:{info.factory_id}:{info.number}:{digest}")
    components = []
    for dep in dependencies(info.files):
        purl = _purl(dep)
        components.append(
            {
                "type": "library",
                "bom-ref": f"{purl}#{dep['source']}",
                "name": dep["name"],
                "version": dep["version"],
                "purl": purl,
                "scope": dep["scope"],
                "properties": [{"name": "ymer:declared-in", "value": dep["source"]}],
            }
        )
    doc = {
        "bomFormat": "CycloneDX",
        "specVersion": "1.5",
        "serialNumber": f"urn:uuid:{serial}",
        "version": 1,
        "metadata": {
            "timestamp": f"{info.when:%Y-%m-%dT%H:%M:%SZ}",
            "tools": {"components": [{"type": "application", "name": "Ymer Factory"}]},
            "component": {
                "type": "application",
                "bom-ref": "app",
                "name": info.app or "App",
                "version": f"release-{info.number}",
                "hashes": [{"alg": "SHA-256", "content": digest}],
            },
            "properties": [
                {"name": "ymer:dependencies", "value": "declared (direct), not resolved"}
            ],
        },
        "components": components,
    }
    return json.dumps(doc, indent=2) + "\n"


def handoff_files(info: ReleaseInfo) -> dict[str, str]:
    """The generated files, by path (``None`` values are left out)."""
    out = {
        "README.md": readme(info),
        ".devcontainer/devcontainer.json": devcontainer(info),
        "compose.yaml": compose(info),
        ".env.example": env_example(info),
        DOCS["agents"]: agents_md(info),
        DOCS["architecture"]: architecture_md(info),
        DOCS["decisions"]: adr_md(info),
        DOCS["runbook"]: runbook_md(info),
        DOCS["notices"]: notices_md(info),
        SBOM_PATH: sbom(info),
    }
    return {k: v for k, v in out.items() if v}


# --- the handoff checklist -------------------------------------------------------------


def checklist(delivered: dict[str, str]) -> list[dict]:
    """What a new owner needs, checked against the files a delivery actually contains."""
    items = []

    def item(key: str, label: str, ok: bool, detail: str = "") -> None:
        items.append({"key": key, "label": label, "ok": ok, "detail": detail})

    try:
        manifest = parse_manifest(delivered[MANIFEST_PATH]) if MANIFEST_PATH in delivered else None
        item("manifest", "Product manifest", manifest is not None, MANIFEST_PATH)
    except ManifestError as exc:
        item("manifest", "Product manifest", False, str(exc))
    item(
        "environment",
        "Reproducible environment",
        ".devcontainer/devcontainer.json" in delivered and "README.md" in delivered,
        "Dev container and README with setup and check commands",
    )
    locks = lockfiles(delivered)
    item(
        "lockfiles",
        "Dependency lock files",
        not locks["missing"],
        "Missing for " + ", ".join(locks["missing"])
        if locks["missing"]
        else (", ".join(locks["present"]) or "No dependencies to lock"),
    )
    docs = [DOCS["architecture"], DOCS["decisions"], DOCS["runbook"], DOCS["agents"]]
    missing = [d for d in docs if d not in delivered]
    item(
        "docs",
        "Architecture, ADR, runbook and AGENTS.md",
        not missing,
        "Missing " + ", ".join(missing) if missing else "",
    )
    item(
        "notices",
        "Licence notices and SBOM",
        DOCS["notices"] in delivered and SBOM_PATH in delivered,
        SBOM_PATH,
    )
    found = find_credentials(delivered)
    item(
        "credentials",
        "No credentials in the files",
        not found,
        "; ".join(f"{f['path']} ({f['reason']})" for f in found[:5]),
    )
    return items
