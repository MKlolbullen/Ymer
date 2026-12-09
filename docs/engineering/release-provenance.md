# YM-01-05A — Release provenance and SBOM evidence

## Baseline

PRs #56 and #57 are merged. CI and all 13 applicable release jobs passed on each PR. API builds executed the locked installation for linux/amd64 and linux/arm64; full ARM64 runtime testing is still distinct. Existing frontend and historical secret findings are not exempted by this change.

## Trust boundaries and artifact flow

1. The version job resolves the source SHA and checks it against the event SHA. Downstream checkouts use that immutable SHA with credential persistence disabled. Manual `mode=draft` on the default branch validates manifests, creates/reuses `v<VERSION>` only on that exact event SHA, and explicitly dispatches a separate complete build on the tag. The launcher has tag-creation and dispatch permissions; a pre-checkout guard rejects feature branches. Conflicting tags and published releases are refused. Signing and attestation still run on the exact tag ref, e.g. `gh workflow run release.yml --ref v0.2.0 -f mode=draft -f tag=v0.2.0`. Manual `mode=build` and PRs have no release mutation path.
2. On PRs, ordinary builds and bundle smoke run without publication. A read-only evidence job downloads each artifact group separately, rejects duplicate filenames and missing mandatory groups, scans the actual full source archive using Syft, and emits release-manifest.json, source.spdx.json, image-digests.json (not-published), and SHA256SUMS. The source SBOM describes dependencies in source, not a complete native binary inventory.
3. On releases, each image builder pushes a run-and-attempt-specific staging tag, records the exact Buildx output digest, inspects the index by digest, requires both platform descriptors and generates an SPDX SBOM for each immutable child manifest using Syft. Staging tags and digests can be visible and pulled before signing. The SHA-256-verified Syft 1.57.2 binary is from the upstream public release API. The evidence job validates source/run identity and SBOM hashes before assembling the final files.
4. Only the release signing job has id-token:write and attestations:write. Pinned GitHub actions/attest v4.2.2 creates build provenance for every release asset and each OCI index, an SBOM predicate for the source archive, and a separate SBOM predicate for each image architecture. Attestations are stored in GitHub's attestation service (not pushed into OCI registry referrers in this phase). No private signing keys are required. The signed release manifest links image digests, SBOMs and checksums.
5. After every attestation succeeds, a separate job verifies the evidence and promotes each recorded index by digest to its version tag and, for stable releases, `latest`; it verifies each resulting tag against that digest. The publishing job has contents:write but not signing permissions. It verifies the evidence bytes and existing tag commit, and creates a draft only after promotion succeeds. PRs neither push nor sign nor publish.

The repository now has active immutable release tag ruleset [28756058](https://github.com/MKlolbullen/Ymer/rules/28756058), matching `refs/tags/v*`, forbidding update and deletion, with no bypass actors. The main engineering gate [28756098](https://github.com/MKlolbullen/Ymer/rules/28756098) is also active. Verify both before any release. A second tag check only narrows the race; it does not prevent a permitted bypass actor from moving a tag between verification and release creation. Limit bypass permissions and protect tag creation as appropriate for the repository.

Promotion of the three images is not atomic. A failure can leave some version or `latest` tags promoted and others unchanged, even though no draft is created. Inspect each tag against the signed `image-digests.json` before use; correct partial promotion only through an authorized release rerun. Staging tags are not automatically deleted. Official draft launchers and tagged builds share a serialized workflow group; launchers dispatch and finish without waiting for their child build. Promotion jobs also share a concurrency group. Operators must sequence different stable releases to avoid an older release moving `latest` after a newer one. GitHub may replace a pending run in a concurrency group.

Complete evidence from an earlier successful attempt of the same workflow run may be reused by downstream signing, promotion and publication. Source, version, tag, run ID and evidence-internal image attempt identity still must match; future attempts are rejected. Assembly retains strict same-attempt image records: if image/evidence generation fails and a retry mixes image build attempts, use a fresh dispatch on the exact immutable tagged commit. No cross-run reuse.

## Consumer verification

Download release assets and use `sha256sum --check SHA256SUMS`. Checksums alone are not authentication. Verify signed checksums and assets:

    gh attestation verify SHA256SUMS --repo MKlolbullen/Ymer
    VERSION=0.1.0-beta.2 # replace with the downloaded release version
    API_DIGEST="$(python3 -c 'import json; print(json.load(open("image-digests.json"))["images"]["api"]["digest"])')"
    gh attestation verify "ymer-$VERSION-source.tar.gz" --repo MKlolbullen/Ymer
    gh attestation verify "oci://ghcr.io/mklolbullen/ymer-api@$API_DIGEST" --repo MKlolbullen/Ymer

Use the exact source SHA and expected release workflow/ref policy for production verification; repository alone is insufficient for strict trust policy. Inspect SBOM predicates using the corresponding predicate type in gh attestation verify. Image digest records provide index and platform-level immutable references for future digest-based deployment. Existing bundle default image tags are unchanged.

## Acceptance

- PR: existing CI/release checks, evidence tests, actual source SBOM and checksum manifest artifact, no attestation/publishing job.
- Authorized test release: confirm all three published OCI indexes have two platform SBOMs, GitHub attestation verification succeeds for each subject, and draft release includes the same verified files. No real release tag is created by this PR.
- Negative cases: duplicate assets, missing groups/platforms, tampered evidence, mismatched source identity must fail.
- Follow-up: verify complete release-mode execution, native mobile/desktop binary SBOM coverage, registry referrer publication if needed, and consumer digest-pinned bundle deployment. Provenance is not a vulnerability scan or proof of bit-for-bit reproducibility. Existing security findings remain separate blockers to unrestricted production use.

## Follow-up verification hardening

The release evidence contract tests run independently of frontend installation, native packaging and image builds, with read-only permissions. Assembly still requires those builds and the contract job to succeed. Evidence collection and draft publication use --current-run to bind the manifest to the expected source SHA, version, run ID, attempt and tag; validate image identity and platform SBOM digest linkage again; and reject malformed manifest records. A locally recomputed checksum manifest is not equivalent to a trusted signature. Added negative controls for mismatched workflow identity and release tag. The existing signing job and publication permissions are unchanged. Real signing and consumer signature verification remain untested; no production tag or publish operation is authorized by this draft.

The Syft scanner accepts only the runner-local checksum-verified binary; argv is passed directly without a shell. No shell escaping is required. Evidence assembly now also requires successful desktop builds and successful or intentionally skipped iOS, not cancellation. PR #67's broad Minimatch override is replaced by the narrower already audited #66 graph, with a Jake/Filelist compatibility regression check. Rate-limit tests use a deterministic module-local clock; production authentication is unchanged.
