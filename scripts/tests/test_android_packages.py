"""Android release verification contracts; no SDK, keys, or real packages needed."""
import argparse
import hashlib
import io
import json
import shutil
import stat
import struct
import subprocess
import tempfile
import unittest
import warnings
import zipfile
from pathlib import Path
from unittest.mock import patch

from scripts import verify_android_packages as verifier

DER = b"synthetic public certificate DER"
CERT = hashlib.sha256(DER).hexdigest()
OTHER_CERT = "0" * 64
PEM = b"-----BEGIN CERTIFICATE-----\nY2VydA==\n-----END CERTIFICATE-----\n"
VERSION = "1.0.0-rc.3"
CODE = "10000303"
LIBRARY = "libymer_desktop_lib.so"
BADGING = (f"package: name='app.ymer.mobile' versionCode='{CODE}' versionName='{VERSION}'\n"
           "application-label:'Ymer'\n").encode()
MANIFEST = (f'<manifest xmlns:android="http://schemas.android.com/apk/res/android" '
            f'package="app.ymer.mobile" android:versionCode="{CODE}" android:versionName="{VERSION}">'
            '<application/></manifest>').encode()
CONFIG = {"bundletool": {"version": "1.18.3"}, "optimizations": {
    "uncompressNativeLibraries": {"enabled": True, "alignment": "PAGE_ALIGNMENT_16K"}}}


def elf(abi="arm64-v8a", alignments=None):
    bits, machine = verifier.ABIS[abi]
    alignments = alignments if alignments is not None else [16384 if bits == 2 else 4096]
    header_size, entry_size = (64, 56) if bits == 2 else (52, 32)
    size = header_size + entry_size * len(alignments)
    ident = b"\x7fELF" + bytes([bits, 1, 1]) + b"\0" * 9
    header = struct.pack("<HHIQQQIHHHHHH" if bits == 2 else "<HHIIIIIHHHHHH",
                         3, machine, 1, 0, header_size, 0, 0, header_size,
                         entry_size, len(alignments), 0, 0, 0)
    segments = []
    for alignment in alignments:
        values = (1, 5, 0, 0, 0, size, size, alignment) if bits == 2 else (
            1, 0, 0, 0, size, size, 5, alignment)
        segments.append(struct.pack("<IIQQQQQQ" if bits == 2 else "<IIIIIIII", *values))
    return ident + header + b"".join(segments)


def entries(kind):
    prefix = "lib" if kind == "apk" else "base/lib"
    return {f"{prefix}/{abi}/{LIBRARY}": elf(abi) for abi in verifier.ABIS} | {
        "AndroidManifest.xml" if kind == "apk" else "base/manifest/AndroidManifest.xml": b"fixture"}


def write_zip(path, files):
    with zipfile.ZipFile(path, "w") as archive:
        for name, data in files.items():
            archive.writestr(name, data)


class PackageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.args = argparse.Namespace(apk=self.root / "input.apk", aab=self.root / "input.aab",
                                       build_tools=self.root / "sdk", expected_cert_file=self.root / "cert.sha256",
                                       bundletool=self.root / "bundletool.jar",
                                       version=VERSION, version_code=CODE, output_dir=self.root / "dist",
                                       signer_output=None)
        for kind in ("apk", "aab"):
            write_zip(getattr(self.args, kind), entries(kind))
        self.args.expected_cert_file.write_text(CERT + "\n")
        self.outputs = {"apksigner": f"Signer #1 certificate SHA-256 digest: {CERT}\n".encode(),
                        "jarsigner": b"\njar verified.\nWarning: fixture warning\n",
                        "keytool": b"Signer #1:\nCertificate #1:\n" + PEM,
                        "openssl": DER, "aapt2": BADGING, "zipalign": b"Verification successful\n",
                        "java:manifest": MANIFEST, "java:config": json.dumps(CONFIG).encode()}
        self.codes = {}
        self.calls = []
        self.run_patch = patch.object(verifier.subprocess, "run", side_effect=self.run_tool)
        self.mock_run = self.run_patch.start()
        self.addCleanup(self.run_patch.stop)

    def run_tool(self, args, **kwargs):
        self.calls.append((args, kwargs))
        self.assertEqual(kwargs["env"]["LC_ALL"], "C")
        self.assertTrue(kwargs["capture_output"])
        self.assertGreater(kwargs["timeout"], 0)
        tool = Path(args[0]).name
        if tool == "java":
            self.assertEqual(args[:4], ["java", "-jar", str(self.args.bundletool), "dump"])
            self.assertEqual(args[5:], ["--bundle", str(self.args.aab)])
            tool += ":" + args[4]
        return subprocess.CompletedProcess(args, self.codes.get(tool, 0), self.outputs[tool],
                                           b"uncontrolled secret-looking tool output")

    def rejected(self, message):
        with self.assertRaisesRegex(ValueError, message):
            verifier.verify(self.args)
        self.assertFalse(self.args.output_dir.exists(), "Failure must not publish any output")

    def test_verified_packages_and_safe_report(self):
        self.args.signer_output = self.args.output_dir / "android-signer.sha256"
        report = verifier.verify(self.args)
        saved = json.loads((self.args.output_dir / "android-verification.json").read_text())
        self.assertEqual(report, saved)
        self.assertNotIn(str(self.root), json.dumps(report))
        self.assertEqual(report["version"], VERSION)
        self.assertEqual(report["version_code"], int(CODE))
        self.assertEqual(report["native_library"], LIBRARY)
        for kind in ("apk", "aab"):
            artifact = report["artifacts"][kind]
            destination = self.args.output_dir / artifact["filename"]
            self.assertEqual(destination.read_bytes(), getattr(self.args, kind).read_bytes())
            self.assertEqual(artifact["sha256"], hashlib.sha256(destination.read_bytes()).hexdigest())
            self.assertEqual(artifact["size"], destination.stat().st_size)
            self.assertEqual(artifact["certificate_sha256"], CERT)
            self.assertEqual(artifact["abis"], sorted(verifier.ABIS))
            self.assertTrue(artifact["signature_verified"])
            for name, check in artifact["elf"].items():
                self.assertEqual(check["page_size_checked"], None if "/armeabi-v7a/" in name else 16384)
        self.assertEqual(report["artifacts"]["apk"]["zipalign_page_size"], 16384)
        self.assertFalse(report["artifacts"]["apk"]["debuggable"])
        aab = report["artifacts"]["aab"]
        self.assertEqual(aab["package_id"], "app.ymer.mobile")
        self.assertEqual(aab["version"], VERSION)
        self.assertEqual(aab["version_code"], int(CODE))
        self.assertFalse(aab["debuggable"])
        self.assertEqual(aab["bundle_config"], {"optimizations": CONFIG["optimizations"]})
        self.assertEqual(self.args.signer_output.read_text(), CERT + "\n")
        commands = [call[0] for call in self.calls]
        self.assertIn([str(self.args.build_tools / "zipalign"), "-c", "-P", "16", "-v", "4", str(self.args.apk)], commands)
        self.assertIn([str(self.args.build_tools / "apksigner"), "verify", "--print-certs", str(self.args.apk)], commands)
        for dump in ("manifest", "config"):
            self.assertIn(["java", "-jar", str(self.args.bundletool), "dump", dump,
                           "--bundle", str(self.args.aab)], commands)
        openssl = next(call for call in self.calls if Path(call[0][0]).name == "openssl")
        self.assertEqual(openssl[1]["input"], PEM.rstrip(b"\n"))

    def test_optional_signer_output_is_not_default(self):
        verifier.verify(self.args)
        self.assertFalse((self.args.output_dir / "android-signer.sha256").exists())

    def test_signer_certificate_mismatch(self):
        self.outputs["apksigner"] = self.outputs["apksigner"].replace(CERT.encode(), OTHER_CERT.encode())
        self.rejected("APK signing certificate does not match")

    def test_aab_certificate_mismatch(self):
        self.outputs["openssl"] = b"another certificate"
        self.rejected("AAB signing certificate does not match")

    def test_unsigned_aab_and_nonexact_confirmation(self):
        for output in (b"jar is unsigned.\n", b"not jar verified.\n", b" jar verified.\n", b"jar verified. \n", b""):
            with self.subTest(output=output):
                self.outputs["jarsigner"] = output
                self.rejected("did not confirm")

    def test_ambiguous_or_missing_aab_certificates(self):
        for output in (b"", b"Not a signed jar file", PEM + PEM,
                       PEM + b"-----BEGIN CERTIFICATE-----\nbad", PEM.replace(b"END CERTIFICATE", b"END BROKEN")):
            with self.subTest(output=output):
                self.outputs["keytool"] = output
                self.rejected("missing or ambiguous")

    def test_empty_openssl_certificate(self):
        self.outputs["openssl"] = b""
        self.rejected("empty AAB certificate")

    def test_metadata_mismatches_and_debuggable(self):
        mutations = ((b"app.ymer.mobile", b"app.other.mobile", "package ID"),
                     (CODE.encode(), b"9", "version code"),
                     (VERSION.encode(), b"1.0.0", "version name"))
        for old, new, error in mutations:
            with self.subTest(error=error):
                self.outputs["aapt2"] = BADGING.replace(old, new)
                self.rejected(error)
        for marker in (b"application-debuggable\n", b"application-debuggable: true\n"):
            self.outputs["aapt2"] = BADGING + marker
            self.rejected("debuggable")
        self.outputs["aapt2"] = BADGING + BADGING
        self.rejected("exactly one package")
        self.outputs["aapt2"] = BADGING.replace(b"package: ", b"package: name='extra' ")
        self.rejected("duplicate package metadata")

    def test_aab_metadata_mismatches_and_missing_fields(self):
        for old, new, error in ((b'app.ymer.mobile', b'app.other.mobile', "AAB package ID"),
                                (CODE.encode(), b'9', "AAB version code"),
                                (VERSION.encode(), b'1.0.0', "AAB version name"),
                                (b'package=', b'notPackage=', "AAB package ID"),
                                (b'android:versionCode=', b'versionCode=', "AAB version code"),
                                (b'android:versionName=', b'versionName=', "AAB version name"),
                                (b'http://schemas.android.com/apk/res/android', b'urn:wrong', "AAB version code")):
            with self.subTest(error=error, replacement=new):
                self.outputs["java:manifest"] = MANIFEST.replace(old, new)
                self.rejected(error)

    def test_aab_malformed_manifest_and_wrong_root(self):
        for output in (b"", b"not XML", b"<manifest>", MANIFEST + MANIFEST,
                       MANIFEST.replace(b'package=', b'package="duplicate" package='),
                       b'<?xml version="1.0" encoding="unknown-encoding"?><manifest/>'):
            with self.subTest(output=output):
                self.outputs["java:manifest"] = output
                self.rejected("AAB manifest XML is malformed")
        self.outputs["java:manifest"] = MANIFEST.replace(b"manifest", b"not-manifest")
        self.rejected("AAB manifest root")

    def test_aab_requires_one_application_and_rejects_debuggable(self):
        for application in (b"", b"<application/><application/>", b"<wrapper><application/></wrapper>",
                            b"<application><application/></application>"):
            with self.subTest(application=application):
                self.outputs["java:manifest"] = MANIFEST.replace(b"<application/>", application)
                self.rejected("exactly one application")
        for value in (b"true", b"1", b"TRUE", b"@bool/debuggable", b""):
            with self.subTest(debuggable=value):
                self.outputs["java:manifest"] = MANIFEST.replace(
                    b"<application/>", b'<application android:debuggable="' + value + b'"/>')
                self.rejected("AAB is debuggable")

    def test_aab_explicitly_non_debuggable_manifest_is_accepted(self):
        self.outputs["java:manifest"] = MANIFEST.replace(
            b"<application/>", b'<application android:debuggable="false"/>')
        self.assertFalse(verifier.verify(self.args)["artifacts"]["aab"]["debuggable"])

    def test_aab_config_requires_direct_schema_and_16k_alignment(self):
        variants = [None, [], {}, {"optimizations": None}, {"optimizations": []},
                    {"optimizations": {}}, {"optimizations": {"uncompressNativeLibraries": True}},
                    {"uncompressNativeLibraries": {"enabled": True, "alignment": "PAGE_ALIGNMENT_16K"}},
                    {"optimizations": {"other": CONFIG["optimizations"]["uncompressNativeLibraries"]}}]
        for native in ({}, {"enabled": True}, {"enabled": True, "alignment": "PAGE_ALIGNMENT_4K"},
                       {"enabled": True, "alignment": "PAGE_ALIGNMENT_UNSPECIFIED"},
                       {"enabled": True, "alignment": None},
                       {"enabled": True, "alignment": ["PAGE_ALIGNMENT_16K"]}):
            variants.append({"optimizations": {"uncompressNativeLibraries": native}})
        for enabled in (None, False, 1, "true"):
            variants.append({"optimizations": {"uncompressNativeLibraries": {
                "enabled": enabled, "alignment": "PAGE_ALIGNMENT_16K"}}})
        for config in variants:
            with self.subTest(config=config):
                self.outputs["java:config"] = json.dumps(config).encode()
                self.rejected("AAB bundle config")

    def test_aab_malformed_config_json(self):
        for output in (b"", b"not JSON", b'{"optimizations":', b'{} {}', b'\xff'):
            with self.subTest(output=output):
                self.outputs["java:config"] = output
                self.rejected("AAB bundle config JSON is malformed")

    def test_required_manifest_missing_misplaced_or_directory(self):
        for kind in ("apk", "aab"):
            original = entries(kind)
            manifest = next(name for name in original if name.endswith("AndroidManifest.xml"))
            for replacement in (None, "wrong/AndroidManifest.xml", manifest + "/"):
                files = dict(original)
                del files[manifest]
                if replacement:
                    files[replacement] = b"fixture"
                with self.subTest(kind=kind, replacement=replacement):
                    write_zip(getattr(self.args, kind), files)
                    self.rejected("required Android manifest file")
            directory = zipfile.ZipInfo(manifest)
            directory.create_system = 3
            directory.external_attr = (stat.S_IFDIR | 0o755) << 16
            files = {name: data for name, data in original.items() if name != manifest}
            write_zip(getattr(self.args, kind), files | {directory: b""})
            self.rejected("required Android manifest file")
            write_zip(getattr(self.args, kind), original)

    def test_missing_extra_or_misplaced_native_libraries(self):
        for kind in ("apk", "aab"):
            original = entries(kind)
            native = next(name for name in original if name.endswith(".so"))
            variants = [dict(original), dict(original), dict(original), dict(original)]
            del variants[0][native]
            variants[1][native.replace("arm64-v8a", "x86")] = elf("x86_64")
            variants[2][native.replace(LIBRARY, "libunexpected.so")] = elf()
            variants[3]["assets/libunexpected.so"] = elf()
            for index, files in enumerate(variants):
                with self.subTest(kind=kind, variant=index):
                    write_zip(getattr(self.args, kind), files)
                    self.rejected("ABI/library set")
            write_zip(getattr(self.args, kind), original)

    def test_bad_alignment_in_either_package(self):
        for kind in ("apk", "aab"):
            for abi in ("arm64-v8a", "x86_64"):
                files = entries(kind)
                native = next(name for name in files if f"/{abi}/" in name)
                files[native] = elf(abi, [16384, 4096])
                write_zip(getattr(self.args, kind), files)
                with self.subTest(kind=kind, abi=abi):
                    self.rejected("below 16384")
            write_zip(getattr(self.args, kind), entries(kind))

    def test_unsafe_zip_paths(self):
        for name in ("../escape", "/absolute", "a/../../b", "a\\b", "C:/drive", "a//b", "a/./b", "a\nb"):
            with self.subTest(name=name):
                write_zip(self.args.apk, entries("apk") | {name: b"unsafe"})
                self.rejected("unsafe path")

    def test_zip_symlinks_and_duplicates(self):
        for kind in ("apk", "aab"):
            path = getattr(self.args, kind)
            link = zipfile.ZipInfo("symlink")
            link.create_system = 3
            link.external_attr = (stat.S_IFLNK | 0o777) << 16
            write_zip(path, entries(kind) | {link: b"../outside"})
            self.rejected("symlink or special file")
            write_zip(path, entries(kind))
            for duplicate in (next(iter(entries(kind))),
                              next(name for name in entries(kind) if name.endswith("AndroidManifest.xml"))):
                with self.subTest(kind=kind, duplicate=duplicate):
                    with warnings.catch_warnings(), zipfile.ZipFile(path, "a") as archive:
                        warnings.simplefilter("ignore", UserWarning)
                        archive.writestr(duplicate, b"duplicate")
                    self.rejected("duplicate paths")
                    write_zip(path, entries(kind))

    def test_tool_failures_do_not_collect(self):
        with patch.object(verifier.shutil, "copyfile") as copy:
            for tool in self.outputs:
                with self.subTest(tool=tool):
                    self.codes = {tool: 1}
                    self.rejected(f"{tool.split(':')[0]} verification command failed")
            copy.assert_not_called()

    def test_bad_expected_digest_or_filename(self):
        for value in ("", CERT.upper(), "zz" * 32, CERT + "\n" + CERT):
            self.args.expected_cert_file.write_text(value)
            self.rejected("one lowercase SHA-256")
        self.args.expected_cert_file.write_text(CERT)
        for value in ("", "../escape", "/absolute", "1.0\nunsafe"):
            self.args.version = value
            self.rejected("safe nonempty")
        self.args.version = VERSION
        for value in ("0", "-1", "1.2", "001", "1\n"):
            self.args.version_code = value
            self.rejected("positive decimal")

    def test_changed_source_during_verification(self):
        def changing_tool(args, **kwargs):
            result = self.run_tool(args, **kwargs)
            if Path(args[0]).name == "zipalign":
                with self.args.apk.open("ab") as handle:
                    handle.write(b"changed")
            return result
        self.mock_run.side_effect = changing_tool
        self.rejected("changed during verification")

    def test_changed_copy_never_publishes_either_package(self):
        copy = shutil.copyfile
        def changing_copy(source, target):
            copy(source, target)
            if source == self.args.aab:
                with target.open("ab") as handle:
                    handle.write(b"changed")
        self.args.signer_output = self.args.output_dir / "android-signer.sha256"
        with patch.object(verifier.shutil, "copyfile", side_effect=changing_copy):
            with self.assertRaisesRegex(ValueError, "changed while collecting"):
                verifier.verify(self.args)
        self.assertEqual(list(self.args.output_dir.iterdir()), [])

    def test_output_cannot_overwrite_verification_input(self):
        self.args.signer_output = self.args.expected_cert_file
        self.rejected("overwrite verification inputs")
        self.assertEqual(self.args.expected_cert_file.read_text(), CERT + "\n")

    def cli(self):
        return [part for name in ("apk", "aab", "build_tools", "bundletool", "expected_cert_file", "version", "version_code", "output_dir")
                for part in ("--" + name.replace("_", "-"), str(getattr(self.args, name)))]

    def test_bundletool_cli_argument_is_required(self):
        args = self.cli()
        index = args.index("--bundletool")
        del args[index:index + 2]
        with patch("sys.stderr", new_callable=io.StringIO) as error, self.assertRaises(SystemExit) as exit:
            verifier.main(args)
        self.assertEqual(exit.exception.code, 2)
        self.assertIn("--bundletool", error.getvalue())
        self.mock_run.assert_not_called()

    def test_cli_and_safe_errors(self):
        with patch("sys.stdout", new_callable=io.StringIO):
            self.assertEqual(verifier.main(self.cli()), 0)
        shutil.rmtree(self.args.output_dir)
        for failure in (FileNotFoundError("private path"), ValueError("private library detail"),
                        subprocess.TimeoutExpired("private command", 180)):
            self.mock_run.side_effect = failure
            with patch("sys.stderr", new_callable=io.StringIO) as error:
                self.assertEqual(verifier.main(self.cli()), 1)
                self.assertNotIn("private", error.getvalue())
            self.assertFalse(self.args.output_dir.exists())
        self.mock_run.side_effect = self.run_tool
        self.args.apk.write_bytes(b"not a ZIP")
        with patch("sys.stderr", new_callable=io.StringIO) as error:
            self.assertEqual(verifier.main(self.cli()), 1)
            self.assertNotIn(str(self.root), error.getvalue())

    def test_bad_zip_crc_fails_closed(self):
        data = self.args.apk.read_bytes()
        self.args.apk.write_bytes(data.replace(b"fixture", b"fixturX", 1))
        with patch("sys.stderr", new_callable=io.StringIO):
            self.assertEqual(verifier.main(self.cli()), 1)
        self.assertFalse(self.args.output_dir.exists())


class CertificateTests(unittest.TestCase):
    def test_old_and_new_signer_labels_duplicate_schemes_and_stamp(self):
        for output in (f"Signer #1 certificate SHA-256 digest: {CERT}\n",
                       f"V3.0 Signer: certificate SHA-256 digest: {CERT}\n",
                       f"V2 Signer: certificate SHA-256 digest: {CERT}\nV3.0 Signer: certificate SHA-256 digest: {CERT}\n",
                       f"Signer #1 certificate SHA-256 digest: {CERT.upper()}\n",
                       f"Source Stamp certificate SHA-256 digest: {OTHER_CERT}\nSigner #1 certificate SHA-256 digest: {CERT}\n",
                       f"Source Stamp Signer certificate SHA-256 digest: {OTHER_CERT}\nSigner #1 certificate SHA-256 digest: {CERT}\n"):
            with self.subTest(output=output):
                self.assertEqual(verifier.apk_certificate(output.encode()), CERT)

    def test_unknown_malformed_missing_or_multiple_signers(self):
        for output in ("", f"Source Stamp Signer certificate SHA-256 digest: {CERT}\n",
                       f"Unknown Signer certificate SHA-256 digest: {CERT}\n",
                       f"Signer #1 certificate SHA-256 digest: {CERT}\nUnknown Signer certificate SHA-256 digest: {CERT}\n",
                       "Signer #1 certificate SHA-256 digest: not-a-digest\n",
                       f"Signer #1 certificate SHA-256 digest: {CERT}\nSigner #2 certificate SHA-256 digest: {OTHER_CERT}\n"):
            with self.subTest(output=output), self.assertRaises(ValueError):
                verifier.apk_certificate(output.encode())


class ElfTests(unittest.TestCase):
    def check(self, data, abi="arm64-v8a"):
        return verifier.elf_check(io.BytesIO(data), len(data), abi)

    def test_alignment_accepts_64bit_16k_or_larger_and_exempts_32bit(self):
        for abi in verifier.ABIS:
            result = self.check(elf(abi), abi)
            self.assertEqual(result["page_size_checked"], None if abi == "armeabi-v7a" else 16384)
        self.assertEqual(self.check(elf(alignments=[65536]))["minimum_load_alignment"], 65536)

    def test_invalid_headers_and_load_segments(self):
        original = elf()
        variants = [b"", b"not ELF" + original[7:], original[:32], original[:80]]
        for offset, fmt, value in ((4, "B", 3), (5, "B", 2), (16, "H", 2), (18, "H", 62),
                                   (32, "Q", 2 ** 40), (52, "H", 0), (54, "H", 0), (56, "H", 65535),
                                   (64, "I", 2), (80, "Q", 1), (104, "Q", 0)):
            changed = bytearray(original)
            struct.pack_into("<" + fmt, changed, offset, value)
            variants.append(bytes(changed))
        variants.extend(elf(alignments=[value]) for value in (0, 1, 4096, 8192, 24576))
        for index, data in enumerate(variants):
            with self.subTest(variant=index), self.assertRaises(ValueError):
                self.check(data)


if __name__ == "__main__":
    unittest.main()
