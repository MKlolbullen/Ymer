#!/usr/bin/env python3
"""Verify signed Android release packages before collecting them (Python 3.11+)."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import tomllib
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ABIS = {"arm64-v8a": (2, 183), "armeabi-v7a": (1, 40), "x86_64": (2, 62)}
PAGE_SIZE = 16384
SIGNER = re.compile(
    r"(?:Signer #[1-9][0-9]*|V[0-9]+(?:\.[0-9]+)? Signer:) certificate SHA-256 digest: ([0-9a-fA-F]{64})"
)


class VerificationError(ValueError):
    """A verifier-owned message safe to display without tool output or input paths."""


def require(condition: bool, message: str) -> None:
    if not condition:
        raise VerificationError(message)


def command(args: list[str], data: bytes | None = None) -> bytes:
    """Never echo tool output: it may contain uncontrolled package metadata."""
    name = Path(args[0]).name
    try:
        result = subprocess.run(args, input=data, capture_output=True, timeout=180,
                                env={**os.environ, "LC_ALL": "C"})
    except (OSError, subprocess.TimeoutExpired):
        raise VerificationError(f"{name} could not run or timed out") from None
    require(result.returncode == 0, f"{name} verification command failed")
    return result.stdout


def apk_certificate(output: bytes) -> str:
    certs = set()
    for line in output.decode("utf-8", errors="replace").splitlines():
        if line.lower().startswith("source stamp"):
            continue
        if "certificate SHA-256 digest:" in line:
            match = SIGNER.fullmatch(line)
            require(match is not None, "apksigner reported an unknown or malformed certificate label")
            certs.add(match[1].lower())
    require(len(certs) == 1, "APK must have exactly one unique signing certificate")
    return certs.pop()


def aab_certificate(path: Path) -> str:
    pem = command(["keytool", "-printcert", "-rfc", "-jarfile", str(path)])
    blocks = re.findall(rb"-----BEGIN CERTIFICATE-----\s+[A-Za-z0-9+/=\s]+-----END CERTIFICATE-----", pem)
    require(len(blocks) == 1 and pem.count(b"-----BEGIN CERTIFICATE-----") == 1
            and pem.count(b"-----END CERTIFICATE-----") == 1,
            "AAB certificate output is missing or ambiguous (multiple certificates/chains are not accepted)")
    der = command(["openssl", "x509", "-outform", "DER"], blocks[0])
    require(bool(der), "openssl returned an empty AAB certificate")
    return hashlib.sha256(der).hexdigest()


def native_library() -> str:
    with (ROOT / "desktop/src-tauri/Cargo.toml").open("rb") as handle:
        name = tomllib.load(handle).get("lib", {}).get("name", "")
    require(isinstance(name, str) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name),
            "Cargo [lib] name is missing or invalid")
    return f"lib{name}.so"


def elf_check(handle, size: int, abi: str) -> dict:
    """Read only bounded ELF/program headers, never load an entire native library."""
    ident = handle.read(16)
    require(len(ident) == 16 and ident[:4] == b"\x7fELF" and ident[4] in (1, 2)
            and ident[5:7] == b"\x01\x01", "Invalid ELF identification")
    bits = ident[4]
    header_size, entry_size = (64, 56) if bits == 2 else (52, 32)
    raw = handle.read(header_size - 16)
    require(len(raw) == header_size - 16, "Truncated ELF header")
    header = struct.unpack("<HHIQQQIHHHHHH" if bits == 2 else "<HHIIIIIHHHHHH", raw)
    kind, machine, version, _, offset, _, _, ehsize, phsize, count, *_ = header
    require((bits, machine) == ABIS[abi] and kind == 3 and version == 1,
            "ELF type or architecture does not match its ABI")
    require(ehsize == header_size and phsize == entry_size and 0 < count <= 4096
            and header_size <= offset and offset + count * phsize <= min(size, 1024 * 1024),
            "Invalid or unbounded ELF program header table")
    handle.seek(offset)
    table = handle.read(count * phsize)
    require(len(table) == count * phsize, "Truncated ELF program headers")
    alignments = []
    for index in range(count):
        fields = struct.unpack_from("<IIQQQQQQ" if bits == 2 else "<IIIIIIII", table, index * phsize)
        if fields[0] != 1:  # PT_LOAD
            continue
        if bits == 2:
            _, _, start, address, _, filesz, memsz, alignment = fields
        else:
            _, start, address, _, filesz, memsz, _, alignment = fields
        require(filesz <= memsz and start + filesz <= size,
                "Invalid ELF load segment bounds")
        require(alignment <= 1 or (alignment & (alignment - 1) == 0
                                   and start % alignment == address % alignment),
                "Invalid ELF load segment alignment")
        if bits == 2:
            require(alignment >= PAGE_SIZE, "64-bit ELF PT_LOAD alignment is below 16384 bytes")
        alignments.append(alignment)
    require(bool(alignments), "ELF has no PT_LOAD segments")
    return {"bits": 64 if bits == 2 else 32, "load_segments": len(alignments),
            "minimum_load_alignment": min(alignments),
            "page_size_checked": PAGE_SIZE if bits == 2 else None}


def inspect_zip(path: Path, prefix: str, library: str) -> dict:
    expected = {f"{prefix}/{abi}/{library}" for abi in ABIS}
    manifest = "AndroidManifest.xml" if prefix == "lib" else "base/manifest/AndroidManifest.xml"
    with zipfile.ZipFile(path) as archive:
        names, libraries, has_manifest = set(), {}, False
        for entry in archive.infolist():
            name = entry.filename
            parts = (name[:-1] if name.endswith("/") else name).split("/")
            require(entry.orig_filename == name and "\\" not in name and ":" not in parts[0]
                    and not any(part in ("", ".", "..") for part in parts)
                    and not any(ord(char) < 32 or ord(char) == 127 for char in name),
                    "ZIP contains an unsafe path")
            key = name.rstrip("/")
            require(key not in names, "ZIP contains duplicate paths")
            names.add(key)
            require(stat.S_IFMT(entry.external_attr >> 16) in (0, stat.S_IFREG, stat.S_IFDIR),
                    "ZIP contains a symlink or special file")
            require(not entry.flag_bits & 1, "ZIP contains an encrypted entry")
            if name == manifest and not entry.is_dir() and stat.S_IFMT(entry.external_attr >> 16) != stat.S_IFDIR:
                has_manifest = True
            if not entry.is_dir() and (name.startswith(prefix + "/") or name.endswith(".so")):
                libraries[name] = entry
        require(has_manifest, "ZIP is missing the required Android manifest file")
        require(set(libraries) == expected, "Native ABI/library set does not match the expected three ABIs and Cargo library")
        checks = {}
        for name in sorted(libraries):
            with archive.open(libraries[name]) as handle:
                checks[name] = elf_check(handle, libraries[name].file_size, name.split("/")[-2])
        require(archive.testzip() is None, "ZIP CRC validation failed")
    return {"abis": sorted(ABIS), "elf": checks, "zip_safe": True}


def metadata(output: bytes, version: str, code: str) -> None:
    lines = output.decode("utf-8", errors="replace").splitlines()
    packages = [line for line in lines if line.startswith("package: ")]
    require(len(packages) == 1, "aapt2 did not report exactly one package")
    fields = re.findall(r"([A-Za-z][A-Za-z0-9]*)='([^']*)'", packages[0])
    values = dict(fields)
    require(len(fields) == len(values), "aapt2 reported duplicate package metadata")
    require(values.get("name") == "app.ymer.mobile", "APK package ID is not app.ymer.mobile")
    require(values.get("versionCode") == code, "APK version code does not match --version-code")
    require(values.get("versionName") == version, "APK version name does not match --version")
    require(not any(re.match(r"\s*application-debuggable(?:\s|:|$)", line) for line in lines),
            "APK is debuggable")


def aab_metadata(output: bytes, version: str, code: str) -> dict:
    try:
        manifest = ET.fromstring(output)
    except (ET.ParseError, ValueError, LookupError):
        raise VerificationError("AAB manifest XML is malformed") from None
    require(manifest.tag == "manifest", "AAB manifest root is not manifest")
    android = "{http://schemas.android.com/apk/res/android}"
    require(manifest.get("package") == "app.ymer.mobile", "AAB package ID is not app.ymer.mobile")
    require(manifest.get(android + "versionCode") == code, "AAB version code does not match --version-code")
    require(manifest.get(android + "versionName") == version, "AAB version name does not match --version")
    applications = list(manifest.iter("application"))
    require(len(applications) == 1 and manifest.find("application") is applications[0],
            "AAB manifest must contain exactly one application")
    require(applications[0].get(android + "debuggable") in (None, "false"),
            "AAB is debuggable or has an invalid debuggable value")
    return {"package_id": "app.ymer.mobile", "version": version, "version_code": int(code), "debuggable": False}


def aab_config(output: bytes) -> dict:
    try:
        config = json.loads(output)
    except (ValueError, UnicodeError):
        raise VerificationError("AAB bundle config JSON is malformed") from None
    require(isinstance(config, dict), "AAB bundle config must be a JSON object")
    optimizations = config.get("optimizations")
    require(isinstance(optimizations, dict), "AAB bundle config is missing optimizations")
    native = optimizations.get("uncompressNativeLibraries")
    require(isinstance(native, dict), "AAB bundle config is missing uncompressNativeLibraries")
    require(native.get("enabled") is True, "AAB bundle config must enable uncompressNativeLibraries")
    require(native.get("alignment") == "PAGE_ALIGNMENT_16K",
            "AAB bundle config native library alignment must be PAGE_ALIGNMENT_16K")
    return {"optimizations": {"uncompressNativeLibraries": {"enabled": True, "alignment": "PAGE_ALIGNMENT_16K"}}}


def fingerprint(path: Path) -> dict:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return {"sha256": digest.hexdigest(), "size": path.stat().st_size}


def verify(args: argparse.Namespace) -> dict:
    require(re.fullmatch(r"[0-9A-Za-z][0-9A-Za-z.+-]*", args.version) is not None,
            "Version must be a safe nonempty release filename component")
    require(re.fullmatch(r"[1-9][0-9]*", args.version_code) is not None,
            "Version code must be a positive decimal integer")
    expected = args.expected_cert_file.read_text(encoding="ascii").strip()
    require(re.fullmatch(r"[0-9a-f]{64}", expected) is not None,
            "Expected certificate file must contain one lowercase SHA-256 digest")
    paths = {"apk": args.apk.resolve(), "aab": args.aab.resolve()}
    require(paths["apk"] != paths["aab"] and all(p.is_file() for p in paths.values()),
            "APK and AAB must be distinct regular files")
    library = native_library()
    before = {kind: fingerprint(path) for kind, path in paths.items()}
    artifacts = {kind: inspect_zip(path, "lib" if kind == "apk" else "base/lib", library)
                 for kind, path in paths.items()}
    tools = args.build_tools.resolve()
    cert = apk_certificate(command([str(tools / "apksigner"), "verify", "--print-certs", str(paths["apk"])]))
    require(cert == expected, "APK signing certificate does not match the configured certificate")
    signed = command(["jarsigner", "-verify", str(paths["aab"])])
    require(b"jar verified." in signed.splitlines(), "jarsigner did not confirm a verified signed AAB")
    require(aab_certificate(paths["aab"]) == expected,
            "AAB signing certificate does not match the configured certificate")
    metadata(command([str(tools / "aapt2"), "dump", "badging", str(paths["apk"])]), args.version, args.version_code)
    bundletool = args.bundletool.resolve()
    artifacts["aab"].update(aab_metadata(
        command(["java", "-jar", str(bundletool), "dump", "manifest", "--bundle", str(paths["aab"])]),
        args.version, args.version_code))
    artifacts["aab"]["bundle_config"] = aab_config(
        command(["java", "-jar", str(bundletool), "dump", "config", "--bundle", str(paths["aab"])]))
    command([str(tools / "zipalign"), "-c", "-P", "16", "-v", "4", str(paths["apk"])])
    for kind, path in paths.items():
        require(fingerprint(path) == before[kind], "Package changed during verification")
        artifacts[kind].update(before[kind], filename=f"Ymer-Android-{args.version}.{kind}",
                               certificate_sha256=expected, signature_verified=True)
    artifacts["apk"].update(debuggable=False, zipalign_page_size=PAGE_SIZE)
    report = {"schema_version": 1, "package_id": "app.ymer.mobile", "version": args.version,
              "version_code": int(args.version_code), "native_library": library, "artifacts": artifacts}
    output = args.output_dir.resolve()
    targets = [output / artifacts[kind]["filename"] for kind in paths] + [output / "android-verification.json"]
    if args.signer_output:
        targets.append(args.signer_output.absolute())
    require(len({p.resolve() for p in targets}) == len(targets)
            and not any(p.is_symlink() or p.resolve() in {*paths.values(), args.expected_cert_file.resolve()}
                        for p in targets), "Output paths collide or would overwrite verification inputs")
    output.mkdir(parents=True, exist_ok=True)
    # Stage only after every check; publish neither package if a staged copy differs.
    with tempfile.TemporaryDirectory(prefix=".android-verified-", dir=output) as temp:
        stage = Path(temp)
        for kind, source in paths.items():
            target = stage / artifacts[kind]["filename"]
            shutil.copyfile(source, target)
            require(fingerprint(target) == before[kind], "Package changed while collecting verified copies")
        (stage / "android-verification.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        if args.signer_output:
            args.signer_output.write_text(expected + "\n", encoding="ascii")
        for target in targets[:3]:
            os.replace(stage / target.name, target)
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("apk", "aab", "build-tools", "bundletool", "expected-cert-file", "output-dir"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--version-code", required=True)
    parser.add_argument("--signer-output", type=Path, help="optional destination for the verified public certificate digest")
    args = parser.parse_args(argv)
    try:
        verify(args)
    except (ValueError, OSError, UnicodeError, zipfile.BadZipFile, RuntimeError, NotImplementedError) as error:
        # Tool errors and our validation messages are safe; filesystem/ZIP errors may contain paths.
        if isinstance(error, VerificationError):
            message = str(error)
        elif isinstance(error, zipfile.BadZipFile):
            message = "Android package ZIP is malformed or corrupt"
        else:
            message = "Could not read, verify, or collect Android packages"
        print(f"android-verification: {message}", file=sys.stderr)
        return 1
    print("android-verification: APK and AAB verified and collected")
    return 0


if __name__ == "__main__":
    sys.exit(main())
