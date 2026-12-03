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

## Container pins

Registry index evidence: [run 47087894991](https://github.com/MKlolbullen/Ymer/actions/runs/47087894991), job 144188761416. Each tag was resolved to its top-level manifest index and fetched by digest; all 13 indexes contain linux/amd64 and linux/arm64. The temporary evidence workflow has been removed. The checked-in resolver can be run locally for a reviewed refresh.

| Original tag | Verified index digest |
|---|---|
| `python:3.12-slim` | `sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016` |
| `node:22-slim` | `sha256:be979e5523c76fa4d5ca4ebd3099078f220aa47ec39c48ad5b5df9314debd6eb` |
| `nginxinc/nginx-unprivileged:1.27-alpine` | `sha256:65e3e85dbaed8ba248841d9d58a899b6197106c23cb0ff1a132b7bfe0547e4c0` |
| `ghcr.io/astral-sh/uv:0.13.12` | `sha256:9a080616fc96583cc7014041433121eec66b0e00d255a25b4d9ba81397716fbb` |
| `pgvector/pgvector:pg16` | `sha256:484e838076e04939d27d3e176e91c86eea96236126023be8d3059761122e579f` |
| `redis:7-alpine` | `sha256:7f7d30b7fdd09467bac58198a1f166dd69789d348d4fe859cccb20e0cf287fbe` |
| `pgsty/minio:RELEASE.2026-08-04T00-00-00Z` | `sha256:b6bfe7239bfc83fb90d31612d9704d86039dd714f7904b3f1ad68f211e602372` |
| `caddy:2.10.2-alpine` | `sha256:4c6e91c6ed0e2fa03efd5b44747b625fec79bc9cd06ac5235a779726618e530d` |
| `prom/prometheus:v3.5.0` | `sha256:63805ebb8d2b3920190daf1cb14a60871b16fd38bed42b857a3182bc621f4996` |
| `prom/alertmanager:v0.28.1` | `sha256:27c475db5fb156cab31d5c18a4251ac7ed567746a2483ff264516437a39b15ba` |
| `grafana/grafana:12.1.1` | `sha256:a1701c2180249361737a99a01bc770db39381640e4d631825d38ff4535efa47d` |
| `prom/node-exporter:v1.9.1` | `sha256:d00a542e409ee618a4edc67da14dd48c5da66726bbd5537ab2af9c1dfc442c8a` |
| `prometheuscommunity/postgres-exporter:v0.17.1` | `sha256:38606faa38c54787525fb0ff2fd6b41b4cfb75d455c1df294927c5f611699b17` |

Pinned defaults cover CI service containers, Dockerfiles (including Factory stacks), local Compose, release bundle Compose, the example environment and Prometheus smoke commands. Explicit operator overrides and Ymer's own release-image references retain their existing semantics; Ymer-produced image digests belong to release provenance (YM-01-05). These pins do not pin apt repositories, downloaded tools, runner images or all transitive toolchain downloads. Verify Docker Compose expansion, multi-platform release builds, Factory stack builds and smoke tests before merge. Review digest refreshes with Dependabot or explicit update PRs.

## Merge dependency
PR #56 independently fixes release coverage and Python 3.10 version-only invocation. Reconcile workflow edits before merging if that PR lands first. Frontend and historical secret findings are intentionally not suppressed.
