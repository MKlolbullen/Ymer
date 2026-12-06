"""CI workflow files delivered with an app: GitHub Actions and GitLab CI.

They run the same ``.ymer-ci/`` scripts Ymer runs in its sandbox (lint, build, tests,
smoke run), on the same pinned tool versions, so the team's CI keeps checking the app
after it leaves Ymer. Each stack pack ships its own workflows (``deliver.ci`` in its
manifest), so a stack can also build what the offline sandbox cannot: the Flask + React
front end, or a mobile or desktop app's installers.

Which files are added depends on where a release goes: a push to GitHub gets the
GitHub workflow, a push to GitLab the GitLab file, and a download or any other host gets
both. Like the other packaging files, they are written from fixed templates and are not
added when the build already wrote a file at that path.
"""

from urllib.parse import urlparse

from ymer.factory.packs import Pack, get_pack

GITHUB_PATH = ".github/workflows/ymer-checks.yml"
GITLAB_PATH = ".gitlab-ci.yml"
PROVIDERS = ("github", "gitlab")


def providers_for(remote: str | None) -> tuple[str, ...]:
    """The CI files to deliver for a push to ``remote`` (None: a download, so both)."""
    host = (urlparse(remote).hostname or "").lower() if remote else ""
    if host == "github.com" or host.endswith(".github.com"):
        return ("github",)
    if "gitlab" in host:
        return ("gitlab",)
    return PROVIDERS


def github_workflow(stack: str | Pack) -> str:
    return get_pack(stack).ci_workflow("github") or ""


def gitlab_ci(stack: str | Pack) -> str:
    return get_pack(stack).ci_workflow("gitlab") or ""


def workflow_files(stack: str | Pack, providers: tuple[str, ...] = PROVIDERS) -> dict[str, str]:
    pack = get_pack(stack)
    out = {}
    if "github" in providers and pack.ci_workflow("github"):
        out[GITHUB_PATH] = pack.ci_workflow("github")
    if "gitlab" in providers and pack.ci_workflow("gitlab"):
        out[GITLAB_PATH] = pack.ci_workflow("gitlab")
    return out
