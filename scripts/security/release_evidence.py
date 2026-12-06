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

COMPONENTS = ("api", "collab", "web")
ARCHES = ("amd64", "arm64")
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
SHA = re.compile(r"[0-9a-f]{40}")
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+ -]{0,254}")
REQUIRED = {"dist-core", "dist-server", "dist-windows", "dist-android"}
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


def collect(args):
    meta = metadata()
    release_tag = os.environ.get("RELEASE_TAG", "")
    require((os.environ["IS_RELEASE"] == "true") == bool(release_tag), "release flag mismatch")
    args.output.mkdir()
    dist = args.output / "dist"
    dist.mkdir()
    groups = collect_files(args.input, dist)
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


def promote(output):
    tag = os.environ["RELEASE_TAG"]
    require(os.environ["IS_RELEASE"] == "true" and tag, "promotion requires a release")
    prerelease = os.environ["PRERELEASE"]
    require(prerelease in {"true", "false"}, "invalid prerelease flag")
    meta = metadata()
    verify(output, meta, tag, allow_earlier_attempt=True)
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
    args = parser.parse_args()
    if args.command == "image":
        image(args)
    elif args.command == "collect":
        collect(args)
    elif args.command == "promote":
        promote(args.output)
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
