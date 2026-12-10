"""Packaging a release: the files people download or push, and what changed.

A release keeps the app exactly as the build wrote it. When it is delivered (a zip, or a
push to a git repository) a few standard files are added for the stack, unless the build
already wrote a file with that name:

- ``RELEASE.md``: what the app is, which release this is, and how to run and test it;
- the stack pack's delivery files, such as ``.gitignore`` and a ``Dockerfile`` for
  stacks delivered as a container. Ymer does not build the image: that needs network and
  a Docker daemon, so it is left to the team's own CI or ``docker build``.

- the checks: the ``.ymer-ci/`` scripts Ymer ran before the release, and a CI workflow
  that runs them (GitHub Actions and/or GitLab CI, see ``ymer.factory.workflows``). The
  scripts always come from Ymer's templates, so the CI runs exactly what Ymer checked.

- the handoff files (``ymer.factory.handoff``): the product manifest
  ``.ymer/product.yaml``, a dev container, README, AGENTS.md, architecture docs, an ADR,
  a runbook, licence notices and an SBOM, so the customer can own and run the app
  without Ymer.

These files come from the stack pack and the release, not from the model.
"""

import io
import zipfile
from datetime import datetime

from ymer.factory.ci_scripts import ci_files
from ymer.factory.handoff import MANIFEST_PATH, ReleaseInfo, dump_manifest, handoff_files
from ymer.factory.handoff import product_manifest as make_manifest
from ymer.factory.packs import Pack, get_pack
from ymer.factory.workflows import PROVIDERS, workflow_files


def release_readme(
    app: str,
    number: int,
    stack_key: str | Pack,
    notes: str | None,
    when: datetime,
    requests: list[str] | None = None,
) -> str:
    stack = get_pack(stack_key)
    parts = [
        f"# {app or 'App'}, release {number}\n",
        f"Built by Ymer Factory on {when:%Y-%m-%d} with the {stack.name} stack "
        f"({stack.languages}). Delivered as: {stack.delivers.lower()}.\n",
    ]
    if notes:
        parts.append(f"## Release notes\n\n{notes.strip()}\n")
    if requests:
        lines = "\n".join(f"- {r}" for r in requests)
        parts.append(f"## Changes requested and built in this release\n\n{lines}\n")
    parts.append(f"## Run it\n\n{stack.run_text()}")
    parts.append(
        "## Checks\n\nYmer ran these before the release; your CI runs the same scripts "
        "(`.github/workflows/ymer-checks.yml` or `.gitlab-ci.yml`):\n\n"
        "```sh\nsh .ymer-ci/lint.sh\nsh .ymer-ci/build.sh\nsh .ymer-ci/test.sh\n"
        "sh .ymer-ci/smoke.sh\n```\n"
    )
    return "\n".join(parts)


def package_files(
    files: dict[str, str],
    *,
    app: str,
    number: int,
    stack: str | Pack,
    notes: str | None,
    when: datetime,
    requests: list[str] | None = None,
    ci: tuple[str, ...] = PROVIDERS,
    factory_id: str | None = None,
    architecture: str = "",
    handoff: bool = True,
) -> dict[str, str]:
    """The release's files plus the standard ones it does not already have, and the check
    scripts (always Ymer's own). ``ci`` names the CI systems to write a workflow for.
    With ``factory_id`` the product manifest is written too (Ymer's own, like the checks).
    ``handoff=False`` packages a release as Ymer delivered it before YM-05 (no handoff
    files), which is what an upgrade of such a repository merges against."""
    pack = get_pack(stack)
    info = ReleaseInfo(
        factory_id=factory_id or "unknown",
        app=app,
        number=number,
        when=when,
        pack=pack,
        files=dict(files),
        architecture=architecture,
    )
    extra = {
        "RELEASE.md": release_readme(app, number, pack, notes, when, requests),
        **pack.deliver_files(),
        **workflow_files(pack, ci),
        **(handoff_files(info) if handoff else {}),
    }
    out = dict(files)
    for path, content in extra.items():
        if content and path not in out:
            out[path] = content
    out.update(ci_files(pack))
    if factory_id:
        out[MANIFEST_PATH] = dump_manifest(make_manifest(info))
    else:
        out.pop(MANIFEST_PATH, None)  # never deliver a manifest Ymer did not write
    return out


def zip_bytes(files: dict[str, str], folder: str) -> bytes:
    """A zip with every file under one top-level folder, in a stable order."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(files):
            info = zipfile.ZipInfo(f"{folder}/{path}", date_time=(2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            archive.writestr(info, files[path])
    return buffer.getvalue()


def changes_between(old: dict[str, str] | None, new: dict[str, str]) -> dict[str, list[str]]:
    old = old or {}
    return {
        "added": sorted(p for p in new if p not in old),
        "changed": sorted(p for p in new if p in old and old[p] != new[p]),
        "removed": sorted(p for p in old if p not in new),
    }


def slug(text: str) -> str:
    out = "".join(c if c.isalnum() else "-" for c in (text or "app").lower())
    return "-".join(part for part in out.split("-") if part)[:60] or "app"
