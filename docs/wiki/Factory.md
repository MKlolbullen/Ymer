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

One-step hosted and SSH deployment are included in [v1.0.0-rc.3](https://github.com/MKlolbullen/Ymer/releases/tag/v1.0.0-rc.3). Build-agent skills and Model Context Protocol (MCP) connectors landed on `main` after rc.3 and are not in its installers. See the [agent runtime guide](../engineering/agent-runtime.md) for the `main` implementation.

See [development](../../DEVELOPMENT.md) for worker, sandbox, stack and deployment
configuration. The Lineage panel on the Factory page and inspected build connects passed runs, approved releases and accepted agent documents. Shared memory and composable embeds remain roadmap work.
