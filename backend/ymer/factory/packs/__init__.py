"""Stack packs: the kinds of app the Factory can build, as data instead of code.

A stack pack is a folder with a ``pack.json`` manifest (schema ``ymer.stack-pack/v1``,
see ``schema.json`` next to this file) and the files it names:

- what the stack is, for people and for the model (name, summary, languages, layout);
- the sandbox image builds run in, and the test command the build agent runs;
- the check scripts (``lint.sh``, ``build.sh``, ``test.sh``, ``smoke.sh`` and their
  helpers), copied into the app as ``.ymer-ci/``;
- what is added when a release is delivered: files such as ``.gitignore`` or a
  ``Dockerfile``, the "Run it" text of ``RELEASE.md``, and the CI workflow for GitHub
  and GitLab;
- optionally, a reference app (``reference/``) that passes the pack's own checks, and
  a feature template the demo agent writes for each task.

Packs live in ``<root>/<key>/<version>/``. The packs that ship with Ymer
(``builtin/``) are trusted. A server can add packs from more folders
(``YMER_FACTORY_PACK_DIRS``), but each one is loaded only once an admin approves its
exact contents by digest (``YMER_FACTORY_PACK_ALLOW=key@version=sha256:...``), so a pack
cannot change under a server without someone saying so.

A factory pins the pack it was planned with (key, version and digest). Later builds,
checks and deliveries use that exact pack, even after a newer version is installed, and
refuse to run if its files changed.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import shlex
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path, PurePosixPath
from typing import Any

log = logging.getLogger(__name__)

SCHEMA = "ymer.stack-pack/v1"
BUILTIN = Path(__file__).resolve().parent / "builtin"
CI_DIR = ".ymer-ci"
# The check steps every pack provides, as <step>.sh in its checks folder.
STEP_KEYS = ("lint", "build", "test", "smoke")
CI_PROVIDERS = ("github", "gitlab")
KINDS = ("web", "cli", "api", "mobile", "desktop", "library", "service")
STATUSES = ("supported", "experimental")
# static: a release opens in the browser as it is. container: the app's container image
# is started and served at its own address (see ymer.factory.previews).
PREVIEWS = ("static", "container")
CONTAINER_KEYS = {"dockerfile", "port", "path", "args", "ready_seconds"}
# The design section of a pack with a user interface (see ymer.factory.design).
DESIGN_SYSTEMS = ("web", "native")
DESIGN_KEYS = {"system", "guide", "starter", "tokens"}
MAX_GUIDE_CHARS = 8000
# The programs a pack's test command may start. The sandbox has no network and runs as
# nobody, so this is about keeping manifests reviewable, not about containment.
PROGRAMS = frozenset(
    {"cd", "sh", "node", "npm", "npx", "python", "python3", "pytest", "go", "cargo", "dotnet"}
)
KEY_RE = re.compile(r"^[a-z][a-z0-9-]{1,38}[a-z0-9]$")
IMAGE_RE = re.compile(r"^[a-z0-9][a-z0-9._/-]*:[A-Za-z0-9._-]+(@sha256:[0-9a-f]{64})?$")
DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
TEXT_LIMITS = {
    "name": 80,
    "summary": 300,
    "good_for": 300,
    "languages": 200,
    "test_command": 200,
    "delivers": 200,
    "layout": 2000,
}
MAX_PACK_BYTES = 2_000_000


class PackError(Exception):
    """A pack is invalid, unknown, not approved or changed; the message is safe to show."""


@dataclass(frozen=True)
class Pack:
    key: str
    version: int
    digest: str
    name: str
    summary: str
    good_for: str
    languages: str
    test_command: str
    delivers: str
    layout: str
    image: str
    sandbox_test: str
    kind: str
    platforms: tuple[str, ...]
    status: str
    preview: str | None
    # How the delivered container is built and tried (None when the stack ships none):
    # {dockerfile, port, path, ready_seconds} for a server, {dockerfile, args} for a tool.
    container: Mapping[str, Any] | None
    # {system, guide, starter, tokens} for stacks with a designed UI, else None.
    design: Mapping[str, Any] | None
    builtin: bool
    components: tuple[tuple[str, str, str], ...]
    keywords: tuple[str, ...]
    # Relative path in the pack -> text, for every file the manifest uses.
    files: Mapping[str, str] = field(repr=False)
    manifest: Mapping[str, Any] = field(repr=False)
    # Where the pack was loaded from, so a pinned build can check it is still there.
    path: Path | None = field(default=None, repr=False, compare=False)

    @property
    def ref(self) -> str:
        return f"{self.key}@{self.version}"

    @property
    def pin(self) -> dict:
        return {"key": self.key, "version": self.version, "digest": self.digest}

    # --- what the pack adds to an app ---------------------------------------------------

    def ci_files(self) -> dict[str, str]:
        """The ``.ymer-ci/`` files: one script per check step, plus their helpers."""
        folder = self.manifest["checks"].rstrip("/") + "/"
        return {
            f"{CI_DIR}/{path[len(folder) :]}": text
            for path, text in sorted(self.files.items())
            if path.startswith(folder)
        }

    def deliver_files(self) -> dict[str, str]:
        """Files added to a delivered release (unless the app already has them)."""
        files = self.manifest.get("deliver", {}).get("files", {})
        return {dest: self.files[src] for dest, src in files.items()}

    def run_text(self) -> str:
        src = self.manifest["deliver"].get("run")
        return self.files[src] if src else ""

    def ci_workflow(self, provider: str) -> str | None:
        src = self.manifest["deliver"].get("ci", {}).get(provider)
        return self.files[src] if src else None

    def design_guide(self) -> str:
        """The design rules the build agent follows (empty for stacks without a UI)."""
        return self.files[self.design["guide"]] if self.design else ""

    def design_files(self) -> dict[str, str]:
        """The starter design system added to the app before its first task."""
        if not self.design:
            return {}
        return {dest: self.files[src] for dest, src in self.design["starter"].items()}

    def reference_files(self, app: str = "App") -> dict[str, str]:
        """The reference app, with ``{{app}}`` filled in (empty when the pack has none)."""
        folder = self.manifest.get("reference")
        if not folder:
            return {}
        folder = folder.rstrip("/") + "/"
        values = app_values(app)
        return {
            **self.design_files(),  # the reference app is built on the starter design system
            **{
                path[len(folder) :]: fill(text, **values)
                for path, text in sorted(self.files.items())
                if path.startswith(folder)
            },
        }

    def feature_files(self, *, name: str, title: str, detail: str, app: str) -> dict[str, str]:
        """What the demo agent writes for one task (empty when the pack has no template)."""
        values = {
            **app_values(app),
            "name": name,
            "title": one_line(title),
            "title_json": json.dumps(title),
            "detail": one_line(detail),
        }
        return {
            fill(dest, **values): fill(self.files[src], **values)
            for dest, src in (self.manifest.get("feature") or {}).items()
        }

    def describe(self) -> dict:
        """The pack as the API shows it."""
        return {
            "key": self.key,
            "version": self.version,
            "digest": self.digest,
            "name": self.name,
            "summary": self.summary,
            "good_for": self.good_for,
            "languages": self.languages,
            "test_command": self.test_command,
            "delivers": self.delivers,
            "image": self.image,
            "sandbox_test": self.sandbox_test,
            "layout": self.layout,
            "kind": self.kind,
            "platforms": list(self.platforms),
            "status": self.status,
            "preview": self.preview,
            "container": dict(self.container) if self.container else None,
            "design": self.design["system"] if self.design else None,
            "builtin": self.builtin,
        }


def one_line(text: str) -> str:
    """Text safe inside a code comment or a quoted string: one line, no quotes or
    comment ends."""
    cleaned = re.sub(r"[\"'`\\$<>{}]|\*/", "", " ".join(str(text or "").split()))
    return cleaned.strip()[:200]


def app_values(app: str) -> dict[str, str]:
    """{{app}} (a display name), {{slug}} (app-name) and {{id}} (appname, for bundle ids)."""
    name = one_line(app) or "App"
    words = re.findall(r"[a-z0-9]+", name.lower())
    slug = "-".join(words)[:50].strip("-") or "app"
    ident = "".join(words)[:30] or "app"
    if not ident[0].isalpha():
        ident = f"app{ident}"
    return {"app": name, "slug": slug, "id": ident}


def fill(text: str, **values: str) -> str:
    for key, value in values.items():
        text = text.replace("{{" + key + "}}", value)
    return text


# --- reading and checking a pack ---------------------------------------------------------


def safe_rel(path: Any, what: str) -> str:
    """A relative path inside the pack, or PackError."""
    if not isinstance(path, str) or not path or "\\" in path or "\x00" in path:
        raise PackError(f"{what} is not a relative path.")
    p = PurePosixPath(path)
    if p.is_absolute() or any(part in ("..", "", ".") for part in p.parts):
        raise PackError(f"{what} ({path}) leaves the pack folder.")
    if str(p) != path.rstrip("/"):
        # "./ci" or "ci//x" would pass the checks above but never match a file key.
        raise PackError(f"{what} ({path}) must be written plainly, like {str(p)!r}.")
    return str(p)


def safe_dest(path: Any, what: str) -> str:
    """A path a pack writes into an app: relative, inside the app, never into .git."""
    rel = safe_rel(path, what)
    if rel.split("/", 1)[0] in (".git", CI_DIR):
        raise PackError(f"{what} ({path}) may not write into {rel.split('/', 1)[0]}/.")
    return rel


def read_tree(folder: Path) -> dict[str, bytes]:
    """Every file under ``folder``; links are refused, so a pack cannot point outside."""
    out: dict[str, bytes] = {}
    total = 0
    for path in sorted(folder.rglob("*")):
        if path.is_symlink():
            raise PackError(f"{path.relative_to(folder)} is a link; packs hold plain files.")
        if path.is_file():
            data = path.read_bytes()
            total += len(data)
            if total > MAX_PACK_BYTES:
                raise PackError(f"The pack is larger than {MAX_PACK_BYTES} bytes.")
            out[path.relative_to(folder).as_posix()] = data
    return out


def digest_of(tree: Mapping[str, bytes]) -> str:
    """One digest over every file name and content, independent of where the pack sits."""
    h = hashlib.sha256()
    for path in sorted(tree):
        h.update(path.encode() + b"\0" + hashlib.sha256(tree[path]).hexdigest().encode() + b"\n")
    return f"sha256:{h.hexdigest()}"


def check_command(command: Any) -> str:
    """A test command: programs from the allowed list joined by ``&&``, nothing else."""
    if not isinstance(command, str) or not command.strip() or len(command) > 300:
        raise PackError("sandbox.test must be a short command.")
    if re.search(r"[;|&`<>\n]|\$[({]", command.replace("&&", " ")):
        raise PackError(
            "sandbox.test may only join commands with &&; it may not use ;, |, &, "
            "redirects or substitutions."
        )
    for part in command.split("&&"):
        try:
            words = shlex.split(part)
        except ValueError as exc:
            raise PackError(f"sandbox.test is not a valid command: {exc}") from exc
        if not words:
            raise PackError("sandbox.test has an empty command.")
        if words[0] not in PROGRAMS:
            raise PackError(
                f"sandbox.test runs {words[0]!r}, which is not an allowed program "
                f"({', '.join(sorted(PROGRAMS))})."
            )
    return command


def check_container(container: Any, deliver: Any) -> dict | None:
    """The ``container`` section: which Dockerfile the app ships, and how to try it.

    A server names the ``port`` it listens on (and optionally the ``path`` to open and how
    many ``ready_seconds`` it may take to answer); a tool names the ``args`` a smoke run
    passes (like ``["--help"]``). Exactly one of the two."""
    if container is None:
        return None
    if not isinstance(container, dict) or set(container) - CONTAINER_KEYS:
        raise PackError(f"container may hold {', '.join(sorted(CONTAINER_KEYS))}.")
    dockerfile = safe_dest(container.get("dockerfile", "Dockerfile"), "container.dockerfile")
    delivered = (deliver or {}).get("files", {}) if isinstance(deliver, dict) else {}
    if dockerfile not in delivered:
        raise PackError(f"container.dockerfile ({dockerfile}) must be one of deliver.files.")
    out: dict[str, Any] = {"dockerfile": dockerfile}
    port, args = container.get("port"), container.get("args")
    if (port is None) == (args is None):
        raise PackError("container needs either a port (a server) or args (a tool).")
    if port is not None:
        if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
            raise PackError("container.port must be a port number.")
        path = container.get("path", "/")
        if not isinstance(path, str) or not re.fullmatch(r"/[A-Za-z0-9._~/-]{0,200}", path):
            raise PackError("container.path must be a plain path starting with /.")
        ready = container.get("ready_seconds", 60)
        if isinstance(ready, bool) or not isinstance(ready, int) or not 5 <= ready <= 600:
            raise PackError("container.ready_seconds must be 5 to 600.")
        out |= {"port": port, "path": path, "ready_seconds": ready}
    else:
        if (
            not isinstance(args, list)
            or len(args) > 10
            or not all(isinstance(a, str) and 0 < len(a) <= 100 for a in args)
        ):
            raise PackError("container.args must be a short list of words.")
        out["args"] = list(args)
    return out


def check_design(design: Any, need: Any) -> dict | None:
    """The ``design`` section: the design ``guide`` the build agent follows, the
    ``starter`` files (app path -> pack file) added before the first task, which of them
    holds the colour ``tokens`` the design check measures, and the ``system`` (``web``
    for CSS custom properties, ``native`` for a theme module with light and dark
    palettes)."""
    if design is None:
        return None
    if not isinstance(design, dict) or set(design) - DESIGN_KEYS:
        raise PackError(f"design may hold {', '.join(sorted(DESIGN_KEYS))}.")
    system = design.get("system")
    if system not in DESIGN_SYSTEMS:
        raise PackError(f"design.system must be one of {', '.join(DESIGN_SYSTEMS)}.")
    guide = need(design.get("guide"), "design.guide")
    starter = design.get("starter")
    if not isinstance(starter, dict) or not starter:
        raise PackError("design.starter must map app paths to pack files.")
    out_starter = {}
    for dest, src in starter.items():
        dest = safe_dest(dest, "A design starter file")
        out_starter[dest] = need(src, f"design.starter[{dest!r}]")
    tokens = design.get("tokens")
    if tokens not in out_starter:
        raise PackError("design.tokens must be one of the design.starter files.")
    return {"system": system, "guide": guide, "starter": out_starter, "tokens": tokens}


def _text(m: Mapping, key: str) -> str:
    value = m.get(key)
    if not isinstance(value, str) or not value.strip():
        raise PackError(f"{key} is required.")
    if len(value) > TEXT_LIMITS[key]:
        raise PackError(f"{key} is longer than {TEXT_LIMITS[key]} characters.")
    return value


def load_pack(folder: Path, *, builtin: bool = False) -> Pack:
    """Read and check the pack in ``folder`` (``<root>/<key>/<version>``)."""
    tree = read_tree(folder)
    if "pack.json" not in tree:
        raise PackError(f"No pack.json in {folder}.")
    try:
        m = json.loads(tree["pack.json"].decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PackError(f"pack.json is not valid JSON: {exc}") from exc
    if not isinstance(m, dict):
        raise PackError("pack.json must be an object.")
    if m.get("schema") != SCHEMA:
        raise PackError(f"pack.json must say schema: {SCHEMA!r}.")
    known = set(json.loads((Path(__file__).parent / "schema.json").read_text())["properties"])
    extra = sorted(set(m) - known)
    if extra:
        raise PackError(f"pack.json has unknown fields: {', '.join(extra)}.")

    key = m.get("key")
    if not isinstance(key, str) or not KEY_RE.match(key):
        raise PackError("key must be 3-40 lowercase letters, digits and dashes.")
    version = m.get("version")
    if isinstance(version, bool) or not isinstance(version, int) or not 1 <= version <= 9999:
        raise PackError("version must be a whole number from 1 to 9999.")
    if folder.name != str(version) or folder.parent.name != key:
        raise PackError(f"The {key}@{version} pack must sit in {key}/{version}/.")
    status = m.get("status", "experimental")
    if status not in STATUSES:
        raise PackError(f"status must be one of {', '.join(STATUSES)}.")
    kind = m.get("kind")
    if kind not in KINDS:
        raise PackError(f"kind must be one of {', '.join(KINDS)}.")
    platforms = m.get("platforms")
    if (
        not isinstance(platforms, list)
        or not platforms
        or not all(isinstance(p, str) and re.fullmatch(r"[a-z0-9-]{2,20}", p) for p in platforms)
    ):
        raise PackError("platforms must be a list of short lowercase names.")
    preview = m.get("preview")
    if preview is not None and preview not in PREVIEWS:
        raise PackError(f"preview must be one of {', '.join(PREVIEWS)}.")
    container = check_container(m.get("container"), m.get("deliver"))
    if preview == "container" and (container is None or "port" not in container):
        raise PackError("preview container needs a container with a port.")

    texts = {k: _text(m, k) for k in TEXT_LIMITS}
    sandbox = m.get("sandbox")
    if not isinstance(sandbox, dict) or set(sandbox) - {"image", "test"}:
        raise PackError("sandbox must hold image and test.")
    image = sandbox.get("image")
    if not isinstance(image, str) or not IMAGE_RE.match(image):
        raise PackError("sandbox.image must be an image name with a tag (name:tag).")
    test = check_command(sandbox.get("test"))

    def need(path: Any, what: str) -> str:
        rel = safe_rel(path, what)
        if rel not in tree:
            raise PackError(f"{what} names {rel}, which is not in the pack.")
        try:
            tree[rel].decode("utf-8")
        except UnicodeDecodeError as exc:
            raise PackError(f"{rel} is not UTF-8 text.") from exc
        return rel

    checks = safe_rel(m.get("checks"), "checks")
    for step in STEP_KEYS:
        need(f"{checks}/{step}.sh", f"The {step} check")
    deliver = m.get("deliver")
    if not isinstance(deliver, dict) or set(deliver) - {"files", "run", "ci"}:
        raise PackError("deliver may hold files, run and ci.")
    files = deliver.get("files", {})
    if not isinstance(files, dict):
        raise PackError("deliver.files must map app paths to pack files.")
    for dest, src in files.items():
        safe_dest(dest, "A delivered file")
        need(src, f"deliver.files[{dest!r}]")
    if deliver.get("run") is not None:
        need(deliver["run"], "deliver.run")
    ci = deliver.get("ci", {})
    if not isinstance(ci, dict) or set(ci) - set(CI_PROVIDERS):
        raise PackError(f"deliver.ci may name {', '.join(CI_PROVIDERS)}.")
    for provider, src in ci.items():
        need(src, f"deliver.ci.{provider}")
    reference = m.get("reference")
    if reference is not None:
        ref = safe_rel(reference, "reference").rstrip("/") + "/"
        if not any(p.startswith(ref) for p in tree):
            raise PackError("reference names an empty folder.")
    feature = m.get("feature") or {}
    if not isinstance(feature, dict):
        raise PackError("feature must map app paths to pack files.")
    for dest, src in feature.items():
        safe_dest(dest, "A feature file")
        need(src, f"feature[{dest!r}]")
    components = m.get("components", [])
    if not isinstance(components, list) or not all(
        isinstance(c, dict) and all(isinstance(c.get(k), str) for k in ("name", "kind", "detail"))
        for c in components
    ):
        raise PackError("components must be a list of {name, kind, detail}.")
    design = check_design(m.get("design"), need)
    if design and len(tree[design["guide"]]) > MAX_GUIDE_CHARS:
        raise PackError(f"design.guide is longer than {MAX_GUIDE_CHARS} characters.")
    keywords = m.get("keywords", [])
    if not isinstance(keywords, list) or not all(isinstance(k, str) for k in keywords):
        raise PackError("keywords must be a list of words.")

    return Pack(
        key=key,
        version=version,
        digest=digest_of(tree),
        image=image,
        sandbox_test=test,
        kind=kind,
        platforms=tuple(platforms),
        status=status,
        preview=preview,
        container=container,
        design=design,
        builtin=builtin,
        components=tuple((c["name"], c["kind"], c["detail"]) for c in components),
        keywords=tuple(k.lower() for k in keywords),
        files={p: d.decode("utf-8", errors="replace") for p, d in tree.items()},
        manifest=m,
        path=folder,
        **texts,
    )


# --- the catalog ------------------------------------------------------------------------


def parse_allow(text: str | None) -> dict[str, str]:
    """``key@version=sha256:...,...`` -> {"key@version": "sha256:..."}."""
    out = {}
    for item in (text or "").replace("\n", ",").split(","):
        item = item.strip()
        if not item:
            continue
        ref, _, digest = item.partition("=")
        if not DIGEST_RE.match(digest.strip()):
            raise PackError(f"YMER_FACTORY_PACK_ALLOW entry {item!r} needs =sha256:<64 hex>.")
        out[ref.strip()] = digest.strip()
    return out


@dataclass
class Catalog:
    packs: dict[tuple[str, int], Pack]
    # Packs found but not loaded, with the reason: unapproved, changed or invalid.
    rejected: list[dict]

    def versions(self, key: str) -> list[Pack]:
        return sorted((p for (k, _v), p in self.packs.items() if k == key), key=lambda p: p.version)

    def latest(self, key: str) -> Pack | None:
        found = self.versions(key)
        return found[-1] if found else None

    def keys(self) -> list[str]:
        """Pack keys, built-in ones first in their usual order, then the rest by key."""
        seen: dict[str, None] = {}
        for p in sorted(self.packs.values(), key=lambda p: (not p.builtin, _order(p.key))):
            seen.setdefault(p.key, None)
        return list(seen)

    def get(self, ref: str) -> Pack:
        """A pack by ``key`` (its newest version) or ``key@version``."""
        key, _, version = ref.partition("@")
        pack = self.packs.get((key, int(version))) if version.isdigit() else self.latest(key)
        if pack is None:
            raise PackError(f"There is no stack pack {ref!r} on this server.")
        return pack

    def resolve(self, pin: Mapping | None, key: str | None = None) -> Pack:
        """The pinned pack, checked against its digest; with no pin, the newest of ``key``."""
        if pin:
            pack = self.packs.get((str(pin.get("key")), int(pin.get("version") or 0)))
            ref = f"{pin.get('key')}@{pin.get('version')}"
            if pack is None:
                raise PackError(
                    f"This factory was planned with the {ref} stack pack, which is not "
                    "installed on this server any more."
                )
            if pin.get("digest") and pin["digest"] != pack.digest:
                raise PackError(
                    f"The {ref} stack pack changed since this factory was planned "
                    f"(expected {pin['digest'][:19]}..., found {pack.digest[:19]}...). "
                    "Restore the pack, or plan the factory again to use the new one."
                )
            check_on_disk(pack, ref)
            return pack
        return self.get(key or DEFAULT)

    def describe(self) -> list[dict]:
        return [self.latest(k).describe() for k in self.keys()]


def check_on_disk(pack: Pack, ref: str) -> None:
    """The catalog is cached for the life of the process; an extra pack can be removed or
    edited meanwhile. A pinned build must not go on with a pack that is gone or changed."""
    if pack.builtin or pack.path is None:
        return  # built-in packs ship with the code and change only with it
    try:
        tree = read_tree(pack.path) if (pack.path / "pack.json").is_file() else None
        found = digest_of(tree) if tree else None
    except (PackError, OSError):
        found = None
    if found is None:
        raise PackError(
            f"The {ref} stack pack is no longer in {pack.path}. Restore it, or plan the "
            "factory again with another pack."
        )
    if found != pack.digest:
        raise PackError(
            f"The {ref} stack pack's files changed on disk since the server loaded it "
            f"(loaded {pack.digest[:19]}..., found {found[:19]}...). Restart the server "
            "after approving the new digest, or restore the pack."
        )


ORDER = ("static-web", "python-cli", "flask-react", "node-cli", "python-api")
DEFAULT = "flask-react"


def _order(key: str) -> tuple[int, str]:
    return (ORDER.index(key) if key in ORDER else len(ORDER), key)


def scan(root: Path) -> Iterator[Path]:
    if not root.is_dir():
        return
    for key_dir in sorted(p for p in root.iterdir() if p.is_dir() and not p.name.startswith(".")):
        yield from sorted(p for p in key_dir.iterdir() if p.is_dir())


def build_catalog(extra_dirs: str | None = None, allow: str | None = None) -> Catalog:
    packs: dict[tuple[str, int], Pack] = {}
    rejected: list[dict] = []
    for folder in scan(BUILTIN):
        pack = load_pack(folder, builtin=True)  # a broken built-in pack is a bug: fail loudly
        packs[(pack.key, pack.version)] = pack
    approved = parse_allow(allow)
    for root in [Path(d.strip()) for d in (extra_dirs or "").split(",") if d.strip()]:
        for folder in scan(root):
            ref = f"{folder.parent.name}@{folder.name}"
            try:
                pack = load_pack(folder)
            except (PackError, OSError) as exc:
                rejected.append({"ref": ref, "path": str(folder), "reason": str(exc)})
                continue
            reason = None
            if (pack.key, pack.version) in packs:
                reason = f"{pack.ref} is already installed; give the new pack a new version."
            elif approved.get(pack.ref) is None:
                reason = (
                    f"Not approved. To install it, add {pack.ref}={pack.digest} to "
                    "YMER_FACTORY_PACK_ALLOW."
                )
            elif approved[pack.ref] != pack.digest:
                reason = (
                    f"Its files changed since it was approved (approved {approved[pack.ref]}, "
                    f"found {pack.digest})."
                )
            if reason:
                rejected.append(
                    {"ref": pack.ref, "path": str(folder), "digest": pack.digest, "reason": reason}
                )
                continue
            packs[(pack.key, pack.version)] = pack
    for item in rejected:
        log.warning("Stack pack %s not loaded: %s", item["ref"], item["reason"])
    return Catalog(packs, rejected)


@cache
def _cached(extra_dirs: str | None, allow: str | None) -> Catalog:
    return build_catalog(extra_dirs, allow)


def catalog() -> Catalog:
    """The packs this server can build with (built in, plus approved extra packs)."""
    from ymer.config import get_settings

    settings = get_settings()
    return _cached(settings.factory_pack_dirs, settings.factory_pack_allow)


def get_pack(ref: str | Pack | None) -> Pack:
    """A pack by key or ``key@version``; unknown or empty keys get the default pack, as
    stacks always did."""
    if isinstance(ref, Pack):
        return ref
    cat = catalog()
    try:
        return cat.get(ref or DEFAULT)
    except PackError:
        return cat.get(DEFAULT)


def pack_for(pin: Mapping | None, key: str | None = None) -> Pack:
    """The pack a run, check run or release recorded. Strict: a pin whose pack is gone or
    changed, or an unknown key, raises PackError instead of building with another stack.
    Rows from before pins existed (no pin) use the newest pack of their stack."""
    return catalog().resolve(pin, key)


def for_project(project: Any, key: str | None = None) -> Pack:
    """The pack a factory builds with: its pinned pack when it matches ``key`` (or the
    project's stack), else the newest pack of that stack. Raises PackError when the pinned
    pack is missing or changed."""
    want = key or getattr(project, "stack", None) or DEFAULT
    pin = getattr(project, "stack_pack", None)
    if pin and pin.get("key") == want:
        return catalog().resolve(pin)
    return get_pack(want)
