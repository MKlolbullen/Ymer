"""Fail-closed release evidence contract tests."""
import hashlib
import io
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts.security.release_evidence import (
    ARCHES, COMPONENTS, REQUIRED, checksum_lines, collect_files, platforms,
    evidence_attempt, guard_release, main, promote, scan, sha256, validate_android_evidence,
    validate_desktop_evidence, validate_sbom, verify, write_json,
)

SBOM = {"spdxVersion": "SPDX-2.3", "SPDXID": "SPDXRef-DOCUMENT", "packages": [{"name": "fixture"}]}
RAW_INDEX = b"fixture index"
INDEX_DIGEST = "sha256:" + hashlib.sha256(RAW_INDEX).hexdigest()
PROMOTION_ENV = {
    "GITHUB_REPOSITORY_OWNER": "owner", "GITHUB_REPOSITORY": "owner/repo",
    "GH_TOKEN": "fixture-token", "SOURCE_SHA": "1" * 40, "GITHUB_SHA": "1" * 40,
    "VERSION": "0.1.0", "GITHUB_RUN_ID": "42", "GITHUB_RUN_ATTEMPT": "1",
    "RELEASE_TAG": "v0.1.0", "IS_RELEASE": "true", "PRERELEASE": "true",
}


def api_response(status, data, *, returncode=None, stderr="", raw_body=None):
    body = json.dumps(data) if raw_body is None else raw_body
    return subprocess.CompletedProcess(
        [], (0 if status == 200 else 1) if returncode is None else returncode,
        stdout=f"HTTP/2.0 {status} Status\r\nContent-Type: application/json\r\n\r\n{body}\n",
        stderr=stderr,
    )


def missing_release():
    return api_response(404, {"message": "Not Found", "status": "404"},
                        stderr="gh: Not Found (HTTP 404)\n")


def descriptor(arch, digit="1"):
    return {"platform": {"os": "linux", "architecture": arch}, "digest": "sha256:" + digit * 64}


def android_fixture(dist):
    artifacts = {}
    for kind in ("apk", "aab"):
        path = dist / f"Ymer-Android-0.1.0.{kind}"
        path.write_bytes(b"synthetic signed package fixture " + kind.encode())
        artifacts[kind] = {
            "filename": path.name, "size": path.stat().st_size, "sha256": sha256(path),
            "certificate_sha256": "a" * 64, "signature_verified": True,
            "abis": ["arm64-v8a", "armeabi-v7a", "x86_64"],
        }
    artifacts["apk"].update(debuggable=False, zipalign_page_size=16384)
    artifacts["aab"].update(package_id="app.ymer.mobile", version="0.1.0", version_code=10003,
                            debuggable=False, bundle_config={"optimizations": {
                                "uncompressNativeLibraries": {"enabled": True, "alignment": "PAGE_ALIGNMENT_16K"}}})
    report = {"schema_version": 1, "version": "0.1.0", "version_code": 10003,
              "package_id": "app.ymer.mobile", "native_library": "libymer_desktop_lib.so",
              "artifacts": artifacts}
    write_json(dist / "android-verification.json", report)
    return report


DESKTOP_FILES = (
    "Ymer-Setup-0.1.0.exe", "Ymer-Desktop-0.1.0_x64-setup.exe",
    "Ymer-Desktop-0.1.0_x64_en-US.msi", "Ymer-Desktop-0.1.0_amd64.deb",
    "Ymer-Desktop-0.1.0_amd64.AppImage", "Ymer-Desktop-0.1.0-1.x86_64.rpm",
)


def desktop_fixture(dist):
    for name in DESKTOP_FILES:
        (dist / name).write_bytes(b"synthetic desktop package fixture")


def release_fixture(root):
    dist = root / "dist"
    dist.mkdir()
    meta = {"source_sha": "1" * 40, "version": "0.1.0", "run_id": "42", "run_attempt": "1"}
    android_fixture(dist)
    desktop_fixture(dist)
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


class DesktopEvidenceTests(unittest.TestCase):
    def test_all_required_platform_formats(self):
        with tempfile.TemporaryDirectory() as temp:
            dist = Path(temp)
            desktop_fixture(dist)
            validate_desktop_evidence(dist, "0.1.0")

    def test_each_missing_or_empty_format_fails(self):
        for name in DESKTOP_FILES:
            for empty in (False, True):
                with self.subTest(name=name, empty=empty), tempfile.TemporaryDirectory() as temp:
                    dist = Path(temp)
                    desktop_fixture(dist)
                    if empty:
                        (dist / name).write_bytes(b"")
                    else:
                        (dist / name).unlink()
                    with self.assertRaisesRegex(ValueError, "release package"):
                        validate_desktop_evidence(dist, "0.1.0")

    def test_wrong_version_and_ambiguous_msi_fail(self):
        with tempfile.TemporaryDirectory() as temp:
            dist = Path(temp)
            desktop_fixture(dist)
            with self.assertRaises(ValueError):
                validate_desktop_evidence(dist, "0.2.0")
            (dist / "Ymer-Desktop-0.1.0_x64_sv-SE.msi").write_bytes(b"extra")
            with self.assertRaisesRegex(ValueError, "ambiguous Windows desktop MSI"):
                validate_desktop_evidence(dist, "0.1.0")

    def test_each_missing_artifact_group_fails(self):
        for missing in REQUIRED:
            with self.subTest(missing=missing), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                out = root / "dist"
                out.mkdir()
                for group in REQUIRED - {missing}:
                    path = root / group
                    path.mkdir()
                    (path / (group + ".bin")).write_bytes(b"fixture")
                with self.assertRaisesRegex(ValueError, "missing mandatory"):
                    collect_files(root, out)


class AndroidEvidenceTests(unittest.TestCase):
    def test_verified_pair_matches_report(self):
        with tempfile.TemporaryDirectory() as temp:
            dist = Path(temp)
            android_fixture(dist)
            validate_android_evidence(dist, "0.1.0")

    def test_missing_packages_or_report_fail(self):
        for name in ("android-verification.json", "Ymer-Android-0.1.0.apk", "Ymer-Android-0.1.0.aab"):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as temp:
                dist = Path(temp)
                android_fixture(dist)
                (dist / name).unlink()
                with self.assertRaisesRegex(ValueError, "missing"):
                    validate_android_evidence(dist, "0.1.0")

    def test_report_cannot_describe_other_bytes_or_identity(self):
        for mutation in ("bytes", "version", "certificate", "abi", "unsigned", "alignment", "debuggable",
                         "aab_identity", "aab_alignment"):
            with self.subTest(mutation=mutation), tempfile.TemporaryDirectory() as temp:
                dist = Path(temp)
                report = android_fixture(dist)
                if mutation == "bytes":
                    (dist / "Ymer-Android-0.1.0.apk").write_bytes(b"tampered")
                elif mutation == "version":
                    report["version"] = "0.2.0"
                elif mutation == "certificate":
                    report["artifacts"]["aab"]["certificate_sha256"] = "b" * 64
                elif mutation == "abi":
                    report["artifacts"]["apk"]["abis"].pop()
                elif mutation == "unsigned":
                    report["artifacts"]["aab"]["signature_verified"] = False
                elif mutation == "alignment":
                    report["artifacts"]["apk"]["zipalign_page_size"] = 4096
                elif mutation == "aab_identity":
                    report["artifacts"]["aab"]["package_id"] = "wrong.package"
                elif mutation == "aab_alignment":
                    report["artifacts"]["aab"]["bundle_config"] = {}
                else:
                    report["artifacts"]["apk"]["debuggable"] = True
                write_json(dist / "android-verification.json", report)
                with self.assertRaises(ValueError):
                    validate_android_evidence(dist, "0.1.0")


class ReleaseGuardTests(unittest.TestCase):
    def setUp(self):
        token = patch.dict(os.environ, {"GH_TOKEN": "fixture-token"}, clear=True)
        token.start()
        self.addCleanup(token.stop)

    def test_published_release_including_prerelease_is_immutable(self):
        for prerelease in (False, True):
            with self.subTest(prerelease=prerelease), patch("subprocess.run", return_value=api_response(
                    200, {"tag_name": "v0.1.0", "draft": False, "prerelease": prerelease})) as run:
                with self.assertRaisesRegex(ValueError, "published release.*immutable"):
                    guard_release("owner/repo", "v0.1.0")
                self.assertEqual(run.call_count, 1)

    def test_existing_draft_is_allowed_with_exact_encoded_tag_endpoint(self):
        tag = "release/v0.1.0+test?#"
        with patch("subprocess.run", return_value=api_response(
                200, {"tag_name": tag, "draft": True})) as run:
            self.assertEqual(guard_release("owner/repo", tag), "draft")
            command = run.call_args.args[0]
            self.assertEqual(command[:2], ["gh", "api"])
            self.assertEqual(command[-1], "repos/owner/repo/releases/tags/release%2Fv0.1.0%2Btest%3F%23")
            self.assertIn("--include", command)
            self.assertEqual(command[command.index("--method") + 1], "GET")
            self.assertEqual(command[command.index("--hostname") + 1], "github.com")
            self.assertIs(run.call_args.kwargs["shell"], False)
            self.assertEqual(run.call_args.kwargs["timeout"], 60)

    def test_missing_release_requires_authenticated_successful_list_access(self):
        with patch("subprocess.run", side_effect=[missing_release(), api_response(200, [])]) as run:
            self.assertEqual(guard_release("owner/repo", "v0.1.0"), "missing")
            self.assertEqual(run.call_args_list[1].args[0][-1],
                             "repos/owner/repo/releases?per_page=100&page=1")

    def test_exact_tag_404_can_still_be_an_existing_draft(self):
        draft = {"tag_name": "v0.1.0", "draft": True}
        with patch("subprocess.run", side_effect=[missing_release(), api_response(200, [draft])]):
            self.assertEqual(guard_release("owner/repo", "v0.1.0"), "draft")

    def test_draft_lookup_searches_later_pages(self):
        first = [{"tag_name": f"other-{i}", "draft": False} for i in range(100)]
        draft = {"tag_name": "v0.1.0", "draft": True}
        with patch("subprocess.run", side_effect=[missing_release(), api_response(200, first),
                                                 api_response(200, [draft])]) as run:
            self.assertEqual(guard_release("owner/repo", "v0.1.0"), "draft")
            self.assertTrue(run.call_args.args[0][-1].endswith("&page=2"))

    def test_listing_published_release_after_tag_404_still_fails(self):
        published = {"tag_name": "v0.1.0", "draft": False}
        with patch("subprocess.run", side_effect=[missing_release(), api_response(200, [published])]):
            with self.assertRaisesRegex(ValueError, "published release.*immutable"):
                guard_release("owner/repo", "v0.1.0")

    def test_unverified_404_and_authentication_errors_fail_closed(self):
        failures = [api_response(code, {"message": "failure"}) for code in (401, 403, 429, 500, 503)]
        failures += [subprocess.CompletedProcess([], 1, stdout="", stderr="network error (HTTP 404)"),
                     api_response(200, {"tag_name": "v0.1.0", "draft": True}, returncode=1),
                     api_response(404, {"message": "Not Found"}, returncode=0),
                     api_response(404, {"message": "Bad credentials"}),
                     api_response(404, {"message": "Not Found", "status": "401"})]
        for response in failures:
            with self.subTest(response=response), patch("subprocess.run", return_value=response) as run:
                with self.assertRaises(ValueError):
                    guard_release("owner/repo", "v0.1.0")
                self.assertEqual(run.call_count, 1)

    def test_network_timeout_and_missing_gh_fail_closed(self):
        for error in (OSError("network failure"), subprocess.TimeoutExpired(["gh"], 60),
                      FileNotFoundError("gh")):
            with self.subTest(error=error), patch("subprocess.run", side_effect=error):
                with self.assertRaisesRegex(ValueError, "could not verify GitHub release state"):
                    guard_release("owner/repo", "v0.1.0")

    def test_404_with_inaccessible_or_invalid_listing_fails_closed(self):
        for listing in (api_response(401, {"message": "Bad credentials"}), missing_release(),
                        api_response(200, {}), api_response(200, [None]),
                        api_response(200, [{"tag_name": "v0.1.0", "draft": "false"}]),
                        api_response(200, None, raw_body="not JSON")):
            with self.subTest(listing=listing), patch("subprocess.run", side_effect=[missing_release(), listing]):
                with self.assertRaises(ValueError):
                    guard_release("owner/repo", "v0.1.0")

    def test_invalid_json_or_ambiguous_release_state_fails_closed(self):
        releases = [None, [], {}, {"tag_name": "other", "draft": True},
                    {"tag_name": "v0.1.0", "draft": "false"},
                    {"tag_name": "v0.1.0", "draft": 1}, {"tag_name": "v0.1.0", "draft": None}]
        responses = [api_response(200, value) for value in releases]
        responses.append(api_response(200, None, raw_body="not JSON"))
        for response in responses:
            with self.subTest(response=response), patch("subprocess.run", return_value=response):
                with self.assertRaises(ValueError):
                    guard_release("owner/repo", "v0.1.0")

    def test_scan_limit_never_implies_missing(self):
        full = [{"tag_name": f"other-{i}", "draft": False} for i in range(100)]
        with patch("subprocess.run", side_effect=[missing_release()] + [api_response(200, full)] * 100):
            with self.assertRaisesRegex(ValueError, "within 100 pages"):
                guard_release("owner/repo", "v0.1.0")

    def test_missing_token_or_invalid_identity_fails_before_api(self):
        with patch.dict(os.environ, {}, clear=True), patch("subprocess.run") as run:
            with self.assertRaisesRegex(ValueError, "requires GH_TOKEN or GITHUB_TOKEN"):
                guard_release("owner/repo", "v0.1.0")
            run.assert_not_called()
        for repo, tag in (("owner/repo/extra", "v0.1.0"), ("../repo", "v0.1.0"),
                          ("--repo", "v0.1.0"), ("owner/repo", "")):
            with self.subTest(repo=repo, tag=tag), patch("subprocess.run") as run:
                with self.assertRaises(ValueError):
                    guard_release(repo, tag)
                run.assert_not_called()

    def test_github_token_environment_is_supported(self):
        with patch.dict(os.environ, {"GITHUB_TOKEN": "fixture-token"}, clear=True), \
                patch("subprocess.run", return_value=api_response(200, {"tag_name": "v0.1.0", "draft": True})):
            self.assertEqual(guard_release("owner/repo", "v0.1.0"), "draft")

    def test_cli_prints_only_reusable_release_state(self):
        with patch("sys.argv", ["release_evidence.py", "guard-release", "--repo", "owner/repo",
                                "--tag", "v0.1.0"]), patch("sys.stdout", new_callable=io.StringIO) as output, \
                patch("subprocess.run", side_effect=[missing_release(), api_response(200, [])]):
            main()
            self.assertEqual(output.getvalue(), "missing\n")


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
            for group in REQUIRED:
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
            android_fixture(dist)
            desktop_fixture(dist)
            update_inventory(dist, {"schema_version": 1, "source_sha": "1" * 40, "version": "0.1.0"})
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
            android_fixture(dist)
            desktop_fixture(dist)
            update_inventory(dist, {"schema_version": 1, "version": "0.1.0"})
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
            with patch.dict(os.environ, PROMOTION_ENV), patch("subprocess.run") as run, \
                    patch("subprocess.check_output", return_value=RAW_INDEX) as inspect:
                for state in ("draft", "missing"):
                    for prerelease in ("true", "false"):
                        with self.subTest(state=state, prerelease=prerelease):
                            responses = iter([api_response(200, {"tag_name": "v0.1.0", "draft": True})]
                                             if state == "draft" else [missing_release(), api_response(200, [])])
                            run.side_effect = lambda command, **kwargs: (
                                next(responses) if command[0] == "gh" else subprocess.CompletedProcess(command, 0))
                            os.environ["PRERELEASE"] = prerelease
                            run.reset_mock()
                            inspect.reset_mock()
                            promote(root)
                            calls = [call for call in run.call_args_list if call.args[0][0] == "docker"]
                            self.assertEqual(len(calls), 3)
                            self.assertEqual(inspect.call_count, 3 if prerelease == "true" else 6)
                            self.assertEqual(run.call_args_list[0].args[0][:2], ["gh", "api"])
                            for component, call in zip(COMPONENTS, calls):
                                command = call.args[0]
                                self.assertIn("--prefer-index=false", command)
                                self.assertEqual(command[-1], f"ghcr.io/owner/ymer-{component}@{INDEX_DIGEST}")
                                self.assertIn(f"ghcr.io/owner/ymer-{component}:0.1.0", command)
                                self.assertEqual(f"ghcr.io/owner/ymer-{component}:latest" in command,
                                                 prerelease == "false")

    def test_published_release_blocks_all_docker_promotion_calls(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            release_fixture(root)
            with patch.dict(os.environ, PROMOTION_ENV), patch("subprocess.run", return_value=api_response(
                    200, {"tag_name": "v0.1.0", "draft": False})) as run, \
                    patch("subprocess.check_output") as inspect:
                with self.assertRaisesRegex(ValueError, "published release.*immutable"):
                    promote(root)
                self.assertEqual(run.call_count, 1)
                self.assertEqual(run.call_args.args[0][:2], ["gh", "api"])
                inspect.assert_not_called()

    def test_release_api_failure_blocks_all_docker_promotion_calls(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            release_fixture(root)
            failures = [api_response(401, {"message": "Bad credentials"}),
                        api_response(403, {"message": "Resource not accessible by integration"}),
                        subprocess.CompletedProcess([], 1, stdout="", stderr="network failure"),
                        api_response(200, None, raw_body="not JSON"), OSError("network failure")]
            for failure in failures:
                with self.subTest(failure=failure), patch.dict(os.environ, PROMOTION_ENV), \
                        patch("subprocess.run", side_effect=failure if isinstance(failure, Exception) else None,
                              return_value=failure) as run, patch("subprocess.check_output") as inspect:
                    with self.assertRaises(ValueError):
                        promote(root)
                    self.assertEqual(run.call_count, 1)
                    self.assertEqual(run.call_args.args[0][:2], ["gh", "api"])
                    inspect.assert_not_called()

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
            with patch.dict(os.environ, PROMOTION_ENV), patch("subprocess.run", return_value=api_response(
                    200, {"tag_name": "v0.1.0", "draft": True})) as run, \
                    patch("subprocess.check_output", return_value=b"wrong"):
                with self.assertRaisesRegex(ValueError, "promoted image digest mismatch"):
                    promote(root)
                self.assertEqual(run.call_count, 2)
                self.assertEqual(run.call_args.args[0][:4], ["docker", "buildx", "imagetools", "create"])


if __name__ == "__main__":
    unittest.main()
