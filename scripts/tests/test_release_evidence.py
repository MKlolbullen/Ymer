"""Fail-closed release evidence contract tests."""
import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts.security.release_evidence import (
    ARCHES, COMPONENTS, REQUIRED, checksum_lines, collect_files, platforms,
    evidence_attempt, promote, scan, sha256, validate_sbom, verify, write_json,
)

SBOM = {"spdxVersion": "SPDX-2.3", "SPDXID": "SPDXRef-DOCUMENT", "packages": [{"name": "fixture"}]}
RAW_INDEX = b"fixture index"
INDEX_DIGEST = "sha256:" + hashlib.sha256(RAW_INDEX).hexdigest()


def descriptor(arch, digit="1"):
    return {"platform": {"os": "linux", "architecture": arch}, "digest": "sha256:" + digit * 64}


def release_fixture(root):
    dist = root / "dist"
    dist.mkdir()
    meta = {"source_sha": "1" * 40, "version": "0.1.0", "run_id": "42", "run_attempt": "1"}
    (dist / "ymer-0.1.0-source.tar.gz").write_bytes(b"source")
    write_json(dist / "source.spdx.json", SBOM)
    images = {}
    for component in COMPONENTS:
        image = {**meta, "name": f"ghcr.io/owner/ymer-{component}", "digest": INDEX_DIGEST,
                 "platforms": {}}
        for arch in ARCHES:
            path = dist / f"image-{component}-{arch}.spdx.json"
            write_json(path, SBOM)
            image["platforms"][arch] = {"digest": "sha256:" + "2" * 64,
                                         "sbom": path.name, "sha256": sha256(path)}
        images[component] = image
    write_json(dist / "image-digests.json", {"status": "published", "images": images})
    manifest = {"schema_version": 1, **meta, "release_tag": "v0.1.0",
                "artifact_groups": sorted(REQUIRED), "image_status": "published"}
    update_inventory(dist, manifest)
    return meta


def update_inventory(dist, manifest):
    manifest["artifacts"] = [
        {"name": p.name, "size": p.stat().st_size, "sha256": sha256(p)}
        for p in sorted(dist.iterdir()) if p.name not in {"SHA256SUMS", "release-manifest.json"}
    ]
    write_json(dist / "release-manifest.json", manifest)
    (dist / "SHA256SUMS").write_text(checksum_lines(dist))


class EvidenceTests(unittest.TestCase):
    def test_multi_platform_index(self):
        index = {"manifests": [descriptor("amd64"), descriptor("arm64", "2"),
                              {"platform": {"os": "unknown", "architecture": "unknown"}}]}
        self.assertEqual(set(platforms(index)), {"amd64", "arm64"})

    def test_missing_platform_fails(self):
        with self.assertRaises(ValueError):
            platforms({"manifests": [descriptor("amd64")]})

    def test_duplicate_platform_fails(self):
        with self.assertRaises(ValueError):
            platforms({"manifests": [descriptor("amd64"), descriptor("amd64"), descriptor("arm64")]})

    def test_sbom_requires_document_identifier(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "sbom.json"
            write_json(path, {"spdxVersion": "SPDX-2.3", "packages": [{"name": "fixture"}]})
            with self.assertRaisesRegex(ValueError, "document identifier"):
                validate_sbom(path)

    def test_duplicate_asset_fails(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            out = root / "dist"
            out.mkdir()
            for group in ("dist-core", "dist-server", "dist-windows", "dist-android"):
                path = root / group
                path.mkdir()
                (path / "same.bin").write_bytes(b"fixture")
            with self.assertRaisesRegex(ValueError, "duplicate artifact"):
                collect_files(root, out)

    def test_missing_group_fails(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            with self.assertRaisesRegex(ValueError, "missing mandatory"):
                collect_files(root, root / "dist")

    def test_identity_verification_rejects_recomputed_checksums(self):
        # A self-consistent manifest is not evidence that it belongs to this run.
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            dist = root / "dist"
            dist.mkdir()
            asset = dist / "source.spdx.json"
            write_json(asset, SBOM)
            write_json(dist / "release-manifest.json", {
                "schema_version": 1, "source_sha": "1" * 40,
                "artifacts": [{"name": asset.name, "size": asset.stat().st_size, "sha256": sha256(asset)}],
            })
            (dist / "SHA256SUMS").write_text(checksum_lines(dist))
            verify(root)
            with self.assertRaisesRegex(ValueError, "identity mismatch"):
                verify(root, {"source_sha": "2" * 40}, "")

    def test_release_tag_mismatch_fails(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            dist = root / "dist"
            dist.mkdir()
            write_json(dist / "release-manifest.json", {
                "schema_version": 1, "source_sha": "1" * 40, "release_tag": "v0.1.0",
            })
            with self.assertRaisesRegex(ValueError, "release tag mismatch"):
                verify(root, {"source_sha": "1" * 40}, "v0.2.0")

    def test_checksum_verification_rejects_tampering(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            dist = root / "dist"
            dist.mkdir()
            asset = dist / "source.spdx.json"
            write_json(asset, SBOM)
            write_json(dist / "release-manifest.json", {
                "schema_version": 1,
                "artifacts": [{"name": asset.name, "size": asset.stat().st_size, "sha256": sha256(asset)}],
            })
            (dist / "SHA256SUMS").write_text(checksum_lines(dist))
            verify(root)
            asset.write_text("changed")
            with self.assertRaisesRegex(ValueError, "asset integrity"):
                verify(root)

    def test_release_identity_and_platform_sbom_linkage(self):
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {"GITHUB_REPOSITORY_OWNER": "owner"}):
            root = Path(temp)
            meta = release_fixture(root)
            verify(root, meta, "v0.1.0")
            dist = root / "dist"
            images = json.loads((dist / "image-digests.json").read_text())
            images["images"]["api"]["platforms"]["amd64"]["sha256"] = "0" * 64
            write_json(dist / "image-digests.json", images)
            manifest = json.loads((dist / "release-manifest.json").read_text())
            update_inventory(dist, manifest)
            with self.assertRaisesRegex(ValueError, "SBOM digest mismatch"):
                verify(root, meta, "v0.1.0")

    def test_promotion_uses_verified_digests_and_release_tags(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            release_fixture(root)
            env = {"GITHUB_REPOSITORY_OWNER": "owner", "SOURCE_SHA": "1" * 40,
                   "GITHUB_SHA": "1" * 40, "VERSION": "0.1.0", "GITHUB_RUN_ID": "42",
                   "GITHUB_RUN_ATTEMPT": "1", "RELEASE_TAG": "v0.1.0", "IS_RELEASE": "true"}
            with patch.dict(os.environ, env), patch("subprocess.run") as run, \
                    patch("subprocess.check_output", return_value=RAW_INDEX) as inspect:
                for prerelease in ("true", "false"):
                    os.environ["PRERELEASE"] = prerelease
                    run.reset_mock()
                    inspect.reset_mock()
                    promote(root)
                    self.assertEqual(run.call_count, 3)
                    self.assertEqual(inspect.call_count, 3 if prerelease == "true" else 6)
                    for component, call in zip(COMPONENTS, run.call_args_list):
                        command = call.args[0]
                        self.assertIn("--prefer-index=false", command)
                        self.assertEqual(command[-1], f"ghcr.io/owner/ymer-{component}@{INDEX_DIGEST}")
                        self.assertIn(f"ghcr.io/owner/ymer-{component}:0.1.0", command)
                        self.assertEqual(f"ghcr.io/owner/ymer-{component}:latest" in command,
                                         prerelease == "false")

    def test_retry_accepts_only_same_run_and_not_future_evidence(self):
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {"GITHUB_REPOSITORY_OWNER": "owner"}):
            root = Path(temp)
            meta = release_fixture(root)
            verify(root, {**meta, "run_attempt": "2"}, "v0.1.0", allow_earlier_attempt=True)
            with self.assertRaisesRegex(ValueError, "identity mismatch"):
                verify(root, {**meta, "run_id": "43", "run_attempt": "2"}, "v0.1.0",
                       allow_earlier_attempt=True)
            with self.assertRaisesRegex(ValueError, "invalid evidence run attempt"):
                verify(root, {**meta, "run_attempt": "0"}, "v0.1.0", allow_earlier_attempt=True)
        for invalid in ("0", "3", "-1", "", None):
            with self.assertRaisesRegex(ValueError, "invalid evidence run attempt"):
                evidence_attempt(invalid, "2")

    def test_syft_rejects_untrusted_executable(self):
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {"RUNNER_TEMP": temp}), \
                patch("subprocess.run") as run:
            with self.assertRaisesRegex(ValueError, "unexpected Syft executable"):
                scan("/usr/bin/syft", "dir:/tmp", Path(temp) / "source.spdx.json")
            run.assert_not_called()

    def test_promotion_rejects_non_release_and_wrong_attempt(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            release_fixture(root)
            env = {"GITHUB_REPOSITORY_OWNER": "owner", "SOURCE_SHA": "1" * 40,
                   "GITHUB_SHA": "1" * 40, "VERSION": "0.1.0", "GITHUB_RUN_ID": "42",
                   "GITHUB_RUN_ATTEMPT": "0", "RELEASE_TAG": "v0.1.0", "IS_RELEASE": "false",
                   "PRERELEASE": "true"}
            with patch.dict(os.environ, env), patch("subprocess.run") as run:
                with self.assertRaisesRegex(ValueError, "promotion requires a release"):
                    promote(root)
                os.environ["IS_RELEASE"] = "true"
                with self.assertRaisesRegex(ValueError, "invalid evidence run attempt"):
                    promote(root)
                run.assert_not_called()

    def test_promotion_rejects_changed_tag_digest(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            release_fixture(root)
            env = {"GITHUB_REPOSITORY_OWNER": "owner", "SOURCE_SHA": "1" * 40,
                   "GITHUB_SHA": "1" * 40, "VERSION": "0.1.0", "GITHUB_RUN_ID": "42",
                   "GITHUB_RUN_ATTEMPT": "1", "RELEASE_TAG": "v0.1.0", "IS_RELEASE": "true",
                   "PRERELEASE": "true"}
            with patch.dict(os.environ, env), patch("subprocess.run") as run, \
                    patch("subprocess.check_output", return_value=b"wrong"):
                with self.assertRaisesRegex(ValueError, "promoted image digest mismatch"):
                    promote(root)
                self.assertEqual(run.call_count, 1)


if __name__ == "__main__":
    unittest.main()
