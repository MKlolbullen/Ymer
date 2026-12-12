# Ymer 1.0 release candidate acceptance (PP-09, product polish)

Status: **verification in progress; not a release approval**. Release candidates and 1.0.3
have been built (see "Status update" at the end), but the human acceptance matrix below is
still open. Do not publish a final release based only on passing unit tests or packaging jobs.

## Automated gates

| Gate | Required evidence |
| --- | --- |
| Locked builds | Backend, frontend, collab, native relay CI on exact candidate SHA |
| Supply chain | All existing required checks, including history scan; no bypass |
| Server | Release images, bundle, Debian package, private two-owner smoke |
| Persistence | Encrypted backup, fresh volumes, restored account/file/row/notes/favourites/public link |
| Collaboration | Two real WebSocket clients converge on row notes; stored snapshot contains both edits; fresh client reloads; committed database event observed within 5 seconds |
| Installers | Windows setup and Linux/Windows/macOS desktop artifacts; Android APK/AAB |
| Release integrity | Existing checksums, SBOM, signed provenance and verification contract |

The release workflow runs `packaging/smoke.py` against disposable bundles. It exercises
the public HTTP proxy and (with `--collab`) real Hocuspocus WebSockets, not a mocked API.
It emits an observed mutation-to-notice time, not a performance percentile or a UI latency.
A real browser/device acceptance run is still mandatory.

## Staging deployment

Use a fresh Debian/Ubuntu Vultr VM or isolated staging bundle; do not run the
account-creating smoke or restore drill against a live workspace. See
[installation](../../INSTALLATION.MD#private-vultr-vm-for-two-workspace-owners)
and [production operations](../production.md).

1. Deploy exact candidate images and record commit, version, digests and OS.
2. Disable registration; provision exactly two accounts and make both owners.
3. Restrict network access to intended users using the existing private deployment
   instructions. Confirm readiness and verify no direct API/database/storage exposure.
4. Configure off-site encrypted backups, monitor storage and run `ymerctl check`.
5. On a disposable staging server, restart API/collab/web and verify data is retained.
   Restore a backup on a separate instance. Record elapsed backup/restore time and
   verify account, attachment, database row, notes, navigation and snapshot contents.
6. Only after acceptance, back up the real instance and upgrade using the documented
   versioned bundle. Preserve the old environment and backup for rollback.

## Human acceptance matrix (record actual results, not assumed passes)

Use two separately authenticated accounts. Test browser desktop, Linux and Windows
native clients and physical Android; include macOS if distributing its installer.
Test each theme (system, light, dark, Darcula, Midnight Blue/Teal, GitHub Dark)
at desktop and narrow mobile widths.

- Open the same document, type from both devices, check convergence and reload.
- Add database rows and edit different cells concurrently; confirm board/chart update,
  relation/rollup/formula refresh, row notes and stable return link.
- Suspend/reconnect one client; verify refresh, offline document edits and sync.
- Verify favourites order and recents survive another device login; history stays private.
- Export Markdown, print PDF, CSV, mind-map/drawing/chart PNG; open the resulting files
  and check Unicode, layout, data and clipping. Browser print/PDF and native download
  behavior need separate verification.
- Publish a snapshot, edit the private document, confirm unchanged public copy,
  republish then revoke and verify old URL no longer works.
- Ask AI with selected context, switch configured model, rename/search conversation,
  recover failed request; use a real provider only with explicit consent and budget.
- Create a Factory project, approve brief and plan, build/test, stop/retry, inspect
  run history and file downloads, approve release, verify ZIP/preview. Fake sandbox
  is not evidence that real application code ran.
- Test touch navigation, keyboard focus, screen rotation, scrolling and account switch.
- Verify Android signing identity and upgrade from prior installed version; test actual
  APK rather than assuming compilation proves runtime compatibility.
- Measure p50/p95 row mutation and visible update, document sync, initial load,
  memory/CPU during two-user editing, and backup/restore duration. Record device,
  network, dataset size and sample count. Do not substitute estimates for measurements.

Record platform, exact SHA, result, evidence and issue link for each failed/skipped
case. Any blocking failure prevents release. Unavailable hardware, live credentials
or production access remains explicitly pending, not passed.

## Release decision

When all gates pass, use the existing version script to prepare the next unused
version in a pull request and verify every manifest and locked install. Run the
entire pipeline again on that SHA; publish only through the existing tagged-release
process with approval ([Releasing](../../DEVELOPMENT.md#releasing)). A final release
requires the accepted RC and a documented rollback path.


## Verified product polish (PP) baseline (2026-12-05 UTC)

PR #75 merged. Its final head `9f61e7fb16ea73e4efa7cd91047958044383bcde` passed
[functional CI](https://github.com/MKlolbullen/Ymer/actions/runs/47566518099)
(416 backend tests passed, 10 deselected) and the
[release workflow](https://github.com/MKlolbullen/Ymer/actions/runs/47566517966).
The bundle smoke job verified both private owners, concurrent data edits,
real collaboration convergence, saved row-note content, a fresh client reload,
live database notice (one 14 ms observation), and encrypted backup/restore.
Linux, Windows, macOS and Android packages built; the Android build used a
throwaway test signing key. iOS and release signing/promotion were skipped
by design on the PR. This is not a signed production release.

Subsequent main head `9bcafb57371a60580ab4b7c905701506878ec440` passed
[CI](https://github.com/MKlolbullen/Ymer/actions/runs/47580819603).
Its [supply-chain workflow](https://github.com/MKlolbullen/Ymer/actions/runs/47580819624)
still fails the redacted historical secret check; all dependency audits and
workflow syntax pass. Use the private triage procedure in
[supply-chain.md](supply-chain.md#private-historical-finding-triage).
Do not conflate the earlier PR's build evidence with a signed release on the
current SHA. The RC version bump, production signing identity, physical-device
and browser tests, and staging deployment remain pending.


## Release workflow repair (2026-12-07)

PR #97 fixed nondeterministic sibling ordering; #98 lineage is merged and its
release rehearsal succeeded. Main functional CI is green at 4617994575dd.
Current supply-chain gates report serde_json 1.0.154 (RUSTSEC-2026-0649 and
RUSTSEC-2026-0650, patched in 1.0.157) and three potential historical secret
findings. A zero-finding PR diff is not clearance of historical findings.
The private triage command remains necessary; no exceptions are granted.
(Superseded on 2026-12-08: the three findings were triaged as not secrets and are
listed in `scripts/security/secret-baseline.txt`; see the status update below.)

Release workflow changes: a tagged run must audit its exact source commit
before pushing even staging OCI images, assembling signed release evidence,
or drafting a release. Manual rehearsals use `mode=build` from a selected
branch with the tag field blank; no signing/promotion occurs. Manual `mode=draft`
on the default branch prepares `v<VERSION>` at the exact event SHA and dispatches
the complete tagged build. PRs remain build-only. Frontend and
collab-only changes also trigger release rehearsals. Tagged Android builds
use the stable keystore, alias and password when configured; otherwise they use
test keys unless `YMER_REQUIRE_SIGNED_RELEASE=true` requires stable signing.
Both APK and AAB signatures must match the signing certificate used by
the build. Temporary signing material is removed. iOS remains opt-in.
A build-only dispatch never creates a GitHub release, even from a tag. Draft mode
creates a complete draft, not an automatically published release. Its evidence
must include Windows EXE/MSI, Linux DEB/RPM/AppImage and Android APK/AAB packages.
Do not retag an existing published version. Prepare the next unused version
with scripts/version.py, merge, audit, then create the matching tag.


## Status update (2026-12-12)

- `VERSION` is 1.0.4. Tag `v1.0.0-rc.3` was built and published with every installer;
  `v1.0.3` was built, but its draft was deleted and never published, so 1.0.4 is the next release. There is no 1.0.0-rc.2 build (its tag
  is on a commit whose `VERSION` was 1.0.0-rc.1).
- The three historical secret-scan findings were inspected, are not secrets, and are
  listed one exact commit and line each in `scripts/security/secret-baseline.txt`
  ([supply chain](supply-chain.md#reviewed-historical-findings)); anything new fails.
- Tagged releases no longer need the Android keystore or Windows signing: without them
  Android uses a one-off test key and Windows installers are unsigned, and the release
  notes say so. `YMER_REQUIRE_SIGNED_RELEASE=true` refuses such a release.
- Still open: the human acceptance matrix above, physical-device and browser tests,
  the staging deployment and a production signing identity.
