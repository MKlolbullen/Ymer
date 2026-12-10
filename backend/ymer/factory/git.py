"""Pushing a release to a git repository.

The Ymer server does the push, after an editor asks for it; the build agent never sees
a repository or a token. Rules:

- Only ``https://`` remotes on an allowed host (``YMER_FACTORY_GIT_HOSTS``), with no
  user name or password in the URL. ``file://`` only when ``YMER_FACTORY_GIT_ALLOW_LOCAL``
  is on (tests).
- The token comes with the request, goes to git through ``GIT_ASKPASS`` (never on a
  command line or in a URL), and is not stored. Any output shown is scrubbed of it.
- The push adds one commit on top of the branch as it is (or starts the branch), and is
  never forced: if someone pushed in between, the push fails and can be tried again.
- What the commit contains is planned against the branch as fetched, so changes people
  made in the repository are kept (``ymer.factory.upgrade``).

Reading a repository (``fetch_tree``, for an import) follows the same rules, and reads
text files only: binary files, links and very large files are listed as skipped.
"""

import os
import re
import subprocess
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from ymer.factory.sandbox.docker import write_tree

BRANCH = re.compile(r"^(?!-)(?!.*\.\.)(?!.*//)(?!.*@\{)[A-Za-z0-9._/-]{1,100}(?<![./])$")


class GitError(Exception):
    """The push failed; the message is safe to show (no token)."""


@dataclass
class PushResult:
    commit_sha: str
    changed: bool
    head_sha: str | None = None  # the branch before the push (None: a new branch)


def check_remote(remote: str, hosts: list[str], allow_local: bool) -> str:
    remote = remote.strip()
    parts = urlsplit(remote)
    if parts.scheme == "file" and allow_local:
        return remote
    if parts.scheme != "https":
        raise ValueError("Use an https:// repository URL.")
    if parts.username or parts.password:
        raise ValueError("Leave the user name and token out of the URL; give the token separately.")
    host = (parts.hostname or "").lower()
    if host not in {h.strip().lower() for h in hosts if h.strip()}:
        raise ValueError(f"Pushing to {host or 'that host'} is not allowed on this server.")
    if not parts.path.strip("/"):
        raise ValueError(
            "The URL needs the repository's path, like https://github.com/team/app.git"
        )
    return remote


def check_branch(branch: str) -> str:
    branch = branch.strip()
    if not BRANCH.match(branch) or branch.endswith(".lock"):
        raise ValueError("That is not a valid branch name.")
    return branch


ASKPASS = """#!/bin/sh
case "$1" in
  Username*) echo "x-access-token" ;;
  *) echo "$YMER_GIT_TOKEN" ;;
esac
"""


@dataclass
class Tree:
    """A commit's files as text, read for an import or an upgrade plan."""

    sha: str
    files: dict[str, str]
    skipped: list[str]  # binary, too large, links: not readable as text


# What Ymer reads from a repository: enough for any app it builds, small enough to hold.
MAX_FILES = 5000
MAX_FILE_BYTES = 1_000_000
MAX_TREE_BYTES = 30_000_000
MAX_PATH = 300
SHA = re.compile(r"^[0-9a-f]{40}$")


def check_ref(ref: str) -> str:
    """A branch name or a full 40-character commit sha."""
    ref = ref.strip()
    if SHA.match(ref):
        return ref
    return check_branch(ref)


class _Checkout:
    """A scratch repository with ``remote`` as origin, talking to it with the token."""

    def __init__(self, tmp: str, remote: str, token: str, author, timeout, git_bin, ca_bundle):
        home = Path(tmp) / "home"
        self.work = Path(tmp) / "repo"
        home.mkdir()
        self.work.mkdir()
        askpass = home / "askpass.sh"
        askpass.write_text(ASKPASS)
        askpass.chmod(0o700)
        self.token, self.timeout, self.git_bin = token, timeout, git_bin
        self.env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": str(home),
            "GIT_ASKPASS": str(askpass),
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "YMER_GIT_TOKEN": token,
            "GIT_AUTHOR_NAME": author[0],
            "GIT_AUTHOR_EMAIL": author[1],
            "GIT_COMMITTER_NAME": author[0],
            "GIT_COMMITTER_EMAIL": author[1],
        }
        # An outbound proxy, if the server needs one to reach the Git host.
        for name in ("HTTPS_PROXY", "https_proxy", "NO_PROXY", "no_proxy"):
            if name in os.environ:
                self.env[name] = os.environ[name]
        if ca_bundle:  # a self-hosted Git server with a private certificate authority
            self.env["GIT_SSL_CAINFO"] = ca_bundle
        self.git("init", "-q")
        self.git("remote", "add", "origin", remote)

    def scrub(self, text: str) -> str:
        text = (text or "").strip()
        return text.replace(self.token, "***") if self.token else text

    def git(self, *args: str, check: bool = True) -> subprocess.CompletedProcess:
        try:
            done = subprocess.run(
                [
                    self.git_bin,
                    "-c",
                    "credential.helper=",
                    "-c",
                    "core.hooksPath=/dev/null",
                    "-c",
                    "core.symlinks=false",
                    *args,
                ],
                cwd=self.work,
                env=self.env,
                capture_output=True,
                text=True,
                timeout=self.timeout,
            )
        except subprocess.TimeoutExpired as exc:
            raise GitError(f"git {args[0]} took longer than {self.timeout} seconds.") from exc
        except OSError as exc:
            raise GitError(f"Could not run git: {exc}") from exc
        if check and done.returncode != 0:
            output = self.scrub(done.stderr or done.stdout or "")
            raise GitError(f"git {args[0]} failed: {output[-1500:]}")
        return done

    def fetch(self, ref: str) -> str | None:
        """Fetch a branch (or a commit by sha); its sha, or None when the branch does not
        exist (a new branch, or an empty repository)."""
        spec = ref if SHA.match(ref) else f"refs/heads/{ref}"
        fetched = self.git("fetch", "-q", "--depth", "1", "origin", spec, check=False)
        if fetched.returncode == 0:
            return self.git("rev-parse", "FETCH_HEAD").stdout.strip()
        err = (fetched.stderr or "").lower()
        if "couldn't find remote ref" in err and not SHA.match(ref):
            return None
        if SHA.match(ref) and (
            "not our ref" in err or "unadvertised" in err or "remote ref" in err
        ):
            raise GitError("That commit is not in the repository (or the host does not serve it).")
        raise GitError(f"Could not reach the repository: {self.scrub(fetched.stderr)[-1500:]}")

    def read_tree(self, sha: str) -> Tree:
        listing = self.git("ls-tree", "-r", "-z", "--long", sha).stdout
        files: dict[str, str] = {}
        skipped: list[str] = []
        total = 0
        entries = [e for e in listing.split("\0") if e]
        if len(entries) > MAX_FILES:
            raise GitError(
                f"The repository has more than {MAX_FILES} files; Ymer reads at most that many."
            )
        for entry in entries:
            meta, path = entry.split("\t", 1)
            mode, kind, obj, size = meta.split()
            if kind != "blob" or mode == "120000" or len(path) > MAX_PATH:
                skipped.append(path)
                continue
            if size != "-" and int(size) > MAX_FILE_BYTES:
                skipped.append(path)
                continue
            raw = subprocess.run(
                [self.git_bin, "cat-file", "blob", obj],
                cwd=self.work,
                env=self.env,
                capture_output=True,
                timeout=self.timeout,
                check=False,
            ).stdout
            try:
                text = raw.decode("utf-8")
            except UnicodeDecodeError:
                skipped.append(path)
                continue
            if "\0" in text:
                skipped.append(path)
                continue
            total += len(raw)
            if total > MAX_TREE_BYTES:
                raise GitError("The repository's text files are larger than Ymer reads (30 MB).")
            files[path] = text
        return Tree(sha=sha, files=files, skipped=sorted(skipped))


def fetch_tree(
    *,
    remote: str,
    ref: str,
    token: str,
    timeout: int,
    git_bin: str = "git",
    ca_bundle: str | None = None,
) -> Tree:
    """The files of a branch or a pinned commit, read without keeping a copy."""
    with tempfile.TemporaryDirectory(prefix="ymer-git-") as tmp:
        repo = _Checkout(
            tmp, remote, token, ("Ymer", "factory@ymer.invalid"), timeout, git_bin, ca_bundle
        )
        sha = repo.fetch(ref)
        if sha is None:
            raise GitError(f"The repository has no branch named {ref}.")
        return repo.read_tree(sha)


def push_files(
    files: dict[str, str] | Callable[[Tree | None], dict[str, str]],
    *,
    remote: str,
    branch: str,
    token: str,
    message: str,
    author: tuple[str, str],
    timeout: int,
    git_bin: str = "git",
    ca_bundle: str | None = None,
) -> PushResult:
    """Push one commit with ``files`` as the whole tree. ``files`` may instead be a
    function of the branch as fetched (None for a new branch) that returns the tree, so
    a push can be planned against exactly what it lands on (``ymer.factory.upgrade``);
    it may raise to stop the push."""
    with tempfile.TemporaryDirectory(prefix="ymer-git-") as tmp:
        repo = _Checkout(tmp, remote, token, author, timeout, git_bin, ca_bundle)
        head = repo.fetch(branch)
        tree = None
        if callable(files):
            tree = repo.read_tree(head) if head else None
            files = files(tree)
        if head:
            repo.git("checkout", "-q", "-B", branch, "FETCH_HEAD")
            if tree is None:
                repo.git("rm", "-r", "-q", "--ignore-unmatch", ".")
            else:
                # Only text files Ymer read and planned for go; files it could not read
                # (images, binaries) stay as the branch has them.
                gone = sorted(p for p in tree.files if p not in files)
                for start in range(0, len(gone), 200):
                    repo.git("rm", "-q", "--ignore-unmatch", "--", *gone[start : start + 200])
        else:
            repo.git("checkout", "-q", "--orphan", branch)
        write_tree(repo.work, files)
        repo.git("add", "-A")
        if head and repo.git("diff", "--cached", "--quiet", check=False).returncode == 0:
            return PushResult(head, changed=False, head_sha=head)
        repo.git("commit", "-q", "--no-verify", "-m", message)
        repo.git("push", "-q", "origin", f"HEAD:refs/heads/{branch}")
        return PushResult(repo.git("rev-parse", "HEAD").stdout.strip(), changed=True, head_sha=head)
