# YM-01-04C — Immutable references

## Action pins
All mutable third-party GitHub Actions references in CI and release were resolved through the upstream GitHub commit endpoint before replacement. Existing supply-chain action pins are unchanged. Rust action is pinned and its toolchain explicitly set to 1.100.1, the compiler observed in main CI run 47085720285. Preserve check names and release semantics.

| Original reference | Upstream commit |
|---|---|
| actions/checkout@v7 | 3d3c42e5aac5ba805825da76410c181273ba90b1 |
| actions/upload-artifact@v7 | cf430e030ddbb5b0abf93d22962f4752f3646cd9 |
| actions/setup-node@v7 | 8fccf151e3ba8038c300f83b40c8fd1e94f9c5ce |
| dtolnay/rust-toolchain@stable | 39008827e6b4319a349e9a42dfc90579dd25f1ca |
| actions/setup-python@v7 | 6d4fd22b20465ccc0f7354476588e8df7c9ca0e0 |
| docker/setup-qemu-action@v4 | 99012661954931238ded8c8b007157a8430204e1 |
| docker/setup-buildx-action@v4 | f87e5991a6d7451dcb8d9637bfbc97413f497069 |
| docker/login-action@v4 | 8aa5831fb8d48d8f76594c7ddde61ae58019f550 |
| docker/build-push-action@v7 | c3c9e263c25d99ce0380d002d59b67737d91b0dc |
| actions/download-artifact@v8 | 9000827ccba6bdab643e8b6fd33ac0654aef8333 |
| Swatinem/rust-cache@v2 | d1527c8f67ef9af357290475d4af4b0fab8f12e0 |
| actions/setup-java@v6 | d1374f8ac74474200d16ef8ecee22c7ae7a51880 |
| gradle/actions/setup-gradle@v6 | 8da46b539cd8fe6ab27ca75128919a18d757604c |

## Container candidates
The temporary evidence workflow uses the GitHub-hosted Docker CLI to obtain registry-reported top-level image index digests, then fetches each index by immutable digest and checks the Linux amd64 and arm64 descriptors. No registry credentials, image execution, pushes or production deployment. Only public image references and digests are printed. Do not substitute a single-platform manifest digest. Do not merge this PR with the temporary workflow still present; apply the verified digests first and remove the temporary workflow.

Inventory: `python:3.12-slim`, `node:22-slim`, `nginxinc/nginx-unprivileged:1.27-alpine`, `ghcr.io/astral-sh/uv:0.13.12`, `pgvector/pgvector:pg16`, `redis:7-alpine`, `pgsty/minio:RELEASE.2026-08-04T00-00-00Z`, `caddy:2.10.2-alpine`, `prom/prometheus:v3.5.0`, `prom/alertmanager:v0.28.1`, `grafana/grafana:12.1.1`, `prom/node-exporter:v1.9.1`, `prometheuscommunity/postgres-exporter:v0.17.1`.

Pin defaults in CI service containers, Dockerfiles (including Factory stacks), local Compose, release bundle Compose and Prometheus smoke commands. Keep explicit operator override semantics and Ymer's own release-image references intact; Ymer-produced image digests belong to release provenance (YM-01-05). Pinning third-party images does not pin apt repositories, downloaded tools, runner images or all transitive toolchain downloads. Verify Docker Compose expansion, multi-platform release builds, Factory stack builds and smoke tests. Review digest refreshes with Dependabot or explicit update PRs.

## Merge dependency
PR #56 independently fixes release coverage and Python 3.10 version-only invocation. Reconcile workflow edits before merging if that PR lands first. Frontend and historical secret findings are intentionally not suppressed.
