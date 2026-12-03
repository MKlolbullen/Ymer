# Continuous integration (YM-01-02)

CI runs on every pull request targeting main, every push to main, and manual dispatch. No path filters. The four stable job names are Backend, Frontend, Collab and Native relay. The release workflow is unchanged; native packaging and live service tests are not covered by this fast gate.

Backend uses a fresh pgvector PostgreSQL service, Redis and the existing init script. Both database URLs target the disposable ymer_test database. Never run these fixtures against production: they downgrade and rebuild the schema. Fake AI and sandbox providers are selected explicitly. YMER_REQUIRE_TEST_DB=1 turns missing database connectivity into a test failure, including when a test uses the migration fixture directly. Without this opt-in, local database-marked tests may skip as before. CI runs a negative control against a closed loopback port and expects a pytest failure before running the normal suite. Live tests are intentionally deselected with -m 'not live'; they belong in a separate integration tier. Backend JUnit results are retained seven days; other test counts and timing are in job logs. Review artifacts for sensitive data before extending retention.

Local reproduction after make setup and make infra-up:
```sh
make lint
(cd backend && YMER_REQUIRE_TEST_DB=1 .venv/bin/pytest -m 'not live')
(cd frontend && npm run build)
(cd collab && npm test)
(cd frontend && npm test)
(cd desktop/src-tauri && cargo test -p ymer-relay --locked)
```

## Environment hygiene

The tracked root .env was redundant: all 32 parsed assignments matched .env.example at the inspected base commit. No values are recorded here. This is not a historical secret scan or proof that deployed credentials are safe. The tracked file is removed; .gitignore already excludes it and make setup creates a local copy. Existing installations must back up their local configuration securely before pulling this change and restore it as an ignored file afterwards if necessary. Never commit production credentials. Review historical secrets and rotate any genuinely exposed or reused defaults separately.

## Review and acceptance

- Confirm this source-only PR triggers all four jobs and each completes successfully.
- Confirm the backend negative control rejects a missing DB and normal tests run against the disposable service.
- Confirm deliberately failing a test blocks its check in a temporary follow-up commit or test branch; revert it before merging.
- Review test counts, skips and timing. Investigate unexpected skips; live tests are explicitly outside this tier.
- Validate a clean checkout can create its own local .env with make setup.
- After stable successful checks, configure required checks in YM-01-03; do not enable rules prematurely.
- Immutable action/image pins and Python lock strategy remain YM-01-04. This PR reuses the repository's existing action versions.

No release job or repository rule is changed here.
