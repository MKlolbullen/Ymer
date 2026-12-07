# Roadmap and current status

## Current status

The repository's `VERSION` file is `0.1.0`. As of 6 December 2026, the latest 1.0 release-candidate checklist says **verification in progress; not a release approval**. It requires exact-candidate CI and supply-chain evidence, staging deployment, backup/restore drills and real human acceptance on browsers/devices before a release decision. A passing build alone is not release approval.

The repository README marks the major foundation, collaboration, database, visual, AI, Factory, template/import, mobile/offline and packaging phases as implemented. Its **Phase 5: Polish** is in release acceptance. The changelog lists the Customer portal as **Unreleased**. Check current release notes before assuming a feature in the main branch is available in an installed release.

### Immediate release work documented by the project

- Complete the 1.0 release-candidate acceptance checklist on the exact candidate SHA.
- Resolve or triage the historical secret-scanning check noted in the checklist; keep the issue explicitly pending until accepted evidence is recorded.
- Complete staging and restore validation, plus browser/device acceptance and signing/release requirements.
- Do not tag or publish 1.0 until the mandatory release gates and approval are complete.

See the [release-candidate checklist](https://github.com/MKlolbullen/Ymer/blob/main/docs/engineering/release-candidate.md) for gates and current evidence. It is the authoritative status document.

## Longer-term candidate direction

The repository includes `ROADMAP/Ymer-Complete-Roadmap.zip`, a proposed engineering plan whose stated baseline is commit `5ef2c86` (the current repository has moved on). Treat this as candidate direction, not a current implementation report, approved schedule or delivery commitment. Reconcile each item against current code and release priorities before planning work.

The proposed sequence is:

1. **Engineering foundations:** stronger continuous integration, supply-chain and provenance controls, and evaluation baselines.
2. **Durable Factory execution:** persistent run state, worker leases, checkpointing/retry, cancellation, budgets, sandbox boundaries and durable events.
3. **Universal agent runtime:** a provider/driver interface, a second execution provider, model capabilities/configuration and clearer usage accounting.
4. **Stack Pack SDK:** manifests, registry/resolution, conformance tests and support for additional languages.
5. **Product portability:** reproducible environments, repository import/ownership, artifact storage, incremental upgrades and handoff bundles.
6. **Skills, plugins and MCP:** reusable skill packaging, read-only MCP first, governed write tools and connector policy.
7. **Multi-agent orchestration:** dependency graphs, isolated attempts, scheduling, integration gates, review roles and recovery.
8. **Architecture and product design:** canonical engineering graph, architecture-as-code, contracts, design intake and change impact.
9. **Quality intelligence:** independent evaluation corpus, provider comparisons, traceability, observability and routing experiments.
10. **Commercial infrastructure:** tenant boundaries, secret management, API/webhooks, deployment adapters and customer lifecycle.
11. **Advanced capabilities:** drift detection, signed pack ecosystem, architecture alternatives, production feedback, policy packs and selective infrastructure optimization.

The archive explicitly recommends using acceptance gates rather than calendar promises and calls its effort estimates planning ranges, not deadlines. Some later tracks depend on earlier gates.

## How roadmap status is represented

- **Implemented** means the README says the phase is complete; it does not by itself prove a feature is in every release or has passed 1.0 acceptance.
- **Unreleased** means documented in the changelog but not represented as a published release feature.
- **Proposed** means it appears in the archived longer-term plan and has not been confirmed as implemented in current code.
- **Verification in progress** means required release evidence is still being collected; it is not a release approval.

Sources: [README roadmap](https://github.com/MKlolbullen/Ymer#roadmap), [changelog](https://github.com/MKlolbullen/Ymer/blob/main/CHANGELOG.md), [1.0 release checklist](https://github.com/MKlolbullen/Ymer/blob/main/docs/engineering/release-candidate.md) and [roadmap archive](https://github.com/MKlolbullen/Ymer/tree/main/ROADMAP).
