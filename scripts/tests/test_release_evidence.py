"""Fail-closed release evidence contract tests."""
import tempfile
import unittest
from pathlib import Path

from scripts.security.release_evidence import (
    checksum_lines, collect_files, platforms, sha256, verify, write_json,
)


def descriptor(arch, digit="1"):
    return {"platform": {"os": "linux", "architecture": arch}, "digest": "sha256:" + digit * 64}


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
            write_json(asset, {"spdxVersion": "SPDX-2.3", "packages": [{"name": "fixture"}]})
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
            write_json(asset, {"spdxVersion": "SPDX-2.3", "packages": [{"name": "fixture"}]})
            write_json(dist / "release-manifest.json", {
                "schema_version": 1,
                "artifacts": [{"name": asset.name, "size": asset.stat().st_size, "sha256": sha256(asset)}],
            })
            (dist / "SHA256SUMS").write_text(checksum_lines(dist))
            verify(root)
            asset.write_text("changed")
            with self.assertRaisesRegex(ValueError, "asset integrity"):
                verify(root)


if __name__ == "__main__":
    unittest.main()
