# YM-01-04B — Reproducible dependency resolution

Status: the verified resolver-generated lockfile is committed; Makefile and backend CI use locked installation. Draft pending full validation and release/production migration. Temporary candidate workflow removed.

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

## Committed lock evidence

The actual uv.lock artifact from run 47076197521 was downloaded and independently verified: 83 package entries, public PyPI registry sources and package file URLs only, SHA-256 bc48dfb7f0ab77254cbdf94393722d10598fc1d878b6dce34b9c2e0709527ca9, Git blob 533be5987e3ac7ad846a4e2158620ef745db5d32. A read-only recovery job (47077898702) transferred only that checksum-verified public metadata; the resulting repository blob matches the artifact. The resolver is uv 0.13.12. Makefile and CI now use uv sync --locked with Python 3.12; CI also runs uv lock --check. Required job names and strict DB testing remain intact. The temporary generator has been removed. Release test and production Docker installation, version bump integration, locked Python auditing (after #41), and packaging verification remain to be implemented before merge. Do not treat this draft as complete or merge prematurely.
