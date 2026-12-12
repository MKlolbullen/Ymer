# Supply-chain security — YM-01-04A

## Scope and baseline

Base commit: 1c00749f970e4f0d7befae532821e5c3bb71bad3. PRs #39 and #40 are merged. CI is green; governance configuration exists but enforcement is not confirmed. This PR adds an independent security workflow, not required checks or repository settings.

The new workflow runs on PRs to main, pushes to main, weekly, and manual dispatch. Jobs fail on detected vulnerabilities, potential secrets or scanner/report failure. They are intentionally not made required branch checks while the initial baseline is being triaged.

| Job | Input | Tool |
|---|---|---|
| Python | Fresh resolution of all backend extras on Python 3.12/Linux | uv + pip-audit 2.10.1 |
| npm (3 jobs) | frontend, collab, desktop lockfiles | npm audit, no lifecycle scripts |
| Rust | desktop/src-tauri/Cargo.lock | cargo-audit 0.23.0 / RustSec |
| Secrets | PR-introduced commits and reachable Git history | Gitleaks 8.30.1 |
| Workflow syntax | Existing and new workflow files | actionlint 1.7.12 |

Python resolution is not an authoritative build lock and may differ from actual installed or historical environments. YM-01-04B will generate and enforce a reviewed lock. Scanner advisory databases are deliberately current rather than frozen. Container images, OS packages, Gradle and generated Factory customer projects are out of scope for this first PR.

## Confidentiality and evidence

Secret reports and raw dependency scanner output are confined to temporary runner files and deleted; no report artifact is published. Only aggregate secret counts and sanitized package/advisory metadata are logged. Gitleaks uses full redaction and an isolated synthetic negative control. A positive history finding does not prove a credential is active. History scanning covers fetched reachable refs, not every deleted ref or external copy. Binary archives and arbitrary encodings may require a separate private scan.

Dependency findings must be triaged by advisory, affected version, runtime reachability and availability of a fix. RustSec informational warnings are reported separately, not automatically treated as exploitable vulnerabilities. Never post raw secret matches to PRs, public issues or chat. If a credible secret is found, privately inspect locally, revoke/rotate it first, investigate use and coordinate any history rewrite. Do not blanket-allowlist historical findings.

For private local triage, run the matching scanner in a controlled environment and keep reports outside the repository. Do not paste credentials into commands or CI variables. If an intentional synthetic fixture produces a finding, document a narrowly scoped exception separately, with owner and review date.

## Tool integrity

New action references use upstream commit SHAs verified against their published refs; comments retain the source version. Downloaded release binaries are checked against SHA-256 digests recorded in the upstream release API. A mismatch fails before execution. pip-audit and its transitive tool dependencies are hash-locked for Python 3.12/Linux x64. Dependabot is configured for weekly dependency updates; no automerge is enabled here.

## Acceptance

- PR triggers all security jobs; existing CI remains unchanged.
- Verify parser tests and synthetic secret negative control pass.
- Record actual counts and advisory IDs from completed jobs, separating scanner infrastructure failures from findings.
- Remediate or document reviewed, expiring exceptions before requiring security checks.
- YM-01-04B: lock Python resolution and use it in CI/development/production.
- YM-01-04C: pin pre-existing CI/release action refs, with separate release verification.
- Reconcile Dependabot Python ecosystem with chosen lockfile format in B.

No baseline vulnerability counts have been measured at preparation time.

## Initial execution — run 47074911282

Python resolved graph, collaboration and desktop npm lockfiles: zero vulnerability findings. Rust: zero vulnerability findings; two unmaintained, one unsound and two yanked warnings need package-level triage. Frontend: 17 affected package entries (including propagated advisories); do not equate this with 17 distinct CVEs. Secret scanner synthetic control passed, PR range zero findings, reachable history two potential findings. Historical values remain undisclosed; privately validate and rotate genuine secrets before any history rewrite. Workflow lint failed with raw diagnostics suppressed; follow-up exposes only file, line, column and rule kind, never snippets or messages. No blanket ignores or threshold changes.

Frontend remediation requires a registry-resolved candidate lockfile, fresh audit, typecheck, unit tests and production build. Do not use npm audit fix --force or silently weaken the audit level. Review drawing, Mermaid and offline behavior separately before merge.

Second execution (47075671980) localized the workflow-lint failure to three existing release shell blocks. The follow-up separates version command substitutions from output writes, avoids parsing ls and early pipe termination during Android collection, and writes checksums through a temporary file. No signing credentials, release triggers, package destinations or publishing permissions are changed. Re-run the release PR builds before merging.

RustSec warnings: chrono 0.4.45 (RUSTSEC-2026-0543, unmaintained), proc-macro-error 1.0.4 (RUSTSEC-2024-0370, unmaintained), glib 0.18.5 (RUSTSEC-2024-0429, unsound), pin-project-lite 0.2.18 and sha2 0.11.2 (yanked). These are not zero-risk merely because the vulnerability count is zero. Trace reverse dependencies, check platform scope and resolve via a separate compatible Cargo.lock update, particularly the unsound and yanked packages.

## Review hardening

Python PEP 517 declared build-system dependencies are now resolved and audited separately. uv is pinned to 0.13.12. The audit tool environment now uses a resolver-generated, hash-checked wheel lock; this covers Python 3.12/Linux x64, not other platforms.

Gitleaks receives a runner-created config extending the pinned binary defaults, an empty runner-owned ignore file and --ignore-gitleaks-allow. (Since 2026-12-08 the history scans use the reviewed list instead of the empty file; the pull-request scan still uses the empty one. See "Reviewed historical findings".) The isolated control contains an attempted suppression and must still fail with the finding exit code. This prevents repository configuration from silently suppressing matches; workflow and script changes still require trusted human review (PR jobs themselves are not a security sandbox).

Rust warnings support both list and count/list report formats, rejecting mismatches. Secret redaction regression tests capture stderr as well as stdout. The frontend cross-spawn candidate is separated into PR #43.

Audit-tool lock: scripts/security/audit-tools.txt was generated and installed successfully in job 144153846071 using uv 0.13.12 and pip-audit 2.10.1, with --require-hashes and wheel-only installation. SHA-256: 5711da19f4acca036d71ef8dd1fdda36348a0256220155acddd11d328bcf3a43. Renew this lock through a reviewed resolver run when the tool is upgraded. The audited dependency graphs and live advisory databases remain independent of the scanner lock.

## YM-01-04B locked application audit

The follow-up to merged PR #42 replaces fresh Python resolution with uv lock --check and uv export --locked --all-extras --no-hashes --no-emit-project. The separate build audit uses the exact pinned build requirement. Results cover the Python 3.12/Linux marker selection; no claim of all-platform vulnerability coverage. Dependabot uses uv for the backend. No frontend or history findings are suppressed.


## Reviewed historical findings

The secret scan reads the whole Git history, and history cannot be changed without
rewriting every commit after it. Three old findings were inspected and are not
credentials: a test-only secret key literal, a tuple of one-letter field names, and a
file checksum in a test fixture. Since tagged releases must pass this scan, these
three are listed in `scripts/security/secret-baseline.txt`.

- Each entry is one exact Gitleaks fingerprint, `<commit>:<file>:<rule>:<line>`. It
  names a single finding in a single commit and cannot match anything in a later
  commit. `scripts/security_audit_summary.py baseline` rejects patterns, entries
  without a full commit, duplicates and long lists.
- The list applies to the history scans only. The scan of a pull request's own commits
  uses an empty list, so a pull request cannot excuse what it adds.
- Repository-provided Gitleaks configuration, `.gitleaksignore` files and inline
  `gitleaks:allow` comments are still ignored, and the synthetic control must still be
  detected under both lists.
- Add an entry only after inspecting the value privately (next section) and finding it
  is not a credential. Say what it is in a comment above the line. A real secret is
  revoked and rotated, never listed.

## Private historical-finding triage

The public CI policy remains unchanged. On a trusted Linux x86_64 machine, from a
full clone, fetch the refs you are authorized to inspect and run:

```bash
git fetch --all --tags
umask 077
mkdir -p "$HOME/.local/state/ymer"
python3 scripts/security/triage_secrets.py --repo . \
  --output "$HOME/.local/state/ymer/history-triage.json"
```

Exit 0 = clean, 1 = findings, 2 = tool/report failure. The helper verifies the same
pinned Gitleaks archive as CI, uses default rules and an empty ignore list, ignores
inline suppressions, fully redacts the temporary report and writes only rule,
commit, path and line range to a new 0600 file outside the clone. An optional
`--archive` accepts the identical checksum-verified archive for offline use.
The resulting file is private; never commit or upload it. An existing output
file is not overwritten. Local refs may differ from CI, so compare counts and
record the inspected HEAD and fetch scope privately.

For each finding, investigate the original context locally without copying the
value to chat or CI. If genuine, revoke/rotate the credential, review access logs,
and coordinate removal from reachable history, including affected branches/tags
and other clones. If a synthetic fixture, document its provenance and propose
a separately reviewed narrow exception if appropriate. No automatic exception,
history rewrite or credential rotation is performed by this helper.


## 2026-12-07 release gate

Superseded: serde_json is 1.0.157 in `desktop/src-tauri/Cargo.lock`, and the three
historical findings are in the reviewed list above. The paragraph is kept as a record.

The current main scan fails RustSec for serde_json 1.0.154 and the redacted
historical scan. RUSTSEC-2026-0649 and RUSTSEC-2026-0650 are fixed in 1.0.157.
Resolve with Cargo (cargo update -p serde_json --precise 1.0.157), review
the committed lockfile delta, rerun locked builds and the live audit.
The supply-chain workflow can also be called by Release with an exact source
SHA; tag builds cannot publish staging images or sign release evidence unless
it succeeds. The existing negative control, all-ref history scan and strict
audit status handling are retained. Separate source-history and all-ref counts
distinguish the selected source's ancestry from other fetched refs without
printing finding locations or bypassing either scan. Historical findings require private
classification/rotation/cleanup, not a workflow suppression.
