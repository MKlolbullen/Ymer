"""The check scripts: what "lint", "build", "test" and "smoke" mean for each stack.

They are plain ``sh`` scripts (plus a few small helpers) written into a ``.ymer-ci/``
folder next to the app's files, from the stack pack's ``checks`` folder and never by the
model. Ymer runs them in the build sandbox, and the CI workflow it delivers with the app
(``ymer.factory.workflows``) runs the very same files, so a check that passes in Ymer
passes in the team's own CI and the other way round.

The sandbox has no network, so every tool a script needs is in the stack's image
(``infra/factory/``).
"""

from ymer.factory.packs import CI_DIR, Pack, get_pack

# Pinned for the delivered workflows; the sandbox images pin the same versions.
RUFF = "ruff==0.8.4"

# (key, name) in the order they run.
STEPS: tuple[tuple[str, str], ...] = (
    ("lint", "Lint"),
    ("build", "Build"),
    ("test", "Tests"),
    ("smoke", "Smoke run"),
)
STEP_NAMES = dict(STEPS)

__all__ = ["CI_DIR", "RUFF", "STEPS", "STEP_NAMES", "ci_files", "step_command"]


def ci_files(stack: str | Pack) -> dict[str, str]:
    """The ``.ymer-ci/`` files for a stack: one script per step, plus their helpers."""
    return get_pack(stack).ci_files()


def step_command(key: str) -> str:
    return f"sh {CI_DIR}/{key}.sh"
