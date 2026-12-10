# Next product wave

Sequence: LA-01 Local AI; LS-01 agent workspace proposals; LS-02 lineage and
SM-01 page-scoped memory; CB-01 composable built-in blocks; CB-02 sandboxed
release embeds. Product polish (PP) and 1.0 acceptance are separate gates; a feature PR is
not evidence of a released 1.0.

## LA-01 Local AI

Reuse the server catalog, existing ChatProvider/Embedder protocols, account
settings and Factory model pins. Administrator-owned endpoint URLs and keys
prevent arbitrary authenticated requests from turning into server-network probes.
Accounts choose named entries. Use OpenAI-compatible Ollama/vLLM APIs, real
synthetic probe results, explicit failures, and server-wide embedding choice.
No per-account vector spaces, arbitrary endpoint creation, or native Ollama
protocol support in this increment. A future endpoint management UI must use an
installation-admin permission distinct from workspace ownership.

## LS-01 Agent proposal foundation

Add workspace-scoped proposal records with typed payload, initiating user,
optional verified Factory run, status, timestamps, revision and review note.
Start with document creation and content updates; then typed database creation,
row changes, mind maps and links. Review transactions lock proposal rows and
check both initiating actor and reviewer permissions against current objects,
including parent scope. Use the existing page/document/database services rather
than raw writes. Reject stale content updates based on a state/version digest;
never overwrite live Yjs edits silently. Accept/reject are idempotent terminal
actions with audit evidence. Start proposal-only; direct writes remain disabled.
Expose workspace review queue, preview and explicit accept/reject/edit review.

## LS-02 Lineage and SM-01 shared memory

Add indexed typed lineage edges for accepted proposals and durable Factory runs,
with workspace validation and both-endpoint visibility on reads. Derive edges
transactionally from successful writes; do not allow arbitrary agent-forged
provenance. Add page-scoped JSON memory with bounded keys/values, source,
author/run and revision. Human edits require page editor; reads require page
viewer; agent suggestions use proposals. Inject bounded relevant memory into
agent context as untrusted data and recheck initiating user's access on every
read. Project/workspace memory broadening is a later explicit permission design.
Page sidebar and run history show authorized links and memory. Include new rows
in DB backups; define versioned workspace export/import and lineage remapping.

## CB-01 Built-in blocks

Versioned TipTap node with type, validated JSON props and version. Registry of
trusted built-in React components; use existing database and chart query
contracts, no code evaluation. Start with linked database view, then read-only
mind map/chart and callout. Provide slash menu, configuration UI, loading/error
states and unknown-block placeholder. Define Yjs/old-client compatibility and
round-trip serialization before enabling writes; legacy clients must not erase
unknown blocks. Export fallback text and references.

## CB-02 Sandboxed release embeds

Only immutable approved Factory web artifacts, served under isolated origin
and restrictive CSP with sandbox allow-scripts (no allow-same-origin).
Per-embed grants bound to host page, immutable release and allowed data resources;
check current viewer and grant on every parent-bridge request. No API credentials
or session tokens sent to iframe. Verify exact source window, handshake nonce,
message shape, request IDs, limits, and lifecycle revocation; opaque origin
requires source-window binding rather than trusting "null" origin. Default deny
network and unsupported methods; explicit read-only SDK. Release path traversal,
navigation, cross-embed confused deputy, revocation and malicious content tests.
Feature flags default off until isolation and compatibility gates pass.


## LS-01 implementation checkpoint

Migration 0026 and the Proposals queue implement create_page, create_database
(empty default schema) and rename_page with stale-title checks. The optional
Factory propose_document tool is bound to the initiating actor and project,
with run/call deduplication and a bounded queue. Existing live-document body
updates are explicitly deferred until the collaboration authority can apply
safe versioned patches. Source run and result page are durable provenance
references, not yet the general LS-02 lineage graph.


## LS-02 implementation checkpoint

Migration 0027 records and backfills verified proposal, build and release
relationships. The permission-filtered read-only lineage API and page/run
panels expose the graph. No arbitrary edge creation is supported. Shared
memory (SM-01) remains the next independent increment.


The expanded reliability, intelligence, orchestration, blocks and production roadmap is tracked in [implementation-roadmap.md](implementation-roadmap.md). A-01 starts with fenced SSH cutover and explicit reconciliation; full leases, remote generation identities and data snapshots are follow-up work.
