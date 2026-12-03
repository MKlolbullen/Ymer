# YM-01-01 — CI, testing and security baseline

Inspection: 2026-12-03. Reference: [11a1fdf](https://github.com/MKlolbullen/Ymer/commit/11a1fdf9965b125f990555b08974222a28d34a48). This is a static inventory, not a successful execution of the test suite or a security certification.

## Existing checks

| Component | Source | Command / evidence |
| --- | --- | --- |
| Backend | backend/pyproject.toml, backend/tests/conftest.py | Python 3.12+, install editable .[dev], ruff check ., ruff format --check ., pytest |
| Frontend | frontend/package.json | npm ci; npm run typecheck; npm test; npm run build |
| Collab | collab/package.json | Node >=22.18; npm ci; npm run typecheck; npm test |
| Native relay | desktop/src-tauri/Cargo.toml | cargo test -p ymer-relay --locked from desktop/src-tauri (Rust >=1.90) |
| DB | backend/tests/conftest.py, infra/postgres/init/01-init.sh | PostgreSQL 16/pgvector; dedicated disposable ymer_test database; fixtures downgrade to base and upgrade to head |
| Release | .github/workflows/release.yml | Existing test job runs make lint and make test with PostgreSQL and Redis; build, packaging, images, smoke, desktop, Android and optional iOS jobs |
| Live integration | backend/tests/test_live_services.py | pytest -m live; MinIO, Docker and HTTPS Git dependencies; unavailable services may cause skips |

Use existing Makefile targets rather than inventing duplicate commands. Never point migration fixtures at production or shared customer data. Fake AI and sandbox fixtures should not require real provider credentials.

## Findings and remediation sequence

| ID | Priority | Observed evidence | Next action |
| --- | --- | --- | --- |
| F01 | P0 | release.yml PR paths cover packaging, desktop, version files and workflow itself, not normal backend/frontend/collab edits | YM-01-02: add always-on PR CI with stable check names |
| F02 | P0 | conftest.py skips DB-marked tests when PostgreSQL is unreachable | YM-01-02: explicit CI-only DB preflight and fail on missing mandatory database tests; keep local skips |
| F03 | P0 | Legacy main protection disabled; active ruleset 28226075 contains deletion only, no required checks or review rule; returned ref include/exclude arrays empty | YM-01-03: verify effective scope, require successful CI and independent review, preserve maintainer access |
| F04 | P0 | Root .env tracked despite .gitignore | Privately inspect and classify; revoke/rotate real secrets if present; remove tracked file safely, review history; never copy values into PR/logs |
| F05 | P1 | Python dependency ranges, no Python lockfile observed; npm and Cargo locks present | YM-01-04: choose reproducible Python resolution; audit dependencies and pin actions to reviewed immutable SHAs |
| F06 | P1 | Release run 46154781143 failed; 46123222111 succeeded on same SHA | Investigate job-level cause; do not infer regression from conclusion alone |
| F07 | P1 | Live tests may skip without services | Add explicit integration tier with service readiness and recorded skip reasons |
| F08 | P1 | Coverage, vulnerability counts, test timings and current-HEAD check results not established | Record measured baseline from clean CI; do not invent pass counts |

## YM-01-02 implementation contract

1. Add .github/workflows/ci.yml triggered on pull_request to main and push to main, with no path filters for mandatory checks. Use read-only contents permissions, concurrency cancellation for superseded PR runs, bounded timeouts and no production credentials. Avoid pull_request_target for running PR code.
2. Reuse tested release setup (Python 3.12, compatible Node 22, PostgreSQL/pgvector and Redis). Ensure a dedicated test database, explicit readiness checks, and configuration sourced from sanitized test defaults. Do not copy real .env files into CI.
3. Separate stable backend, frontend and collab checks; add native relay verification where feasible; preserve existing release packaging workflow. Use npm ci and cargo --locked. Run backend lint/format and tests; frontend typecheck/test/build; collab typecheck/test.
4. Save sanitized test result summaries with pass/fail/skip counts and durations. Classify live-service skips separately. No secrets in artifacts.
5. Verify a normal source-only PR triggers the workflow, a deliberately failing test fails its check, and unavailable DB makes the required backend check fail. Run the clean positive case before enforcing rules.
6. Only then enable required check names in YM-01-03, test governance with both maintainers, and document emergency recovery without routine bypass.

## Remaining milestone order

- YM-01-03: merge governance after stable CI results.
- YM-01-04: dependency and secret scanning, lock strategy, least-privilege actions.
- YM-01-05: SBOM, artifact integrity and release provenance; preserve signing and packaging behavior.
- YM-01-06: reproducible evaluation corpus, measured success/cost/duration and baseline regressions.

Urgent environment-file triage can proceed independently of CI.

## Evidence and limits

- [Pinned source tree](https://github.com/MKlolbullen/Ymer/tree/11a1fdf9965b125f990555b08974222a28d34a48)
- [Release workflow](https://github.com/MKlolbullen/Ymer/blob/11a1fdf9965b125f990555b08974222a28d34a48/.github/workflows/release.yml)
- [Ruleset](https://github.com/MKlolbullen/Ymer/rules/28226075)
- [Failed release](https://github.com/MKlolbullen/Ymer/actions/runs/46154781143)
- [Successful release](https://github.com/MKlolbullen/Ymer/actions/runs/46123222111)

GitHub returned 63 workflow-run records at inspection; the combined commit-status endpoint returned no legacy statuses for HEAD, which is not evidence that no Checks API results exist. Tests, scanners, release logs, effective ruleset coverage and secret contents have not been independently verified. Existing PR #3 is unrelated to this documentation change. No runtime, workflow, ruleset or credential changes are made by this PR.

## Review gate

- [ ] Maintainer confirms inventory and command selection.
- [ ] Environment-file risk privately triaged.
- [ ] Unknown runtime metrics explicitly retained as pending until execution.
- [ ] Follow-up CI implementation scoped to YM-01-02.
