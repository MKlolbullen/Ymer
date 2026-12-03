# Frontend dependency recovery — YM-01-04

## CI regression

PR #54 independently upgraded @tiptap/extension-list from 3.35.0 to 3.35.1. Main CI 47097607984 and PR #58 CI 47095814871 failed npm ci with ERESOLVE: the extension requires @tiptap/core and @tiptap/pm exactly 3.35.1, while starter-kit and its extensions require 3.35.0.

Restore the two frontend manifest/lockfile blobs from the first parent of the #54 merge (08d31ed246cf0cd37beef073cfbb9db3a3619f9f). No other frontend changes occurred between #54 and this baseline; the restored graph retains the prior cross-spawn fix and Vite and Node types updates. Dependabot groups future @tiptap/* version updates. A group is not proof of peer compatibility: require npm ci, typecheck, unit tests and production build before merging. Do not use --force or --legacy-peer-deps.

## Security baseline

Main audit run 47097607972 reports 16 affected package entries, including propagated meta-vulnerabilities, not 16 independent CVEs.

- Runtime drawing/diagram stack: Excalidraw, Mermaid conversion, Mermaid parser, Chevrotain and Langium. Direct advisory-bearing dependencies in the report include lodash-es (1115805, 1244542), nanoid (1109563, 1109564, 1138810, 1138811, 1139427, 1139455, 1153188, 1153189), and KaTeX (1241206). Verify exact affected ranges and compatible upstream fixes; preserve diagram rendering and IDs.
- Build/PWA chain: vite-plugin-pwa, workbox-build, glob (1250742) and minimatch (1244623, 1251034). Distinguish build-time exposure from browser runtime exposure; do not assume dev-only findings are harmless.
- No audit threshold changes or ignores. Assess production-only and full-graph reports independently. Do not force major upgrades, blindly override incompatible peer ranges, or remove functionality to get a green audit.

A separate targeted dependency-candidate investigation should query the actual registry advisory ranges and patched versions, exercise the unchanged editor and drawing behavior, and use npm's resolver to regenerate any new lock. This recovery PR does not claim remediation of those 16 entries or confirm exploitation. Historical secret findings remain out of scope and require private triage.

## Gate

All four CI jobs must pass for the new head; the security workflow may remain red for existing genuine or untriaged findings. Obtain independent review and merge, then verify main CI before starting YM-01-05. No Python, Rust or application implementation changes in this PR.
