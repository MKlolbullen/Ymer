"""Meeting a customer's repository halfway: upgrades and imports (YM-05-03, YM-05-05).

The customer owns the repository a release is pushed to, and may change it by hand. So
neither direction overwrites the other:

- **Upgrade (push)**: a three-way merge per file. The *base* is what Ymer delivered to
  that branch last time (the release its product manifest names, packaged exactly as it
  was delivered), *ours* is the branch as it is now, and *theirs* is the new release as
  delivered. Human changes Ymer did not also change are kept; changes both made to one
  text file are merged line by line; changes that overlap are conflicts. A push with an
  unresolved conflict does not happen: the plan shows each one, and the person picks a
  side per file (``repo`` or ``ymer``) or fixes it in the repository and plans again.
- **Import**: the same, the other way. The base is the release the repository came
  from, ours is the factory's working files, theirs is the repository at one pinned
  commit (minus what Ymer generates). Human changes become the working files the next
  build starts from.

Plans also list new database migrations, since a code rollback does not undo them.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from ymer.factory.handoff import MANIFEST_PATH, ymer_owned
from ymer.factory.merge import Files, diff, merge

MAX_SHOWN_CHARS = 20_000
MIGRATION = re.compile(
    r"(^|/)(migrations?|alembic/versions|db/migrate|prisma/migrations|Migrations)/|\.sql$"
)


@dataclass
class Plan:
    files: Files  # the result, when there is no unresolved conflict
    base_release: int | None
    head_sha: str | None
    kept: list[str] = field(default_factory=list)  # human changes that survive
    added: list[str] = field(default_factory=list)
    changed: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    merged: list[str] = field(default_factory=list)  # both changed, merged line by line
    conflicts: list[dict] = field(default_factory=list)  # unresolved
    resolved: dict[str, str] = field(default_factory=dict)
    migrations: list[str] = field(default_factory=list)
    adapted_from: str | None = None

    @property
    def blocked(self) -> bool:
        return bool(self.conflicts)

    def summary(self) -> dict:
        """What is recorded with the push or import (no file contents)."""
        return {
            "base_release": self.base_release,
            "head_sha": self.head_sha,
            "kept": self.kept,
            "added": self.added,
            "changed": self.changed,
            "removed": self.removed,
            "merged": self.merged,
            "conflicts": [c["path"] for c in self.conflicts],
            "resolved": self.resolved,
            "migrations": self.migrations,
            "adapted_from": self.adapted_from,
        }

    def json(self) -> dict:
        """The plan as the API shows it, with each conflict's two sides to compare."""
        return {**self.summary(), "conflicts": self.conflicts, "blocked": self.blocked}


def _shown(text: str | None) -> str | None:
    if text is None:
        return None
    return text if len(text) <= MAX_SHOWN_CHARS else text[:MAX_SHOWN_CHARS] + "\n…(cut)"


def three_way(
    base: Files,
    ours: Files,
    theirs: Files,
    *,
    resolutions: dict[str, str] | None = None,
    ours_label: str = "repo",
    theirs_label: str = "ymer",
) -> tuple[Files, list[str], list[dict], dict[str, str]]:
    """Merge ``theirs`` into ``ours`` against ``base``. Returns (files, merged paths,
    unresolved conflicts, applied resolutions). A resolution names the side to keep by
    its label: ``ours_label`` (the side merged into) or ``theirs_label`` (incoming)."""
    resolutions = resolutions or {}
    result = merge(base, ours, diff(base, theirs))
    files = dict(result.files)
    merged = sorted(
        p
        for p in result.changed
        if p in ours and p in theirs and ours[p] not in (base.get(p), theirs[p])
    )
    conflicts, applied = [], {}
    for path in result.conflicts:
        choice = resolutions.get(path)
        if choice == ours_label:
            if path in ours:
                files[path] = ours[path]
            else:
                files.pop(path, None)
            applied[path] = choice
        elif choice == theirs_label:
            if path in theirs:
                files[path] = theirs[path]
            else:
                files.pop(path, None)
            applied[path] = choice
        else:
            conflicts.append(
                {
                    "path": path,
                    "kind": "deleted" if path not in ours or path not in theirs else "edited",
                    "base": _shown(base.get(path)),
                    ours_label: _shown(ours.get(path)),
                    theirs_label: _shown(theirs.get(path)),
                }
            )
    return files, merged, conflicts, applied


def plan_push(
    *,
    base: Files | None,
    base_release: int | None,
    head: Files | None,
    head_sha: str | None,
    target: Files,
    resolutions: dict[str, str] | None = None,
    adapted_from: str | None = None,
) -> Plan:
    """How a delivered release meets a branch. ``head`` None: the branch does not exist
    yet. ``base`` None: Ymer cannot tell what it delivered there before (a repository it
    never pushed to), so every file both sides have and that differs is a conflict."""
    if head is None:
        return Plan(
            files=dict(target),
            base_release=None,
            head_sha=None,
            added=sorted(target),
            migrations=sorted(p for p in target if MIGRATION.search(p)),
        )
    base = base if base is not None else {}
    files, merged, conflicts, applied = three_way(base, head, target, resolutions=resolutions)
    # Ymer's own files always come from the release, whatever the branch did to them.
    for path in list(files):
        if ymer_owned(path) and path not in target:
            files.pop(path)
    for path, content in target.items():
        if ymer_owned(path):
            files[path] = content
    conflicts = [c for c in conflicts if not ymer_owned(c["path"])]
    # Human changes since the base (edits, new files, deletions) that the result keeps.
    kept = sorted(
        p
        for p in set(head) | set(base)
        if not ymer_owned(p) and head.get(p) != base.get(p) and files.get(p) == head.get(p)
    )
    changes = diff(head, files)
    new_paths = [p for p in changes if p not in head and files.get(p) is not None]
    return Plan(
        files=files,
        base_release=base_release,
        head_sha=head_sha,
        kept=kept,
        added=sorted(new_paths),
        changed=sorted(p for p in changes if p in head and files.get(p) is not None),
        removed=sorted(p for p in changes if files.get(p) is None),
        merged=merged,
        conflicts=conflicts,
        resolved=applied,
        migrations=sorted(p for p in new_paths if MIGRATION.search(p)),
        adapted_from=adapted_from,
    )


def importable(repo: Files, delivered_base: Files | None, release_base: Files | None) -> Files:
    """The repository's files that belong in the factory's working files: without Ymer's
    own files, and without the packaging Ymer added on delivery unless a person changed
    it (a README the customer rewrote is theirs now)."""
    out = {}
    for path, content in repo.items():
        if ymer_owned(path) or path == MANIFEST_PATH:
            continue
        if (
            delivered_base is not None
            and path in delivered_base
            and path not in (release_base or {})
            and delivered_base[path] == content
        ):
            continue  # packaging, as Ymer delivered it
        out[path] = content
    return out


def plan_import(
    *,
    base: Files | None,
    base_release: int | None,
    working: Files,
    incoming: Files,
    head_sha: str | None,
    resolutions: dict[str, str] | None = None,
    adapted_from: str | None = None,
) -> Plan:
    """How a repository's files meet the factory's working files. With no known base,
    an empty factory takes the repository as it is; otherwise files both sides have and
    that differ are conflicts."""
    base = base if base is not None else {}
    files, merged, conflicts, applied = three_way(
        base,
        working,
        incoming,
        resolutions=resolutions,
        ours_label="factory",
        theirs_label="repo",
    )
    changes = diff(working, files)
    kept = sorted(
        p for p in working if working.get(p) != base.get(p) and files.get(p) == working[p]
    )
    return Plan(
        files=files,
        base_release=base_release,
        head_sha=head_sha,
        kept=kept,
        added=sorted(p for p in changes if p not in working),
        changed=sorted(p for p in changes if p in working and files.get(p) is not None),
        removed=sorted(p for p in changes if files.get(p) is None),
        merged=merged,
        conflicts=conflicts,
        resolved=applied,
        migrations=sorted(p for p in changes if p not in working and MIGRATION.search(p)),
        adapted_from=adapted_from,
    )
