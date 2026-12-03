# YM-01-04B — Reproducible dependency resolution

Status: draft candidate generation, not a finished locking migration. Do not merge this PR with the temporary candidate workflow still present.

The local assistant runtime cannot reach GitHub or PyPI (DNS/network restrictions), so a genuine lock must be resolved on a network-enabled runner or maintainer workstation. The temporary, read-only dependency-candidates workflow produces a real universal uv.lock from backend/pyproject.toml, pins uv to 0.13.12 (the version observed in the successful Python audit), verifies the lock and both development and deployment profiles, and tests non-database backend code. The authoritative Python audit in PR #41 is a fresh Python 3.12 resolution, not evidence about the eventual lock. The candidate must be reviewed and committed, then fully tested against PostgreSQL.

The separate frontend candidate job addresses #41's 17 affected npm package entries by trying compatible npm audit fix --package-lock-only --ignore-scripts without --force. It verifies package.json remains unchanged, reports residual counts, and runs existing frontend checks. The candidate is not committed automatically; even a green build does not imply the remaining security findings are zero. Review drawing, Mermaid, offline and service-worker behavior, and handle unresolved transitive constraints in a dedicated frontend PR. Do not merge that lock into the Python locking PR unless independently reviewed.

## Python migration checklist

1. Download the python-uv-lock-candidate artifact from this PR's run; verify the SHA-256 printed by its job and review sources, versions, markers and hashes. Commit backend/uv.lock as generated, not a hand-edited substitute.
2. Pin the uv executable version in CI and document it for local development. Switch Makefile/setup and documented backend setup to uv sync --locked --extra dev; replace npm install with npm ci only where appropriate. Preserve local environment files.
3. Switch CI backend and release test jobs to uv sync --locked --python 3.12 --extra dev. Use uv lock --check as a fail-closed consistency check. Preserve all existing test and job names. Do not weaken strict DB testing.
4. Production Docker builds must install the same locked server and modal graph (uv export --locked --no-dev --extra server --extra modal --no-emit-project with hashes, then hash-checked installation and a separately controlled project build). Do not use an unconstrained editable install. Build both architectures and run existing packaging smoke tests.
5. Update scripts/version.py so version bumps update the local project version in the lock via uv and verify consistency. Avoid re-resolving unrelated dependencies during releases; verify the lock diff.
6. Replace fresh Python security resolution in #41 with uv export --locked --all-extras --no-hashes --no-emit-project for the audited platform. Update Dependabot to supported uv ecosystem after confirming current support.
7. Run full CI, release packaging tests and dependency audits. Verify a deliberate manifest/lock mismatch fails without modifying uv.lock. Record dependency count, test counts and known residual risks.
8. Remove the temporary candidate workflow before marking this PR ready for review.

No production install path, existing security workflow, repository rules or dependency versions are changed by the preparation commit.
