"""Resolve public third-party image indexes; emit only allowlisted metadata."""
import json
import re
import subprocess
import sys

IMAGES = [
    "python:3.12-slim",
    "node:22-slim",
    "nginxinc/nginx-unprivileged:1.27-alpine",
    "ghcr.io/astral-sh/uv:0.13.12",
    "pgvector/pgvector:pg16",
    "redis:7-alpine",
    "pgsty/minio:RELEASE.2026-08-04T00-00-00Z",
    "caddy:2.10.2-alpine",
    "prom/prometheus:v3.5.0",
    "prom/alertmanager:v0.28.1",
    "grafana/grafana:12.1.1",
    "prom/node-exporter:v1.9.1",
    "prometheuscommunity/postgres-exporter:v0.17.1"
]

def inspect(ref, raw=False):
    args = ["docker", "buildx", "imagetools", "inspect"]
    if raw:
        args.append("--raw")
    return subprocess.run([*args, ref], check=True, capture_output=True, timeout=90).stdout

def main():
    failed = False
    for image in IMAGES:
        try:
            result = inspect(image).decode("utf-8")
            match = re.search(r"^Digest:\s+(sha256:[0-9a-f]{64})\s*$", result, re.M)
            if not match:
                raise ValueError("missing index digest")
            digest = match.group(1)
            raw = json.loads(inspect(image + "@" + digest, raw=True))
            platforms = sorted({
                p["platform"]["architecture"] for p in raw.get("manifests", [])
                if p.get("platform", {}).get("os") == "linux"
                and p["platform"].get("architecture") in ("amd64", "arm64")
            })
            if set(platforms) != {"amd64", "arm64"}:
                raise ValueError("missing required Linux platform")
            print("IMAGE_PIN", image, digest, ",".join(platforms), flush=True)
        except (ValueError, KeyError, OSError, subprocess.SubprocessError):
            print("IMAGE_RESOLUTION_FAILED", image, flush=True)
            failed = True
    return int(failed)

if __name__ == "__main__":
    sys.exit(main())
