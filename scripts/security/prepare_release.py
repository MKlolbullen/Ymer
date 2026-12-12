#!/usr/bin/env python3
"""Prepare an exact release tag without moving or replacing existing tags."""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from urllib.parse import quote

if __package__:
    from .release_evidence import SHA, github_release_request, guard_release, require
else:
    from release_evidence import SHA, github_release_request, guard_release, require

# Keep the project's X.Y.Z[-(alpha|beta|rc).N] shape, with ASCII SemVer numbers.
NUMBER = r"(?:0|[1-9][0-9]*)"
SEMVER = re.compile(rf"{NUMBER}\.{NUMBER}\.{NUMBER}(?:-(?:alpha|beta|rc)\.{NUMBER})?")
REPOSITORY = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9][A-Za-z0-9_.-]*")
MAX_TAG_HOPS = 8


def valid_branch(branch):
    """Validate a branch name without invoking git or accepting ref syntax."""
    return (isinstance(branch, str) and bool(branch) and branch != "@"
            and not branch.startswith(("/", "-")) and not branch.endswith(("/", "."))
            and not any(part in branch for part in ("..", "@{", "//"))
            and not re.search(r"[\x00-\x20\x7f~^:?*\[\\]", branch)
            and all(not part.startswith(".") and not part.endswith(".lock")
                    for part in branch.split("/")))


def validate_inputs(repository, version, tag, source_sha, ref, default_branch):
    require(isinstance(repository, str) and REPOSITORY.fullmatch(repository),
            "invalid GitHub repository")
    require(isinstance(version, str) and SEMVER.fullmatch(version),
            "version must be X.Y.Z or X.Y.Z-(alpha|beta|rc).N with strict SemVer numbers")
    require(isinstance(tag, str), "invalid release tag")
    expected_tag = f"v{version}"
    require(not tag or tag == expected_tag,
            f"release tag {tag!r} does not match version: use {expected_tag!r} "
            "or leave the tag blank")
    require(isinstance(source_sha, str) and SHA.fullmatch(source_sha), "invalid source SHA")
    require(source_sha == os.environ.get("GITHUB_SHA"), "source differs from workflow commit")
    require(valid_branch(default_branch), "invalid default branch")
    require(ref in (f"refs/heads/{default_branch}", f"refs/tags/{expected_tag}"),
            "selected ref must be the default branch or the exact release tag")
    require(os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN"),
            "release preparation requires GH_TOKEN or GITHUB_TOKEN")
    return expected_tag


def tag_object(record):
    require(isinstance(record, dict) and isinstance(record.get("object"), dict),
            "invalid GitHub tag object")
    obj = record["object"]
    require(obj.get("type") in ("commit", "tag") and isinstance(obj.get("sha"), str)
            and SHA.fullmatch(obj["sha"]), "invalid GitHub tag target")
    return obj


def matching_tag(repository, tag, source_sha):
    """Return false only for a validated 404; an existing tag must match exactly."""
    code, record = github_release_request(
        f"repos/{repository}/git/ref/tags/{quote(tag, safe='')}")
    if code == 404:
        require(isinstance(record, dict) and record.get("message") == "Not Found"
                and record.get("status", "404") == "404", "invalid tag-not-found response")
        return False
    require(code == 200 and isinstance(record, dict) and record.get("ref") == f"refs/tags/{tag}",
            "invalid GitHub tag reference")
    obj = tag_object(record)
    seen = set()
    while obj["type"] == "tag":
        sha = obj["sha"]
        require(sha not in seen and len(seen) < MAX_TAG_HOPS,
                "annotated tag cycle or peel limit exceeded")
        seen.add(sha)
        code, annotated = github_release_request(f"repos/{repository}/git/tags/{sha}")
        require(code == 200 and isinstance(annotated, dict) and annotated.get("sha") == sha,
                "invalid GitHub annotated tag response")
        obj = tag_object(annotated)
    require(obj["sha"] == source_sha,
            f"release tag points to a different source SHA: {tag} is already on "
            f"{obj['sha'][:12]}, not on {source_sha[:12]}. Version tags never move. To release "
            "this commit, bump the version (python scripts/version.py set <next>), add a "
            "'## [<next>]' section to CHANGELOG.md, merge, and run mode=draft again")
    return True


def changelog_has_notes(text, version):
    """True when CHANGELOG text has a '## [version]' section with something in it."""
    inside = False
    for line in text.splitlines():
        if line.startswith("## ["):
            if inside:
                return False
            inside = f"[{version}]" in line
        elif inside and line.strip():
            return True
    return False


def prepare_release(repository, version, tag, source_sha, ref, default_branch, changelog=None):
    tag = validate_inputs(repository, version, tag, source_sha, ref, default_branch)
    # Published releases are immutable, even if their tag already matches.
    guard_release(repository, tag)
    if matching_tag(repository, tag, source_sha):
        return tag
    # Checked before the tag exists, while adding the section is still a normal pull
    # request. Pre-releases may go out with the notes GitHub generates.
    require(changelog is None or "-" in version or changelog_has_notes(changelog, version),
            f"CHANGELOG.md has no '## [{version}]' section with notes. Add one, merge, and "
            "run mode=draft again; the tag has not been created")
    try:
        # Raw fields preserve all-numeric SHAs as strings. Tokens stay in the environment.
        subprocess.run(
            ["gh", "api", "--hostname", "github.com", "--method", "POST",
             "--header", "Accept: application/vnd.github+json",
             "--header", "X-GitHub-Api-Version: 2022-11-28",
             f"repos/{repository}/git/refs", "--raw-field", f"ref=refs/tags/{tag}",
             "--raw-field", f"sha={source_sha}"],
            check=False, capture_output=True, text=True, timeout=60, shell=False,
        )
    except (OSError, subprocess.TimeoutExpired, UnicodeError):
        # Creation may have succeeded before a transport failure. Never force-update;
        # only a normal authenticated re-read can establish success after any result.
        pass
    require(matching_tag(repository, tag, source_sha), "could not create a matching release tag")
    return tag


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--tag", default="", help="must equal vVERSION; blank derives it")
    parser.add_argument("--source-sha", required=True)
    parser.add_argument("--ref", required=True)
    parser.add_argument("--default-branch", required=True)
    parser.add_argument("--changelog", help="CHANGELOG.md; a new final release tag needs "
                        "a section for its version there")
    args = parser.parse_args(argv)
    try:
        changelog = None
        if args.changelog:
            try:
                with open(args.changelog, encoding="utf-8") as handle:
                    changelog = handle.read()
            except (OSError, UnicodeError) as error:
                raise ValueError(f"cannot read {args.changelog}") from error
        tag = prepare_release(args.repo, args.version, args.tag, args.source_sha,
                              args.ref, args.default_branch, changelog)
    except ValueError as error:
        print(f"prepare-release: {error}", file=sys.stderr)
        return 1
    print(tag)
    return 0


if __name__ == "__main__":
    sys.exit(main())
