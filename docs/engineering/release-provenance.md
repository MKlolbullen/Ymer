# YM-01-05A — Release provenance and SBOM evidence

## Baseline

PRs #56 and #57 are merged. CI and all 13 applicable release jobs passed on each PR. API builds executed the locked installation for linux/amd64 and linux/arm64; full ARM64 runtime testing is still distinct. Existing frontend and historical secret findings are not exempted by this change.

## Trust boundaries and artifact flow

1. The version job resolves the source SHA and checks it against the event SHA. Downstream checkouts use that immutable SHA with credential persistence disabled. Manual releases now require dispatch on the tagged commit, e.g. `gh workflow run release.yml --ref v0.2.0 -f tag=v0.2.0` once an approved tag exists and contains this workflow.
2. On PRs, ordinary builds and bundle smoke run without publication. A read-only evidence job downloads each artifact group separately, rejects duplicate filenames and missing mandatory groups, scans the actual full source archive using Syft, and emits release-manifest.json, source.spdx.json, image-digests.json (not-published), and SHA256SUMS. The source SBOM describes dependencies in source, not a complete native binary inventory.
3. On releases, each image builder records the exact Buildx output digest, inspects the index by digest, requires both platform descriptors and generates an SPDX SBOM for each immutable child manifest using Syft. The SHA-256-verified Syft 1.57.2 binary is from the upstream public release API. The evidence job validates source/run identity and SBOM hashes before assembling the final files.
4. Only the release signing job has id-token:write and attestations:write. Pinned GitHub actions/attest v4.2.2 creates build provenance for every release asset and each OCI index, an SBOM predicate for the source archive, and a separate SBOM predicate for each image architecture. Attestations are stored in GitHub's attestation service (not pushed into OCI registry referrers in this phase). No private signing keys are required. The signed release manifest links image digests, SBOMs and checksums.
5. The publishing job has contents:write but not signing permissions. It verifies the evidence bytes and existing tag commit, and creates a draft only after signing succeeds. No signed release is created on PRs. Existing image builders still push release tags before the evidence gate; moving mutable latest promotion after signing is a follow-up. Protect release tags from unauthorized creation or movement.

## Consumer verification

Download release assets and use `sha256sum --check SHA256SUMS`. Checksums alone are not authentication. Verify signed checksums and assets:

    gh attestation verify SHA256SUMS --repo MKlolbullen/Ymer
    gh attestation verify ymer-<version>-source.tar.gz --repo MKlolbullen/Ymer
    gh attestation verify oci://ghcr.io/mklolbullen/ymer-api@sha256:<index-digest> --repo MKlolbullen/Ymer

Use the exact source SHA and expected release workflow/ref policy for production verification; repository alone is insufficient for strict trust policy. Inspect SBOM predicates using the corresponding predicate type in gh attestation verify. Image digest records provide index and platform-level immutable references for future digest-based deployment. Existing bundle default image tags are unchanged.

## Acceptance

- PR: existing CI/release checks, evidence tests, actual source SBOM and checksum manifest artifact, no attestation/publishing job.
- Authorized test release: confirm all three published OCI indexes have two platform SBOMs, GitHub attestation verification succeeds for each subject, and draft release includes the same verified files. No real release tag is created by this PR.
- Negative cases: duplicate assets, missing groups/platforms, tampered evidence, mismatched source identity must fail.
- Follow-up: verify complete release-mode execution, native mobile/desktop binary SBOM coverage, registry referrer publication if needed, post-attestation image promotion and consumer digest-pinned bundle deployment. Provenance is not a vulnerability scan or proof of bit-for-bit reproducibility. Existing security findings remain separate blockers to unrestricted production use.

## Follow-up verification hardening

The release evidence contract tests run independently of frontend installation, native packaging and image builds, with read-only permissions. Assembly still requires those builds and the contract job to succeed. Evidence collection and draft publication use --current-run to bind the manifest to the expected source SHA, version, run ID, attempt and tag; validate image identity and platform SBOM digest linkage again; and reject malformed manifest records. A locally recomputed checksum manifest is not equivalent to a trusted signature. Added negative controls for mismatched workflow identity and release tag. The existing signing job and publication permissions are unchanged. Real signing and consumer signature verification remain untested; no production tag or publish operation is authorized by this draft.
