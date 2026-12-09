#!/usr/bin/env python3
"""Build, verify and promote digest-bound release evidence."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
from pathlib import Path
from urllib.parse import quote

COMPONENTS = ("api", "collab", "web")
ARCHES = ("amd64", "arm64")
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
SHA = re.compile(r"[0-9a-f]{40}")
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+ -]{0,254}")
REQUIRED = {"dist-core", "dist-server", "dist-windows", "dist-android",
            "dist-desktop-Windows", "dist-desktop-Linux"}
RESERVED = {"SHA256SUMS", "release-manifest.json", "image-digests.json", "source.spdx.json"}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def write_json(path, value):
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def validate_sbom(path):
    data = read_json(path)
    require(data.get("spdxVersion", "").startswith("SPDX-2."), "invalid SPDX version")
    require(data.get("SPDXID") == "SPDXRef-DOCUMENT", "invalid SPDX document identifier")
    require(isinstance(data.get("packages"), list) and data["packages"], "empty SBOM")
    require(path.stat().st_size <= 16 * 1024 * 1024, "SBOM exceeds attestation size limit")
    return len(data["packages"])


def scan(syft, source, output):
    # Only the checksum-verified runner-local binary installed by install-syft.sh.
    binary = Path(os.environ["RUNNER_TEMP"]) / "syft-bin" / "syft"
    require(Path(syft) == binary and binary.is_file() and not binary.is_symlink(),
            "unexpected Syft executable")
    require(output.name.endswith(".spdx.json"), "invalid SBOM output")
    require(source.startswith(("dir:", "registry:")), "unexpected Syft source type")
    # An argv list with shell=False keeps source/output values out of shell syntax.
    subprocess.run([str(binary), "scan", source, "-o", f"spdx-json={output}"],
                   check=True, timeout=900, shell=False)
    print(f"SBOM {output.name}: {validate_sbom(output)} packages")


def platforms(index):
    require(isinstance(index.get("manifests"), list), "expected an OCI index")
    result = {}
    for item in index["manifests"]:
        platform = item.get("platform", {})
        arch = platform.get("architecture")
        if platform.get("os") != "linux" or arch not in ARCHES:
            continue
        require(arch not in result, "duplicate platform descriptor")
        digest = item.get("digest", "")
        require(DIGEST.fullmatch(digest), "invalid platform digest")
        result[arch] = digest
    require(set(result) == set(ARCHES), "missing required image architecture")
    return result


def metadata():
    source = os.environ["SOURCE_SHA"]
    require(SHA.fullmatch(source), "invalid source SHA")
    require(source == os.environ["GITHUB_SHA"], "source differs from workflow commit")
    return {
        "source_sha": source, "version": os.environ["VERSION"],
        "run_id": os.environ["GITHUB_RUN_ID"],
        "run_attempt": os.environ["GITHUB_RUN_ATTEMPT"],
    }


def image(args):
    record = metadata()
    name = "ghcr.io/" + os.environ["GITHUB_REPOSITORY_OWNER"].lower() + "/ymer-" + args.component
    require(args.name == name and DIGEST.fullmatch(args.digest), "invalid image identity")
    args.output.mkdir()
    raw = subprocess.check_output(
        ["docker", "buildx", "imagetools", "inspect", "--raw", f"{name}@{args.digest}"],
        timeout=120,
    )
    record.update(name=name, digest=args.digest, platforms={})
    for arch, digest in sorted(platforms(json.loads(raw)).items()):
        path = args.output / f"image-{args.component}-{arch}.spdx.json"
        scan(args.syft, f"registry:{name}@{digest}", path)
        record["platforms"][arch] = {"digest": digest, "sbom": path.name, "sha256": sha256(path)}
    write_json(args.output / "record.json", record)
    print(f"Recorded {args.component} index {args.digest} and both platform SBOMs")


def flat_files(directory):
    require(directory.is_dir() and not directory.is_symlink(), "invalid artifact directory")
    entries = sorted(directory.iterdir())
    require(entries, "empty artifact group")
    for path in entries:
        require(path.is_file() and not path.is_symlink() and NAME.fullmatch(path.name),
                "unexpected artifact path")
    return entries


def copy_unique(source, destination):
    require(not destination.exists(), f"duplicate artifact name: {destination.name}")
    shutil.copyfile(source, destination)


def collect_files(incoming, dist):
    groups = sorted(incoming.glob("dist-*"))
    require(REQUIRED <= {g.name for g in groups}, "missing mandatory artifact groups")
    for group in groups:
        for path in flat_files(group):
            require(path.name not in RESERVED and not path.name.startswith("image-"),
                    "reserved release filename")
            copy_unique(path, dist / path.name)
    return [g.name for g in groups]


def collect_images(incoming, dist, meta, release):
    records = {}
    groups = sorted(incoming.glob("image-evidence-*"))
    if not release:
        require(not groups, "unexpected published image evidence in PR")
        return {"status": "not-published", "images": {}}
    require({g.name for g in groups} == {"image-evidence-" + c for c in COMPONENTS},
            "missing or unexpected published image groups")
    prefix = "ghcr.io/" + os.environ["GITHUB_REPOSITORY_OWNER"].lower() + "/ymer-"
    for component in COMPONENTS:
        group = incoming / f"image-evidence-{component}"
        expected = {"record.json"} | {f"image-{component}-{arch}.spdx.json" for arch in ARCHES}
        require({p.name for p in flat_files(group)} == expected, "image evidence file mismatch")
        record = read_json(group / "record.json")
        require(all(record.get(k) == v for k, v in meta.items()), "image evidence identity mismatch")
        require(record.get("name") == prefix + component and DIGEST.fullmatch(record.get("digest", "")),
                "invalid published image identity")
        require(set(record["platforms"]) == set(ARCHES), "missing image platforms")
        for arch in ARCHES:
            info = record["platforms"][arch]
            name = f"image-{component}-{arch}.spdx.json"
            require(info["sbom"] == name and DIGEST.fullmatch(info["digest"]), "invalid SBOM subject")
            path = group / name
            validate_sbom(path)
            require(sha256(path) == info["sha256"], "SBOM digest mismatch")
            copy_unique(path, dist / name)
        records[component] = record
    return {"status": "published", "images": records}


def checksum_lines(dist):
    return "".join(f"{sha256(p)}  {p.name}\n" for p in flat_files(dist) if p.name != "SHA256SUMS")


def validate_desktop_evidence(dist, version):
    """A green build must actually deliver each required Windows/Linux format."""
    require(isinstance(version, str) and re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+(?:-(?:alpha|beta|rc)\.[0-9]+)?", version),
            "invalid desktop release version")
    version = re.escape(version)
    patterns = {
        "Windows server setup": rf"Ymer-Setup-{version}\.exe",
        "Windows desktop setup": rf"Ymer-Desktop-{version}_x64-setup\.exe",
        "Windows desktop MSI": rf"Ymer-Desktop-{version}_x64_[A-Za-z0-9-]+\.msi",
        "Linux desktop DEB": rf"Ymer-Desktop-{version}_amd64\.deb",
        "Linux desktop AppImage": rf"Ymer-Desktop-{version}_amd64\.AppImage",
        "Linux desktop RPM": rf"Ymer-Desktop-{version}-[0-9]+\.x86_64\.rpm",
    }
    files = flat_files(dist)
    for label, pattern in patterns.items():
        matching = [path for path in files if re.fullmatch(pattern, path.name)]
        require(len(matching) == 1 and matching[0].stat().st_size > 0,
                f"missing, empty or ambiguous {label} release package")


def validate_android_evidence(dist, version):
    """Bind the package verifier's public results to both actual release files."""
    report_path = dist / "android-verification.json"
    require(report_path.is_file() and report_path.stat().st_size <= 1024 * 1024,
            "missing or oversized Android verification report")
    report = read_json(report_path)
    require(report.get("schema_version") == 1 and report.get("version") == version
            and report.get("package_id") == "app.ymer.mobile"
            and type(report.get("version_code")) is int and report["version_code"] > 0
            and report.get("native_library") == "libymer_desktop_lib.so",
            "Android verification identity mismatch")
    artifacts = report.get("artifacts", {})
    require(isinstance(artifacts, dict) and set(artifacts) == {"apk", "aab"},
            "Android verification must describe APK and AAB")
    certificates = set()
    for kind in ("apk", "aab"):
        record = artifacts[kind]
        name = f"Ymer-Android-{version}.{kind}"
        require(NAME.fullmatch(name) and isinstance(record, dict) and record.get("filename") == name,
                "Android package filename mismatch")
        path = dist / name
        require(path.is_file() and not path.is_symlink() and path.stat().st_size > 0,
                "missing Android release package")
        require(record.get("sha256") == sha256(path) and record.get("size") == path.stat().st_size,
                "Android verification package hash/size mismatch")
        cert = record.get("certificate_sha256", "")
        require(isinstance(cert, str) and re.fullmatch(r"[0-9a-f]{64}", cert)
                and record.get("signature_verified") is True
                and record.get("abis") == ["arm64-v8a", "armeabi-v7a", "x86_64"],
                "Android certificate/signature/ABI evidence is incomplete")
        certificates.add(cert)
    require(len(certificates) == 1, "Android package signing certificates differ")
    require(artifacts["apk"].get("debuggable") is False
            and artifacts["apk"].get("zipalign_page_size") == 16384,
            "Android APK alignment/debuggable evidence is incomplete")
    aab = artifacts["aab"]
    require(aab.get("package_id") == report["package_id"] and aab.get("version") == version
            and aab.get("version_code") == report["version_code"] and aab.get("debuggable") is False
            and aab.get("bundle_config") == {"optimizations": {"uncompressNativeLibraries": {
                "enabled": True, "alignment": "PAGE_ALIGNMENT_16K"}}},
            "Android AAB manifest/alignment evidence is incomplete")


def collect(args):
    meta = metadata()
    release_tag = os.environ.get("RELEASE_TAG", "")
    require((os.environ["IS_RELEASE"] == "true") == bool(release_tag), "release flag mismatch")
    args.output.mkdir()
    dist = args.output / "dist"
    dist.mkdir()
    groups = collect_files(args.input, dist)
    validate_android_evidence(dist, meta["version"])
    validate_desktop_evidence(dist, meta["version"])
    source = dist / f"ymer-{meta['version']}-source.tar.gz"
    require(source.is_file(), "missing source archive")
    with tempfile.TemporaryDirectory() as temp:
        with tarfile.open(source, "r:gz") as archive:
            archive.extractall(temp, filter="data")
        scan(args.syft, f"dir:{temp}", dist / "source.spdx.json")
    images = collect_images(args.input, dist, meta, bool(release_tag))
    write_json(dist / "image-digests.json", images)
    records = [{"name": p.name, "sha256": sha256(p), "size": p.stat().st_size}
               for p in flat_files(dist)]
    write_json(dist / "release-manifest.json", {
        "schema_version": 1, **meta, "release_tag": release_tag,
        "artifact_groups": groups, "artifacts": records, "image_status": images["status"],
        "source_sbom_scope": "source archive dependencies, not compiled binary inventory",
    })
    (dist / "SHA256SUMS").write_text(checksum_lines(dist), encoding="utf-8")
    print(f"Assembled {len(records)} release assets; image evidence: {images['status']}")


def evidence_attempt(actual, current):
    """Allow immutable evidence from an earlier attempt of this same run."""
    require(isinstance(actual, str) and actual.isascii() and actual.isdecimal()
            and isinstance(current, str) and current.isascii() and current.isdecimal()
            and 1 <= int(actual) <= int(current), "invalid evidence run attempt")


def verify(output, expected=None, expected_tag=None, *, allow_earlier_attempt=False):
    """Check all asset bytes; optionally bind to the caller's trusted workflow identity."""
    dist = output / "dist"
    files = {p.name for p in flat_files(dist)}
    manifest = read_json(dist / "release-manifest.json")
    require(manifest.get("schema_version") == 1, "unsupported manifest schema")
    if expected is not None:
        if allow_earlier_attempt:
            evidence_attempt(manifest.get("run_attempt"), expected["run_attempt"])
            expected = {**expected, "run_attempt": manifest["run_attempt"]}
        require(all(manifest.get(k) == v for k, v in expected.items()),
                "release evidence identity mismatch")
        require(manifest.get("release_tag") == expected_tag, "release tag mismatch")
    records = manifest["artifacts"]
    require(isinstance(records, list) and records, "empty asset inventory")
    for record in records:
        require(isinstance(record, dict)
                and isinstance(record.get("name"), str)
                and NAME.fullmatch(record["name"])
                and record["name"] not in {"release-manifest.json", "SHA256SUMS"}
                and type(record.get("size")) is int and record["size"] >= 0
                and isinstance(record.get("sha256"), str)
                and re.fullmatch(r"[0-9a-f]{64}", record["sha256"]),
                "invalid manifest asset record")
    names = {p["name"] for p in records}
    require(len(names) == len(records), "duplicate manifest asset")
    require(files == names | {"release-manifest.json", "SHA256SUMS"}, "asset set mismatch")
    for record in records:
        path = dist / record["name"]
        require(path.stat().st_size == record["size"] and sha256(path) == record["sha256"],
                "asset integrity failure")
    validate_android_evidence(dist, manifest.get("version"))
    validate_desktop_evidence(dist, manifest.get("version"))
    require((dist / "SHA256SUMS").read_text(encoding="utf-8") == checksum_lines(dist),
            "checksum inventory mismatch")
    validate_sbom(dist / "source.spdx.json")
    if expected is not None:
        source = f"ymer-{expected['version']}-source.tar.gz"
        require({source, "source.spdx.json", "image-digests.json"} <= names,
                "missing required evidence assets")
        groups = manifest.get("artifact_groups", [])
        require(isinstance(groups, list) and REQUIRED <= set(groups),
                "missing mandatory artifact groups")
        images = read_json(dist / "image-digests.json")
        status = "published" if expected_tag else "not-published"
        require(images.get("status") == manifest.get("image_status") == status,
                "image status mismatch")
        if expected_tag:
            require(set(images["images"]) == set(COMPONENTS), "image subject set mismatch")
            prefix = "ghcr.io/" + os.environ["GITHUB_REPOSITORY_OWNER"].lower() + "/ymer-"
            for component, image_record in images["images"].items():
                require(all(image_record.get(k) == v for k, v in expected.items()),
                        "image evidence identity mismatch")
                require(image_record.get("name") == prefix + component
                        and DIGEST.fullmatch(image_record.get("digest", "")),
                        "invalid published image identity")
                require(set(image_record["platforms"]) == set(ARCHES), "missing image platforms")
                for arch, info in image_record["platforms"].items():
                    name = f"image-{component}-{arch}.spdx.json"
                    require(info.get("sbom") == name and name in names
                            and DIGEST.fullmatch(info.get("digest", "")), "invalid SBOM subject")
                    validate_sbom(dist / name)
                    require(sha256(dist / name) == info.get("sha256"), "SBOM digest mismatch")
        else:
            require(images.get("images") == {}, "unexpected published image evidence in PR")
            require(not any(name.startswith("image-") and name.endswith(".spdx.json") for name in names),
                    "unexpected image SBOM in PR")
    print("Release evidence verification passed")


def github_release_request(endpoint):
    """Read an exact REST endpoint; never classify stderr text as an HTTP 404."""
    try:
        response = subprocess.run(
            ["gh", "api", "--hostname", "github.com", "--method", "GET", "--include",
             "--header", "Accept: application/vnd.github+json",
             "--header", "X-GitHub-Api-Version: 2022-11-28", endpoint],
            check=False, capture_output=True, text=True, timeout=60, shell=False,
        )
    except (OSError, subprocess.TimeoutExpired, UnicodeError) as error:
        raise ValueError("could not verify GitHub release state") from error
    headers, separator, body = response.stdout.replace("\r\n", "\n").partition("\n\n")
    status = re.fullmatch(r"HTTP/[0-9]+(?:\.[0-9]+)? ([0-9]{3})(?: [^\n]*)?",
                          headers.split("\n", 1)[0])
    require(separator and status, "invalid GitHub API HTTP response")
    code = int(status[1])
    require((code == 200 and response.returncode == 0)
            or (code == 404 and response.returncode == 1),
            f"GitHub API request failed (HTTP {code}, exit {response.returncode})")
    try:
        data = json.loads(body)
    except (ValueError, TypeError) as error:
        raise ValueError("invalid GitHub API JSON response") from error
    return code, data


def guard_release(repository, tag):
    """Allow writes only to a missing release or a positively identified draft."""
    require(isinstance(repository, str)
            and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9][A-Za-z0-9_.-]*",
                             repository), "invalid GitHub repository")
    require(isinstance(tag, str) and tag, "release guard requires a tag")
    # Do not permit anonymous fallback (including on public repositories). CI tokens
    # can check published releases with contents:read; draft visibility may require
    # contents:write. No user-only /user probe is used for Actions installation tokens.
    require(os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN"),
            "release guard requires GH_TOKEN or GITHUB_TOKEN")
    endpoint = f"repos/{repository}/releases"
    code, release = github_release_request(f"{endpoint}/tags/{quote(tag, safe='')}")
    if code == 404:
        require(isinstance(release, dict) and release.get("message") == "Not Found"
                and release.get("status", "404") == "404", "invalid release-not-found response")
        # GitHub can hide inaccessible resources behind 404. Confirm authenticated
        # release-list access too. The exact-tag endpoint only promises published
        # releases, so search draft listings as gh release view does. Bound the scan
        # and fail closed instead of assuming absence if the bound is exhausted.
        for page in range(1, 101):
            access_code, releases = github_release_request(f"{endpoint}?per_page=100&page={page}")
            require(access_code == 200 and isinstance(releases, list),
                    "could not confirm authenticated release access")
            require(all(isinstance(item, dict) and isinstance(item.get("tag_name"), str)
                        and type(item.get("draft")) is bool for item in releases),
                    "invalid GitHub release listing")
            matches = [item for item in releases if item["tag_name"] == tag]
            if matches:
                require(all(item["draft"] for item in matches),
                        f"published release {tag} is immutable; refusing release writes")
                return "draft"
            if len(releases) < 100:
                return "missing"
        raise ValueError("could not establish release absence within 100 pages")
    # REST calls the field 'draft'; gh release view calls the same field 'isDraft'.
    require(isinstance(release, dict) and release.get("tag_name") == tag
            and type(release.get("draft")) is bool, "invalid GitHub release identity or draft state")
    require(release["draft"], f"published release {tag} is immutable; refusing release writes")
    return "draft"


def promote(output):
    tag = os.environ["RELEASE_TAG"]
    require(os.environ["IS_RELEASE"] == "true" and tag, "promotion requires a release")
    prerelease = os.environ["PRERELEASE"]
    require(prerelease in {"true", "false"}, "invalid prerelease flag")
    meta = metadata()
    verify(output, meta, tag, allow_earlier_attempt=True)
    guard_release(os.environ["GITHUB_REPOSITORY"], tag)
    images = read_json(output / "dist" / "image-digests.json")["images"]
    tags = [meta["version"]]
    if prerelease == "false":
        tags.append("latest")
    for component in COMPONENTS:
        image_record = images[component]
        name, digest = image_record["name"], image_record["digest"]
        refs = [f"{name}:{tag}" for tag in tags]
        command = ["docker", "buildx", "imagetools", "create", "--prefer-index=false"]
        for ref in refs:
            command.extend(["--tag", ref])
        subprocess.run([*command, f"{name}@{digest}"], check=True, timeout=300)
        for ref in refs:
            raw = subprocess.check_output(
                ["docker", "buildx", "imagetools", "inspect", "--raw", ref],
                timeout=120,
            )
            require("sha256:" + hashlib.sha256(raw).hexdigest() == digest,
                    f"promoted image digest mismatch: {ref}")
        print(f"Promoted {component} index {digest}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    im = sub.add_parser("image")
    im.add_argument("--name", required=True)
    im.add_argument("--digest", required=True)
    im.add_argument("--component", choices=COMPONENTS, required=True)
    im.add_argument("--output", type=Path, required=True)
    im.add_argument("--syft", required=True)
    co = sub.add_parser("collect")
    co.add_argument("--input", type=Path, required=True)
    co.add_argument("--output", type=Path, required=True)
    co.add_argument("--syft", required=True)
    ve = sub.add_parser("verify")
    ve.add_argument("--output", type=Path, required=True)
    ve.add_argument("--current-run", action="store_true",
                    help="also require the current CI source, version, run and release tag")
    ve.add_argument("--allow-earlier-attempt", action="store_true",
                    help="downstream only: reuse complete evidence from this same run")
    pr = sub.add_parser("promote")
    pr.add_argument("--output", type=Path, required=True)
    gu = sub.add_parser("guard-release", help="refuse writes to an existing published release")
    gu.add_argument("--repo", required=True)
    gu.add_argument("--tag", required=True)
    args = parser.parse_args()
    if args.command == "image":
        image(args)
    elif args.command == "collect":
        collect(args)
    elif args.command == "promote":
        promote(args.output)
    elif args.command == "guard-release":
        print(guard_release(args.repo, args.tag))
    else:
        if args.current_run:
            tag = os.environ.get("RELEASE_TAG", "")
            require((os.environ["IS_RELEASE"] == "true") == bool(tag), "release flag mismatch")
            verify(args.output, metadata(), tag, allow_earlier_attempt=args.allow_earlier_attempt)
        else:
            require(not args.allow_earlier_attempt, "--allow-earlier-attempt requires --current-run")
            verify(args.output)


if __name__ == "__main__":
    main()
