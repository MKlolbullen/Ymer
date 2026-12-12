# Sequenced implementation roadmap

Dependency order: A → B → C → D → E. Each increment needs regression tests,
review and green checks; docs and existing artwork travel with every PR.
No planned milestone is a claim of shipped functionality.

| ID | Deliverable | Acceptance gate |
|---|---|---|
| A-01a | SSH cutover claim fencing and operator reconciliation | Stale worker cannot enter cutover; ambiguous remote state blocks new deploys and deletion; explicit cleanup retains data |
| A-01b | Deployment leases, generation identities and remote reconciliation | Heartbeat/fencing, remote generation verification, crash and network fault injection |
| A-02 | Application-data snapshots and rollback | Quiesced snapshot, validated restore, no destructive migration against live data |
| A-03 | Durable external-operation journal | Intent committed before dispatch, unknown outcome, no automatic replay of ambiguous writes |
| A-04 | Connector log redaction | Metadata-only logs, explicit sensitive evidence access |
| A-05 | Offline synchronization recovery | Account-scoped cancellation, blocked edits retained, cross-tab recovery |
| A-06 | Model pinning and snapshot corrections | Stable configuration fingerprint, synchronized publication with explicit errors |
| B-01 | SM-01 page-scoped memory | Permission-aware CRUD, bounded context, backup and migration |
| B-02 | SM-02 semantic memory retrieval | Model-space identity, relevance/token budgets, permission filtering before ranking |
| B-03 | SM-03 memory revisions and agent proposals | Revision CAS, provenance, reviewed agent writes |
| B-04 | LS-03 requirements traceability | Requirement-to-code/test/release evidence and drift checks |
| C-01 | Per-agent runtime configuration | Versioned model, skills, tools and budgets |
| C-02 | Dependency-aware DAG scheduler | Cycle rejection, durable tasks, retry and cancellation |
| C-03 | Isolated parallel workspaces | No shared mutable working tree; bounded concurrency |
| C-04 | Integration and conflict resolution | Deterministic merge, review conflicts, integration test gate |
| C-05 | Factory Studio | Live DAG, agent/task logs, diffs, budgets and recovery |
| D-01 | CB-01 composable block registry | Versioned schema, Yjs compatibility and unknown-block preservation |
| D-02 | Interactive built-in blocks | Linked database, chart and mind map with current permissions |
| D-03 | CB-02 sandboxed component runtime | Immutable isolated release, scoped read bridge, revocation tests |
| D-04 | Component SDK and manifests | Versioned contract, manifest validation, example and conformance tests |
| E-01 | Development/staging/production environments | Separate targets, promotion and rollback |
| E-02 | Bidirectional Git synchronization | Scoped credentials, divergence and conflict handling |
| E-03 | Versioned workspace export/import | IDs, lineage/memory mapping, round-trip and permission tests |
| E-04 | Browser and native end-to-end testing | Real two-user, offline, release and physical-device acceptance |
| E-05 | Performance benchmarks and release acceptance | Reproducible baselines, upgrade/restore and signed release gates |

## A-01a constraints

Existing claim timestamps are used as fencing identities. Persist cutover intent
before SSH mutations; hold the row lock through cutover and terminal commit.
Recovery uses SKIP LOCKED. Stale or failed cutovers require explicit operator
reconciliation; a remote process may outlive its SSH client. This is not a
distributed lease protocol or a guarantee of remote exactly-once execution.
Run only one deployment runtime version during upgrade. A-01b will add
remote generation checks and renewable leases before automatic reconciliation.


## A-01b implementation checkpoint

Migration 0030 adds deployment lease owner, fencing token, expiry, heartbeat and remote generation. Claims serialize on the target row, long builds renew on a separate connection, and recovery invalidates expired tokens. SSH containers carry full generation labels and are inspected before and after cutover. Connection checks expose read-only observed state. Uncertain outcomes still require explicit reconciliation; automatic adoption and application-data snapshots are deferred. Verify real SSH and network-failure behavior before production use.

## Durable-run integration checkpoint

PR #130 implements the core external-operation ledger (A-03), run state machine,
retry backoff, cancellation, and append-only execution history. Connector error
responses must not be interpreted as proof of no external change; the follow-up
makes them unresolved, blocks manual builds while uncertain, and omits connector
payloads from new call events (A-04). Successful replay evidence remains bounded
and redacted. A-02 application-data snapshots and independent end-to-end fault
injection remain open. Existing historical events are not rewritten.
