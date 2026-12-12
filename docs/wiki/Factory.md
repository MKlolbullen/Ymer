# Factory

[Home](Home.md) · [Living Specs](Living-Specs.md)

![Factory brief](../assets/screenshots/factory-brief.png)

Factory turns an approved brief into an architecture and task database.
Select plan/build models from the administrator catalog, approve the plan,
build in the configured sandbox, inspect runs and logs, run checks, then
review and deliver a numbered release.

![Factory build](../assets/screenshots/factory-build.png)

The optional workspace proposal tool allows real agents to draft a Markdown
document inside their own Factory project. It does not publish or edit a page.
A human with current permissions reviews the proposal. Each proposal records
its source run. Enable YMER_FACTORY_WORKSPACE_PROPOSALS=true explicitly.

![Factory delivery](../assets/screenshots/factory-deliver.png)

## What’s in rc.3

One-step hosted and SSH deployment are included in [v1.0.0-rc.3](https://github.com/MKlolbullen/Ymer/releases/tag/v1.0.0-rc.3). Build-agent skills and Model Context Protocol (MCP) connectors landed after rc.3 and are not in its installers. The first version with them is 1.0.3 (tag `v1.0.3`). If the [Releases page](https://github.com/MKlolbullen/Ymer/releases) does not list 1.0.3 or newer yet, no published installer has them. See the [agent runtime guide](../engineering/agent-runtime.md).

See [development](../../DEVELOPMENT.md) for worker, sandbox, stack and deployment
configuration. The Lineage panel on the Factory page and inspected build connects passed runs, approved releases and accepted agent documents. Shared memory and composable embeds remain roadmap work.

## SSH deployment reliability (after rc.3)

The reconciliation, renewable leases, and generation checks below landed after rc.3 and are not in its installers. The first version with them is 1.0.3 (tag `v1.0.3`). If the Releases page does not list 1.0.3 or newer yet, no published installer has them.

### SSH deployment reconciliation

A worker must persist cutover intent and hold its current deployment claim before changing the remote application. If a cutover fails or is abandoned, the remote state is uncertain: new deploys, target changes and factory deletion are blocked. A recorded live release may not match the remote container. Stop the original worker and verify all its remote Docker commands have finished before using **Reconcile and take down**. This explicitly removes the app's two container names and cancels queued deployments, retaining the data volume. Redeploy a reviewed release afterward. The stopped SSH predecessor is retained until the next fenced cutover or take-down, not removed by asynchronous cleanup. This does not restore application data. Stop old workers before upgrading the deployment runtime.

### Deployment leases and generation checks

New deployments use database-clock worker leases and monotonically fenced claim tokens. The heartbeat renews during long builds; SSH cutover retains the transaction lock instead. Every new SSH container has a full deployment UUID label, and the worker verifies its image, generation and running state before publishing. The connection check reports matched, stopped, missing, predecessor-only, absent, drift or unknown. A legacy unlabeled container is accepted only when its recorded image matches. A mismatch blocks deployment for explicit reconciliation; there is no automatic adoption or application-data restoration. Stop old workers before applying migration 0030.

### Connector recovery and privacy

If a write returns an error or its response is unreadable, a change may already
have occurred. The Build panel asks an editor to reconcile that operation against
the external service before a new build can start. Do not retry blindly.
Connector call events contain only identity, effect, authorization and outcome;
payloads are not included. Replay records for successful writes are bounded and
redacted, and deduplication is scoped to the retry chain.
