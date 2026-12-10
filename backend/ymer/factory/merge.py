"""Merging one task's changes into the build's files (a three-way merge per file).

A task attempt starts from a copy of the build's files (its *base*) and changes some of
them. Meanwhile other tasks may have been merged, so the build's files (*ours*) may have
moved on. For every path the attempt changed (*theirs*):

- if the build's file is still as the attempt found it, the attempt's version is taken;
- if both ended up the same, nothing more is needed;
- if both changed a text file, ``git merge-file`` merges the two sets of edits line by
  line, as ``git merge`` would; edits that overlap are a conflict;
- a file one side deleted and the other changed is a conflict.

Nothing here touches the database or the sandbox: the scheduler decides what to do with
a clean merge (test it, then save it) or a conflict (start the task again on the newer
files, or stop for a person).
"""

import hashlib
import json
import logging
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

log = logging.getLogger(__name__)

Files = dict[str, str]
Patch = dict[str, str | None]  # path -> new content, or None for a deleted file

MERGE_TIMEOUT = 30


def tree_digest(files: Files) -> str:
    """A stable sha256 of a whole file tree."""
    return hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()


def diff(base: Files, after: Files) -> Patch:
    """What changed from ``base`` to ``after``, in path order."""
    patch: Patch = {}
    for path in sorted(set(base) | set(after)):
        if base.get(path) != after.get(path):
            patch[path] = after.get(path)
    return patch


@dataclass
class MergeResult:
    files: Files  # the build's files with the attempt's changes merged in
    changed: Patch = field(default_factory=dict)  # what the merge changes in ``ours``
    conflicts: list[str] = field(default_factory=list)
    # Whether the build's files had moved on under any path the attempt changed: the
    # merged result was never seen whole by the attempt, so it must be tested again.
    combined: bool = False

    @property
    def clean(self) -> bool:
        return not self.conflicts


def merge(base: Files, ours: Files, patch: Patch) -> MergeResult:
    out = dict(ours)
    result = MergeResult(files=out)
    moved_on = base != ours
    for path in sorted(patch):
        b, o, t = base.get(path), ours.get(path), patch[path]
        if t == b:
            continue  # not really changed by the attempt
        if o in (b, t):
            merged = t
        elif o is None or t is None:
            result.conflicts.append(path)  # deleted on one side, changed on the other
            continue
        else:
            merged = merge_text(b or "", o, t)
            if merged is None:
                result.conflicts.append(path)
                continue
            result.combined = True
        if merged is None:
            out.pop(path, None)
        else:
            out[path] = merged
        if o != merged:
            result.changed[path] = merged
    # Files the attempt never touched may have changed under it too (another task's
    # merge); its tests ran without them, so the whole result needs testing again.
    result.combined = result.combined or (moved_on and bool(result.changed))
    return result


def merge_text(base: str, ours: str, theirs: str) -> str | None:
    """Merge two edits of one text, line by line; None when they overlap (or when git is
    not installed, which counts as a conflict a person resolves)."""
    git = shutil.which("git")
    if git is None:
        log.warning("git is not installed, so changed files cannot be merged")
        return None
    with tempfile.TemporaryDirectory(prefix="ymer-merge-") as tmp:
        names = []
        for name, text in (("ours", ours), ("base", base), ("theirs", theirs)):
            p = Path(tmp) / name
            p.write_text(text, encoding="utf-8")
            names.append(str(p))
        try:
            done = subprocess.run(  # noqa: S603 - fixed arguments, files we wrote
                [git, "merge-file", "-p", "--quiet", *names],
                capture_output=True,
                timeout=MERGE_TIMEOUT,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            log.warning("git merge-file failed to run", exc_info=True)
            return None
    # Exit code: the number of conflicts (0 = clean); negative on an error.
    if done.returncode != 0:
        return None
    return done.stdout.decode("utf-8")
