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

One-step hosted and SSH deployment are included in [v1.0.0-rc.3](https://github.com/MKlolbullen/Ymer/releases/tag/v1.0.0-rc.3). Build-agent skills and Model Context Protocol (MCP) connectors landed after rc.3 and are not in its installers. The first published version with them is 1.0.4 (1.0.3 was tagged but never published). If the [Releases page](https://github.com/MKlolbullen/Ymer/releases) does not list 1.0.4 or newer yet, no published installer has them. See the [agent runtime guide](../engineering/agent-runtime.md).

See [development](../../DEVELOPMENT.md) for worker, sandbox, stack and deployment
configuration. The Lineage panel on the Factory page and inspected build connects passed runs, approved releases and accepted agent documents. Shared memory and composable embeds remain roadmap work.

## SSH deployment reliability (after rc.3)

The reconciliation, renewable leases, and generation checks below landed after rc.3 and are not in its installers. The first published version with them is 1.0.4 (1.0.3 was tagged but never published). If the Releases page does not list 1.0.4 or newer yet, no published installer has them.

### SSH deployment reconciliation

A worker must persist cutover intent and hold its current deployment claim before changing the remote application. If a cutover fails or is abandoned, the remote state is uncertain: new deploys, target changes and factory deletion are blocked. A recorded live release may not match the remote container. Stop the original worker and verify all its remote Docker commands have finished before using **Reconcile and take down**. This explicitly removes the app's two container names and cancels queued deployments, retaining the data volume. Redeploy a reviewed release afterward. The stopped SSH predecessor is retained until the next fenced cutover or take-down, not removed by asynchronous cleanup. A failed cutover removes only the container it started itself: if a container it did not start is found under the app's name, it is left as it is and the deployment's error says so. When Docker on the server does not say which container holds the name, only containers carrying that deploy's own label are removed, and when Docker then does not say whether anything still holds the name, the release before it is not started again and the error says so; when Docker does not say which those are either, Ymer changes nothing more on the server and the error says exactly that, including that an earlier attempt which lost its connection part-way may already have removed the new release. This does not restore application data. Stop old workers before upgrading the deployment runtime.

If the server was rebuilt and has a new host key, or lost Ymer's login key, the SSH panel's **Forget the host key** and **Make a new login key** still work while reconciliation is pending (add the new public key shown there to `authorized_keys` on the server); then reconcile as above. Nothing else about the target can change until then: through the API such a repair must send the server, port, user, app port, public address and automatic-deploy setting as they are stored, with `forget_host_key`, `new_key` or `private_key`. If the server no longer exists, reconciliation can never reach it. After a failed attempt the workspace owner is offered **Stop tracking the app there** (not when the attempt was refused because a deploy is running: wait for that deploy to end and try again), which closes the deployments without contacting the server and unblocks deploys, target changes and deletion. Operators can do the same with `flask --app wsgi deploy-abandon <factory page id>`. Nothing on the server is removed: if it still exists, the containers `ymer-<id>` and `ymer-<id>-previous` and the volume `ymer-<id>-data` named in the deployment's log stay until someone removes them there. The same action is the way out for a live app on a server that is gone, where a normal take-down fails.

### Deployment leases and generation checks

New deployments use database-clock worker leases and monotonically fenced claim tokens. The heartbeat renews during long builds; SSH cutover retains the transaction lock instead. Every new SSH container has a full deployment UUID label, and the worker verifies its image, generation and running state before publishing. The connection check reports matched, stopped, missing, predecessor-only, absent, drift or unknown. A legacy unlabeled container is accepted only when its recorded image matches. A mismatch blocks deployment for explicit reconciliation; there is no automatic adoption or application-data restoration. Stop old workers before applying migration 0030.

### Connector recovery and privacy

If a write returns an error or its response is unreadable, a change may already
have occurred. The Build panel asks an editor to reconcile that operation against
the external service before a new build can start. Do not retry blindly.
Connector call events contain only identity, effect, authorization and outcome;
payloads are not included. Replay records for successful writes are bounded and
redacted, and deduplication is scoped to the retry chain.
