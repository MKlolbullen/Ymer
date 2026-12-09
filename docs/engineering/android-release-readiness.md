# Android release readiness

The next Ymer candidate must use the existing Tauri app and release pipeline. No Expo rewrite, server replacement, historical retag, or public release is part of this repair.

## Release blockers being repaired

- Server changes must finish deleting the previous server’s offline documents before the relay allows requests to the new server. Failed or blocked cleanup must keep the reset pending and show a retryable error.
- Successful account changes must cancel and clear private in-memory query results before another account becomes visible. Failed server logout must keep the current session and report the failure.
- APK and AAB collection must verify the configured certificate, application identity, version, all three supported native ABIs, and 16-KiB compatibility for 64-bit native libraries. A machine-readable record must bind verification results to package hashes.
- Emulator startup must verify the rendered server picker, not just a living process. Blank or error WebViews must fail.
- A rerun must refuse to promote images or replace assets for an already published release. Existing drafts may be retried through the verified pipeline.

## Candidate boundary

The repository currently declares `1.0.0-rc.3`. The published `v1.0.0-rc.2` tag points at a commit declaring `1.0.0-rc.1`; its release workflow stopped at version validation. Preserve that tag and use a fresh, matching tag only after candidate acceptance.

PR builds use an ephemeral signing key and are development candidates. They cannot update an installed package signed by another key. Production Android signing requires the project’s stable keystore. Signing configuration and release approval remain separate from build success.

## Acceptance evidence

Record the exact candidate commit, focused regression tests, locked frontend/native checks, Android APK/AAB verification record, emulator result and artifact SHA-256 values. Physical Android installation, lifecycle/offline editing, two-account collaboration, upgrade-signature compatibility and release approval must be recorded separately. Keep any unavailable check pending.

Do not disable security gates, enable release WebView debugging, expose credentials, merge unrelated work, or publish a candidate automatically.

## Local validation for this repair

On 9 December 2026, the host release suite passed 92 tests, and the actual picker-script suite passed eight tests. The frontend passed 121 tests across 26 files and its TypeScript check. The bundled mobile frontend built successfully. The locked relay suite passed eight unit tests and ten integration tests with Rust 1.100.1; strict Clippy also passed. Workflow actionlint, shell syntax and whitespace checks passed.

The host package-verifier tests use synthetic packages and mocked SDK commands for failure coverage. The full APK/AAB verifier and rendered-picker smoke test must also pass against the new native packages on GitHub's Android runner. No physical Android device or production signing key was used for local validation.

Offline cleanup deliberately stops when database enumeration is unavailable or deletion is blocked. Its recovery message directs the user to update their browser or Android System WebView, close other Ymer tabs, or clear site data. A failed server logout leaves the session visible; a successful server logout followed by a cleanup failure shows a separate persistent cleanup warning.
