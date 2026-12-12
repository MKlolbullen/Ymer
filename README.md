<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/logo-dark.svg">
    <img src="docs/assets/logo-light.svg" alt="Ymer" width="340">
  </picture>
</p>

<p align="center">
  <strong>A self-hostable, multi-user workspace for writing, planning and building together.</strong><br>
  Live documents, relational databases, mind maps, drawings and charts, pluggable AI and local models,<br>
  and a Software Factory that turns your team's specs into tested, deployed apps.
</p>

<p align="center">
  <a href="https://github.com/MKlolbullen/Ymer/releases/tag/v1.0.3"><img alt="Release v1.0.3" src="https://img.shields.io/badge/release-v1.0.3-6366f1?style=flat"></a>
  <img alt="Backend: Flask 3 and PostgreSQL 16" src="https://img.shields.io/badge/backend-Flask%203%20%C2%B7%20Postgres%2016-112237?style=flat">
  <img alt="Frontend: React 18 and Tailwind 4" src="https://img.shields.io/badge/frontend-React%2018%20%C2%B7%20Tailwind%204-112237?style=flat">
  <img alt="Realtime: Yjs and Hocuspocus" src="https://img.shields.io/badge/realtime-Yjs%20%C2%B7%20Hocuspocus-183d40?style=flat">
  <img alt="Apps: Windows, Linux, macOS and Android" src="https://img.shields.io/badge/clients-Win%20%C2%B7%20Linux%20%C2%B7%20macOS%20%C2%B7%20Android-183d40?style=flat">
  <img alt="AI: Cloud and local models with pgvector" src="https://img.shields.io/badge/AI-Cloud%20%C2%B7%20Local%20%C2%B7%20MCP-112237?style=flat">
</p>

<p align="center">
  <a href="#collaborative-workspace">Workspace</a> &nbsp;&middot;&nbsp;
  <a href="#ai-and-local-models">AI &amp; Local Models</a> &nbsp;&middot;&nbsp;
  <a href="#factory">Factory</a> &nbsp;&middot;&nbsp;
  <a href="#customer-portal">Customer Portal</a> &nbsp;&middot;&nbsp;
  <a href="#install-a-release">Install</a> &nbsp;&middot;&nbsp;
  <a href="#architecture">Architecture</a> &nbsp;&middot;&nbsp;
  <a href="#roadmap">Roadmap</a>
</p>

<p align="center">
  <img src="docs/assets/ymer-banner.png" alt="Ymer connects collaborative documents and databases through a shared workspace graph into sandboxed software builds and desktop, web and phone apps" width="900">
</p>

---

Ymer (named after the giant of Norse myth from whose body the world was shaped) brings collaborative documents, Notion-style databases, mind maps, drawings, charts and file storage into one self-hostable workspace. Every collaborative surface runs live over Yjs so teammates see edits, cursors and selections as they happen, and opened pages stay editable offline on desktop, web and Android.

On top of the workspace, Ymer includes an optional AI layer with cloud and local models, human-reviewed living specifications, a customer portal and a **Software Factory** that turns workspace pages into tested, deployable applications one approved stage at a time.

<p align="center">
  <img src="docs/assets/screenshots/editor-comments.png" alt="Two people editing the same document: Bob's live cursor in the text, and Alice's comment anchored to a highlighted phrase" width="900">
  <br><sub>Alice and Bob editing the same page in Midnight Blue/Teal. Bob's cursor is live, and Alice's comment is anchored to the highlighted text.</sub>
</p>

## Collaborative workspace

### Documents, comments and exports

| Feature | What you get |
|---|---|
| **Live editing** | TipTap 3 rich-text editor (headings, lists, task lists, quotes, code, links) synced through Yjs with presence avatars and named cursors. Viewers and commenters receive read-only connections. |
| **Comments** | Threaded replies anchored to text ranges that follow edits, with resolve, reopen and delete actions. |
| **Version history** | Automatic snapshots every 10 minutes during active editing plus named versions. Preview and restore any version without losing current state across documents, mind maps and drawings. |
| **Files and attachments** | Image and file uploads stored in MinIO or any S3-compatible bucket, served via 5-minute presigned URLs after a permission check. |
| **Page links and presence** | Type `@` to mention any page and inspect automatic backlinks. Workspace members see active-member counts and names refreshed every 15 seconds. |
| **Exports and snapshots** | Export documents to **Markdown** (including local offline edits; external images keep URLs and attachments/charts use placeholders) or paginated **PDF** via browser print. Export mind maps, drawings and charts to **PNG**, and database views to **CSV**. Workspace owners can publish or revoke read-only text snapshots of saved documents without exposing future edits, child pages, comments or files. |

<p align="center">
  <img src="docs/assets/screenshots/version-history.png" alt="Version history panel listing a named version and an automatic snapshot" width="900">
  <br><sub>Version history with named milestones and automatic snapshots.</sub>
</p>

### Notebooks, databases and workspace home

| Feature | What you get |
|---|---|
| **Typed databases** | Notion-style databases with title, text, number, select, multi-select, date, date range, checkbox, URL, person and file properties. Person values can hold a plain name ("K. Lind") that links automatically when that person joins. Files accept uploads or `https://` and `s3://` links. |
| **Views** | Table, board and chart views with independent filters, sorts, grouping and drag-to-reorder rows and cards. |
| **Relations and rollups** | One- or two-way relations between databases. Rollups support count, sum, average, median, min, max, weighted average, highest option (worst severity) and percent checked. They can filter related rows, traverse a second relation (Students -> Enrollments -> Courses), compare against the current row, and chain over formulas or other rollups. |
| **Formulas** | Expressions such as `prop("Score") / prop("Max Points") * 100` and `ifs(prop("Grade") >= 90, "A", ...)` with arithmetic, comparisons, conditionals, text, rounding and date functions. Renaming a property preserves formulas. |
| **Row notes** | Every database row can open its own collaborative document with full rich-text editing, comments, files, version history and offline sync. Duplicating a database preserves row notes. |
| **Live databases** | Server-originated workspace events refresh tables, boards, charts, relations and rollups immediately while keeping PostgreSQL authoritative, with reconnect refresh and polling fallback. |
| **Relational import** | Import a zip of linked CSV or JSON tables: foreign-key ID columns become two-way relations, repeated display columns collapse, copied fields become lookups, `start_date`/`end_date` pairs become date ranges, and `s3://` paths become files. |
| **Workspace home and search** | Personal ordered favourites, recent pages, recently modified docs and databases, quick page creation and cross-device navigation history. `Ctrl/Cmd+K` searches titles, documents, mind maps, drawings and database rows with typo tolerance and strict permission filtering. |
| **Page tree and sharing** | Drag pages to nest and reorder. Share individual pages by email and manage workspace roles. |

<p align="center">
  <img src="docs/assets/screenshots/board-view.png" alt="A database shown as a board grouped by status" width="900">
  <br><sub>A database rendered as a Kanban board grouped by a select property.</sub>
</p>

<table>
  <tr>
    <td width="50%"><img src="docs/assets/screenshots/relations-and-rollups.png" alt="A table with a relation column and rollup values"></td>
    <td width="50%"><img src="docs/assets/screenshots/search-and-backlinks.png" alt="The search dialog listing pages and database rows"></td>
  </tr>
  <tr>
    <td align="center"><sub>Relations and rollups linking two databases.</sub></td>
    <td align="center"><sub>Typo-tolerant search across pages and rows.</sub></td>
  </tr>
  <tr>
    <td width="50%"><img src="docs/assets/screenshots/filtered-rollup.png" alt="Rollup settings counting open critical and high findings per engagement"></td>
    <td width="50%"><img src="docs/assets/screenshots/two-step-rollup.png" alt="A rollup through two relations with a weighted average of grades"></td>
  </tr>
  <tr>
    <td align="center"><sub>SecOps seed import: open Critical/High findings via a filtered rollup.</sub></td>
    <td align="center"><sub>School seed import: weighted grade rolled up through Course -> Grades.</sub></td>
  </tr>
</table>

<p align="center">
  <img src="docs/assets/screenshots/formula.png" alt="Editing a formula that turns a numeric grade into a letter" width="900">
  <br><sub>Formula editor converting a numeric grade into a letter grade.</sub>
</p>

The two example workspaces in [`projects/`](projects) (a SecOps platform and a school platform) act as acceptance tests for the database engine. `backend/tests/test_blueprints.py` imports each seed zip unchanged, configures its formulas and rollups, and verifies every benchmark value.

### Mind maps, drawings and charts

| Feature | What you get |
|---|---|
| **Mind maps** | Collaborative React Flow canvas backed by Yjs with live selection tags. Drive the whole map from the keyboard (`Tab` for child, `Enter` for sibling, `F2` to rename, arrow keys to navigate), drag branches with their subtrees, drop nodes to re-parent, tidy layout in one click, colour branches and link ideas to workspace pages with automatic backlinks. |
| **Drawings** | Shared Excalidraw whiteboard per page with live named pointers, shapes, arrows, freehand drawing, PNG/SVG export and searchable canvas text. |
| **Chart views** | Visualise any database view as a bar, horizontal bar, line, area, pie or doughnut chart. Group by any property or date bucket, aggregate with count/sum/average/min/max, split into series, stack or plot running totals with active view filters applied. |
| **Chart blocks** | Embed live database charts inside any document. Charts redraw when rows change, show an access notice to viewers without permission on the source database, and include a "Show data" table. |

<p align="center">
  <img src="docs/assets/screenshots/mindmap.png" alt="A mind map with coloured branches; the idea Bob has selected carries Bob's name tag" width="900">
  <br><sub>Collaborative mind map: Alice's selection is ringed while Bob's selected branch shows his name tag.</sub>
</p>

<p align="center">
  <img src="docs/assets/screenshots/drawing.png" alt="An Excalidraw architecture sketch with Alice's live pointer" width="900">
  <br><sub>Shared Excalidraw whiteboard with live collaborator pointers.</sub>
</p>

<table>
  <tr>
    <td width="50%"><img src="docs/assets/screenshots/chart-view.png" alt="A stacked bar chart of deal amounts per month, split by region"></td>
    <td width="50%"><img src="docs/assets/screenshots/chart-block.png" alt="A doughnut chart of deal amounts by stage inside a document"></td>
  </tr>
  <tr>
    <td align="center"><sub>Database chart view: monthly deal amounts stacked by region.</sub></td>
    <td align="center"><sub>Live chart block embedded inside a document.</sub></td>
  </tr>
</table>

### Templates and import

| Feature | What you get |
|---|---|
| **Workspace starter sets** | Start a workspace from *Getting started*, *Team wiki*, *Personal notes*, *Product team* or blank, or add a starter set later. |
| **Built-in page templates** | Meeting notes, project brief, weekly plan, decision record, retrospective, task tracker, reading list, bug tracker and brainstorm, with title dates filled in automatically. |
| **Custom templates and duplication** | Choose *Save as template* on any page to share it and its children with the workspace. Creating from a template or running *Duplicate* copies documents, mind maps, drawings, databases and attached files while remapping internal page links. |
| **Notion import** | Upload a Notion *Markdown & CSV* export zip directly. Keeps hierarchy and ordering, converts databases with typed properties, turns page links into mentions with backlinks, attaches linked files and brings row sub-pages across. |
| **Markdown and Obsidian import** | Import single `.md` files, `.csv` files or zipped folders (including Obsidian vaults with `[[wiki links]]` and front matter titles). Any element that cannot map cleanly is reported in the import summary. |

<table>
  <tr>
    <td width="50%"><img src="docs/assets/screenshots/templates-new-workspace.png" alt="Creating a workspace, with starter sets to pick from"></td>
    <td width="50%"><img src="docs/assets/screenshots/templates-gallery.png" alt="The template gallery with page templates and starter sets"></td>
  </tr>
  <tr>
    <td align="center"><sub>Pick a starter set when creating a workspace.</sub></td>
    <td align="center"><sub>Browse page templates and starter sets from any + menu.</sub></td>
  </tr>
</table>

<p align="center">
  <img src="docs/assets/screenshots/notion-import.png" alt="A page imported from Notion: the callout, page links, a database link and an image came across" width="900">
  <br><sub>Imported Notion workspace with callouts, sub-page mentions, databases and attached images intact.</sub>
</p>

## AI and local models

Ymer proxies every model request through Flask so workspace permissions apply to every read and keys stay encrypted server-side.

| Feature | What you get |
|---|---|
| **Writing assist** | Select text in the editor to improve, fix grammar, shorten, expand, summarize, convert to bullets or run a custom prompt. Preview the output before replacing, inserting below or copying. Readers can summarize any page without edit access. |
| **Generate from notes** | Turn any document or pasted notes into a structured mind map or typed database (with coloured select options, table view and board view) created as a child page. |
| **Semantic search** | `Ctrl/Cmd+K` adds a *Related by meaning* section powered by PostgreSQL `pgvector` embeddings underneath keyword results. |
| **Workspace Q&A and workbench** | **Ask AI** answers questions across your pages and rows with numbered citations linking directly to sources. Search and rename private conversations, restrict retrieval to chosen pages, and pick a saved model per question. |
| **Permissions first** | Search hits, summaries and citations only read pages you are permitted to open; rewriting requires edit access. |
| **Cloud, local and demo models** | Supports Anthropic Claude, OpenAI, xAI, Gemini, Venice.ai, self-hosted Ollama/vLLM OpenAI-compatible servers, and an offline demo model (`YMER_AI_PROVIDER=fake`) that runs with no API key. |

<table>
  <tr>
    <td width="50%"><img src="docs/assets/screenshots/ai-assist.png" alt="The AI assist menu showing an improved version of the selected paragraph, with Replace selection and Insert below buttons"></td>
    <td width="50%"><img src="docs/assets/screenshots/ai-ask.png" alt="Ask AI answering a question with numbered citations and source cards"></td>
  </tr>
  <tr>
    <td align="center"><sub>Writing assist: review the rewrite before replacing or inserting.</sub></td>
    <td align="center"><sub>Workspace Q&A with clickable source citations.</sub></td>
  </tr>
  <tr>
    <td width="50%"><img src="docs/assets/screenshots/ai-mindmap.png" alt="A mind map generated from a page of meeting notes"></td>
    <td width="50%"><img src="docs/assets/screenshots/ai-database.png" alt="A database table generated from notes, with select and date properties"></td>
  </tr>
  <tr>
    <td align="center"><sub>Mind map generated directly from meeting notes.</sub></td>
    <td align="center"><sub>Typed database generated from the same notes.</sub></td>
  </tr>
</table>

<p align="center">
  <img src="docs/assets/screenshots/ai-search.png" alt="The search dialog with keyword results and a Related by meaning section" width="900">
  <br><sub>Keyword and pgvector semantic matches side by side in search.</sub>
</p>

### Providers, personal keys and local inference

Users can open **AI settings** next to their account name in the sidebar to choose Anthropic, OpenAI, xAI, Gemini, Venice.ai, a server-registered local model or the server default. Personal API keys follow the user across workspaces and are encrypted at rest using `YMER_AI_CREDENTIAL_SECRET` (or derived from `YMER_SECRET_KEY`, minimum 32 characters). Back up the credential secret separately from PostgreSQL; changing it requires users to re-enter saved keys.

Administrators can register named Ollama or vLLM endpoints in `YMER_AI_MODELS` with `provider: "local"`, allowing accounts to probe chat, embedding and tool-calling support directly from settings. Embeddings remain configured server-wide with explicit failure rather than silent cloud fallback, and setting `YMER_AI_PROVIDER=off` disables chat across the server. See the [Local AI guide](docs/wiki/Local-AI.md) and [Other AI models](DEVELOPMENT.md#other-ai-models).

> The AI screenshots above use the built-in offline demo model (`YMER_AI_PROVIDER=fake`), which labels its stand-in output clearly. Configure Anthropic, OpenAI or a local endpoint for production output.

## Factory

The Software Factory turns workspace pages (specs, meeting notes, requirement tables, mind maps and sketches) into working, tested and deployable applications through explicit human-approved stages.

<p align="center">
  <img src="docs/assets/factory-pipeline.png" alt="Ymer Software Factory five-stage pipeline: Sources and Brief, Architecture, Sandboxed Build with 6 skills and MCP allowlist, CI and Design Checks, Review and Deliver with Hosted or SSH deploy, plus incremental change requests and lineage governance" width="900">
</p>

| Stage / capability | What you get |
|---|---|
| **1. Sources and brief** | Attach workspace pages you can read. The AI drafts an editable Brief document (summary, users, prioritised features, constraints, out of scope, decisions) and surfaces open questions. Once answered, an editor approves and freezes the brief as a named version. |
| **2. Architecture and 11 stacks** | Pick or let the AI choose among 11 stack packs: static web tool, Python CLI, Node.js CLI, FastAPI JSON API, Flask + React web app, plus experimental Expo / React Native mobile, Electron desktop, Next.js TypeScript web, Go HTTP API, Rust CLI and C# ASP.NET Core API ([stack packs](docs/engineering/stack-packs.md)). Generates an Architecture document with a product design direction, a System map mind map and a Tasks database board. |
| **3. Models, skills and MCP** | Assign per-role models (`default`, `plan`, `build`, `review`) per factory across Claude, OpenAI (including the OpenAI Responses API / Codex driver), xAI, Gemini, Venice or local Ollama/vLLM, test tool calling with **Check it can build**, and track calls, atomic token reservations and catalog price provenance in the workspace usage ledger. The unified agent runtime loads six versioned **skills** (`planning`, `implementation`, `architecture`, `security-review`, `test-gaps`, `handoff`) and calls admin-approved **MCP connectors** (`YMER_MCP_SERVERS`) with per-factory toggles, strict tool allowlists, payload-free call logs, live revocation and external write journaling with editor reconciliation before any new build ([Agent runtime](docs/engineering/agent-runtime.md), [Durable runs](docs/engineering/durable-runs.md)). |
| **4. Parallel, durable builds** | Generated code never runs inside Ymer. Independent tasks run side by side against a frozen, DAG-validated task plan in isolated file copies with conflict re-testing and at-most-once merges ([Parallel builds](docs/engineering/parallel-builds.md)). Throwaway Docker (`YMER_FACTORY_SANDBOX=docker`, with process/disk/`/tmp` limits, optional remote Docker host and `factory-sandbox-check`) or hosted [Modal](https://modal.com) containers isolate every command. Crashed workers, transient provider outages and sandbox failures retry automatically with exponential backoff after the last finished task, backed by worker leases, graceful and hard stop, a 2-hour max run timeout, immutable terminal states and numbered replayable secret-redacted logs kept for 90 days ([Durable runs](docs/engineering/durable-runs.md)). |
| **5. CI, Design and independent review** | Every passed build runs lint, build, tests, a container/smoke check and a **Design** check (verifying colour contrast, form labels, accessible buttons, alt text, focus outlines and design-system tokens across web, desktop and mobile packs). Independent read-only **test evaluator** and **code reviewer** roles then verify test quality in a fresh sandbox and review diffs against the brief before a release can pass; rejections queue targeted fix tasks, and `YMER_FACTORY_RELEASE_SEPARATE_APPROVER=true` can require a separate editor to approve releases. Delivered apps include `.ymer-ci/` and GitHub Actions / GitLab CI workflows. |
| **6. Portability, preview and deploy** | Every release packages a self-contained handoff bundle (`.ymer/product.yaml` manifest, devcontainer, `compose.yaml`, `.env.example`, `AGENTS.md`, architecture docs, ADR, runbook, licence notices and CycloneDX SBOM) gated by a secret-leak scanner, with optional object-storage release artifacts. Push safely to GitHub, GitLab, Bitbucket or Codeberg without overwriting human commits (**Check the branch** merges edits and resolves conflicts), or **Import from a repository** to pull hand-made changes back into Factory ([Portability](docs/engineering/portability.md)). Launch isolated live previews or deploy with **one button** hosted by Ymer (`YMER_DEPLOY_DOMAIN`) or over SSH with renewable worker leases and remote generation verification ([One-step deploy](DEVELOPMENT.md#one-step-deploy)). Remote drift is not automatically adopted and container rollback does not restore application data. |
| **7. Incremental iteration** | File change requests directly or detect edits made to source pages after release. Planning appends only the new tasks to the Tasks database so completed work stays Done and the next build starts from existing files. |

### Skills plugin and Ymer MCP server

Ymer packages its six built-in Factory skills as a shared marketplace plugin for **Claude Code** and **Codex** under `plugins/ymer-skills/` (generated from canonical skills via `flask --app wsgi factory-skills-package`). Both clients read the same skill definitions and are validated against pinned CLI releases in CI.

Ymer also exposes a read-only **MCP server** at `POST /api/mcp` (`list_projects`, `get_project`, `get_brief`, `get_architecture`, `list_tasks`) so external AI clients can read approved Factory specs without touching live files or credentials. Members create scoped, hash-stored `ymr_...` tokens on the workspace **AI tools** page; every call enforces the token owner's `WorkspaceScope` permissions, strips secrets through the build log redactor, applies per-token rate limits and writes to the workspace audit log. See [Skills and MCP gateway](docs/engineering/skills-and-mcp-gateway.md).

<table>
  <tr>
    <td width="50%"><img src="docs/assets/screenshots/factory-brief.png" alt="A factory page with two source pages, the brief, and an answered question from the AI"></td>
    <td width="50%"><img src="docs/assets/screenshots/factory-brief-doc.png" alt="The generated brief document with features, out of scope, decisions and linked sources"></td>
  </tr>
  <tr>
    <td align="center"><sub>Sources, brief status and answered clarifying questions.</sub></td>
    <td align="center"><sub>The generated brief, editable like any workspace document.</sub></td>
  </tr>
  <tr>
    <td width="50%"><img src="docs/assets/screenshots/factory-architecture.png" alt="The architecture step: stack choices, links to the architecture, system map and tasks, and the approved plan"></td>
    <td width="50%"><img src="docs/assets/screenshots/factory-map.png" alt="The system map: the app, its components and the tasks in each"></td>
  </tr>
  <tr>
    <td align="center"><sub>Approved architecture plan linking spec, map and tasks.</sub></td>
    <td align="center"><sub>Generated System map showing components and tasks.</sub></td>
  </tr>
</table>

<p align="center">
  <img src="docs/assets/screenshots/factory-model-picker.png" alt="Factory model picker choosing separate planning and build models including a self-hosted Qwen 2.5 OpenAI-compatible model, with Check it can build verification" width="900">
  <br><sub>Choose separate planning and build models per factory, including self-hosted models, and verify tool calling before building.</sub>
</p>

<table>
  <tr>
    <td width="50%"><img src="docs/assets/screenshots/factory-agent-tools.png" alt="Change agent tools: six skills with what each is for and when to use it, two connectors with their host and approved tools, and a passed connection test"></td>
    <td width="50%"><img src="docs/assets/screenshots/factory-build-log.png" alt="A build log where the agent loads the security-review skill before working on a task"></td>
  </tr>
  <tr>
    <td align="center"><sub>Enable versioned agent skills and admin-approved MCP connectors per factory.</sub></td>
    <td align="center"><sub>The build log records skill loads and every tool call.</sub></td>
  </tr>
  <tr>
    <td width="50%"><img src="docs/assets/screenshots/factory-build.png" alt="The build step: a passed build of six tasks and its log of files written and tests run"></td>
    <td width="50%"><img src="docs/assets/screenshots/factory-files.png" alt="The build log above a file browser showing the code the build wrote"></td>
  </tr>
  <tr>
    <td align="center"><sub>Task-by-task build execution inside the sandbox.</sub></td>
    <td align="center"><sub>Built-in file browser for inspecting, searching and downloading generated code.</sub></td>
  </tr>
</table>

<p align="center">
  <img src="docs/assets/screenshots/factory-tasks.png" alt="The generated task database as a board grouped by status" width="900">
  <br><sub>Generated Tasks database ready for build; tasks move automatically to Done as each passes tests.</sub>
</p>

<table>
  <tr>
    <td width="50%"><img src="docs/assets/screenshots/factory-checks-failed.png" alt="Checks #3 failed: ruff finds an undefined name, a test fails and the smoke run crashes; a fix task is planned"></td>
    <td width="50%"><img src="docs/assets/screenshots/factory-checks-history.png" alt="The Checks database under the factory: one row per run with status, trigger, date and each step"></td>
  </tr>
  <tr>
    <td align="center"><sub>Failed checks capture output and queue a targeted fix task.</sub></td>
    <td align="center"><sub>Every check run is tracked in the Checks database with pass/fail charts.</sub></td>
  </tr>
  <tr>
    <td width="50%"><img src="docs/assets/screenshots/factory-review.png" alt="The review step: files added since the last release, release notes, and the Approve as release 1 button"></td>
    <td width="50%"><img src="docs/assets/screenshots/factory-deliver.png" alt="The deliver step: release 1 with a zip download, a live preview of the web app, and the form to push it to a git repository"></td>
  </tr>
  <tr>
    <td align="center"><sub>Review file changes and approve a numbered release.</sub></td>
    <td align="center"><sub>Preview live, deploy in one step, download zip or push to Git.</sub></td>
  </tr>
</table>

<details>
<summary><strong>See the incremental change-request and rebuild flow (5 screenshots)</strong></summary>
<br>
<p align="center">
  <img src="docs/assets/screenshots/factory-tasks-done.png" alt="The task board after the build, with every task in Done" width="900">
  <br><sub>After the initial build, all planned tasks sit in Done.</sub>
</p>
<table>
  <tr>
    <td width="50%"><img src="docs/assets/screenshots/factory-change-spec.png" alt="The change step: a banner says the spec page was edited, with a button to turn the edits into change requests, above an open request"></td>
    <td width="50%"><img src="docs/assets/screenshots/factory-change-planned.png" alt="Two change requests, one asked by a person and one found in the spec edits, both planned into tasks"></td>
  </tr>
  <tr>
    <td align="center"><sub>Spec edits after release 1 are detected and turned into change requests.</sub></td>
    <td align="center"><sub>Change requests are planned into new tasks without redoing finished ones.</sub></td>
  </tr>
  <tr>
    <td width="50%"><img src="docs/assets/screenshots/factory-change-build-ready.png" alt="The build step offering to build two changes, with the workspace's monthly budget below the button"></td>
    <td width="50%"><img src="docs/assets/screenshots/factory-change-release.png" alt="Release 2, which includes the two change requests, above release 1 in the earlier releases"></td>
  </tr>
  <tr>
    <td align="center"><sub>Incremental build builds only the new tasks within the monthly token budget.</sub></td>
    <td align="center"><sub>Release 2 lists the exact change requests it ships.</sub></td>
  </tr>
</table>
</details>

## Customer portal

Workspace owners can publish a public intake form under **Customer portal** so external clients can submit ideas without needing a Ymer account. Each submission creates a factory under *Customer requests* and gives the customer a private, hash-stored project link.

- **Track progress in plain language:** Received, Brief, Design, Build, Your review and Delivered.
- **Sign off the brief:** Customers read the drafted brief, answer open questions and sign off that exact version before the team approves it.
- **Review and accept releases:** Customers test live container previews, download releases, request changes (which feed straight into the factory's change list) or accept a release to trigger automatic deployment.
- **Scoped conversation:** One project thread captures messages, answers and sign-offs while keeping workspace pages, architecture, logs and unreleased code private. The intake form includes bot traps and rate limits.
- **Payments (optional):** Owners ask a customer for a deposit, an invoice or a monthly or yearly subscription from the factory's Customer section, and the customer pays on Stripe's or Paddle's page from their project page. Approving the brief or delivery (download and going live) can wait for a payment. Stripe and Paddle (merchant of record, which handles sales tax and VAT) can both be set up, each workspace picks its provider under **Customer portal -> Payments**, and owners see money received, money outstanding and monthly recurring revenue in one view. See [Billing](docs/engineering/billing.md).
- **Email at each step (optional):** With an SMTP server set (`YMER_SMTP_HOST`, `YMER_SMTP_FROM`), customers get their private link by email and hear when the request is taken on, the team writes, a brief is ready to sign off, a release is ready or the app is live. The team hears about every customer message, answer, sign-off, acceptance and change request. A customer who lost their link asks for a new one by email at `/portal`. Owners choose who gets what under **Customer portal**.

<table>
  <tr>
    <td width="50%"><img src="docs/assets/screenshots/portal-intake-form.png" alt="The public intake form: name, email, company, the idea, goals, users, platforms, timeline and budget"></td>
    <td width="50%"><img src="docs/assets/screenshots/portal-review.png" alt="Customer reviewing release 1 with Try it, Download, Accept this release and a change request form"></td>
  </tr>
  <tr>
    <td align="center"><sub>Public intake form turns customer ideas into factories.</sub></td>
    <td align="center"><sub>Customers test, accept or request changes directly on their private link.</sub></td>
  </tr>
  <tr>
    <td width="50%"><img src="docs/assets/screenshots/portal-project.png" alt="The customer's project page: progress steps, release 1 with Try it, Download, Accept and Ask for changes, the signed-off brief with answered questions, and the conversation"></td>
    <td width="50%"><img src="docs/assets/screenshots/portal-team-panel.png" alt="The Customer panel on a factory: who asked, status, link controls, the sign-off setting and the conversation"></td>
  </tr>
  <tr>
    <td align="center"><sub>Full customer timeline with signed-off brief, releases and conversation.</sub></td>
    <td align="center"><sub>Team-side Customer panel with status, link revocation and sign-off controls.</sub></td>
  </tr>
</table>

<p align="center">
  <img src="docs/assets/screenshots/portal-settings.png" alt="The Customer portal page: the intake form's settings and link, and the list of requests" width="900">
  <br><sub>Customer portal settings and incoming request queue.</sub>
</p>

## Living specifications and lineage

The workspace **Proposals** queue lets editors and optional Factory proposal tools (`YMER_FACTORY_WORKSPACE_PROPOSALS=true`) draft new documents, databases or title updates without touching live pages. Reviewers inspect Markdown diffs or title changes, edit the draft and accept or reject it with full audit trails. No agent can modify live document content directly.

Accepted proposals, completed Factory builds and approved releases record server-derived provenance. Open **Lineage** on a page or inspected Factory run to navigate authorized relationships between specs, builds and releases. See [Living Specs](docs/wiki/Living-Specs.md).

## Appearance, mobile and offline

Switch between **System**, **Light**, **Dark**, **Darcula**, **Midnight Blue/Teal** and **GitHub Dark** from the Theme picker in the sidebar. Every surface — documents, databases, mind maps, drawings, charts and the Factory — adapts immediately.

<p align="center">
  <img src="docs/assets/screenshots/theme-midnight.png" alt="A factory page in the Midnight Blue/Teal theme, with the Theme picker at the bottom of the sidebar" width="900">
  <br><sub>Midnight Blue/Teal theme applied across the workspace and Factory.</sub>
</p>

Ymer runs both as an installable PWA and as native **Android** and **iOS** apps (Tauri 2) that bundle the web app with a local relay so they start and stay editable offline even after a restart.

| Capability | What you get |
|---|---|
| **Phone layout** | Slide-in sidebar, compact toolbar icons, touch-friendly controls and full-screen comment and history drawers. |
| **Offline editing** | Every opened document, mind map and drawing keeps a local Yjs copy in IndexedDB. Edits merge automatically via Yjs when the network returns, even in the background after closing a page. |
| **Offline navigation** | Cached page trees let you browse offline; pages never opened on the device report clearly instead of appearing blank. |
| **Device privacy** | Signing out wipes local offline copies and cached API responses (warning first if unsynced edits remain), and switching accounts clears the previous user's cache. |

<table>
  <tr>
    <td width="50%"><img src="docs/assets/screenshots/phone-offline-editing.png" alt="Ymer on a phone with no network: the Offline badge in the header and a note that edits are saved on the device, with a line typed offline"></td>
    <td width="50%"><img src="docs/assets/screenshots/phone-offline-menu.png" alt="The phone menu while offline: the page list still shows, and the sidebar notes one page with offline edits waiting to sync"></td>
  </tr>
  <tr>
    <td align="center"><sub>Editing offline on a phone: changes save locally and merge on reconnect.</sub></td>
    <td align="center"><sub>Cached sidebar showing pages waiting to sync.</sub></td>
  </tr>
</table>

> Offline PWA caching requires a production build over HTTPS (or `localhost`). Databases, comments, uploads, search and AI require a live connection.

## Security and permissions

| Area | Implementation |
|---|---|
| **Sessions and auth** | Email/password sign-up (disable public sign-up with `YMER_REGISTRATION_ENABLED=false` and provision accounts via `flask --app wsgi create-user`). Browser sessions use `httpOnly` cookies with CSRF protection; API clients can use bearer tokens. |
| **Workspace permissions** | Workspace roles (`owner`, `editor`, `commenter`, `viewer`) plus per-page grants that inherit down the page tree to widen guest access or narrow member access. Every query runs through `WorkspaceScope` and returns `404` rather than `403` when access is denied. |
| **Rate limits and audit log** | Redis-backed rate limits protect sign-in, sign-up, uploads, git pushes and general API traffic. Owners inspect sign-ins, sharing changes, deletions, uploads and Factory builds, releases and pushes under **Activity log**. |

<p align="center">
  <img src="docs/assets/screenshots/activity-log.png" alt="The Activity log page listing an upload and the workspace being created, with filters for members, pages, files, Factory and workspace events" width="900">
  <br><sub>Workspace Activity log with category filters for members, pages, files and Factory events.</sub>
</p>

## Install a release

<p align="center">
  <img src="docs/assets/platforms-overview.png" alt="Run Ymer Everywhere: Self-hosted server bundles (.deb, Windows Setup .exe, Docker Compose tar.gz), Windows desktop (.exe, .msi), Linux and macOS desktop (.AppImage, .deb, .rpm, universal .dmg), and Android (.apk, .aab) plus installable PWA for v1.0.3" width="900">
</p>

Prebuilt server bundles and native client installers are published on the [GitHub Releases page](https://github.com/MKlolbullen/Ymer/releases) (latest release: [`v1.0.3`](https://github.com/MKlolbullen/Ymer/releases/tag/v1.0.3)). All server packages run the same multi-arch GHCR Docker images (`ghcr.io/mklolbullen/ymer-api`, `-collab`, `-web` for `amd64` and `arm64`) alongside PostgreSQL 16, Redis 7 and MinIO on port `8080`. The first start downloads roughly 1 GB of images.

| Platform | Asset | How to run |
|---|---|---|
| **Debian / Ubuntu server** | `ymer_<version>_all.deb` | `sudo apt install ./ymer_<version>_all.deb`. Runs as the `ymer` systemd service with config in `/etc/ymer/ymer.env`, daily backups via `ymer-backup.timer`, and `ymerctl status` / `logs`. |
| **Windows server** | `Ymer-Setup-<version>.exe` | Requires [Docker Desktop](https://www.docker.com/products/docker-desktop/) (WSL 2). Adds **Start Ymer**, **Stop Ymer** and **Ymer settings** to the Start menu. |
| **Any Docker host** | `ymer-server-<version>.tar.gz` or `.zip` | Unpack and run `./ymerctl start` (`ymerctl.ps1 start` on Windows). |
| **Windows desktop client** | `Ymer-Desktop-<version>_x64-setup.exe` or `_x64_en-US.msi` | Native Tauri window for an existing Ymer server; enter your server URL on first launch. |
| **Linux desktop client** | `Ymer-Desktop-<version>_amd64.AppImage`, `_amd64.deb` or `-1.x86_64.rpm` | Native Tauri desktop client for Debian/Ubuntu, Fedora/RHEL or portable AppImage. |
| **macOS desktop client** | `Ymer-Desktop-<version>_universal.dmg` | Universal Apple Silicon and Intel disk image, ad-hoc signed but not notarized. On first launch macOS refuses it: open it once, then click **Open Anyway** under **System Settings > Privacy & Security** (macOS 14 and earlier: right-click the app and choose **Open**). |
| **Android phone** | `Ymer-Android-<version>.apk` (or `.aab`) | Direct-install APK with bundled web app and offline local relay; enter your server URL on first launch. |
| **iPhone** | `Ymer-iOS-<version>.ipa` (when published) | Opt-in macOS build requiring Apple Developer signing or TestFlight; see [Phone apps](DEVELOPMENT.md#phone-apps-ios-and-android). |

Open `http://localhost:8080` (or your server's address) and create your first account. For production deployments, `ymerctl https ymer.example.com you@example.com` configures automatic Let's Encrypt HTTPS through Caddy, `ymerctl backup` and `restore` manage encrypted local or S3 archives, `YMER_MONITORING=true` enables Prometheus, Alertmanager and Grafana, and `ymerctl check` verifies readiness. See the [installation guide](INSTALLATION.MD) and [production guide](docs/production.md).

> **Signing notice:** When release signing credentials are not configured on the repository, Windows installers are unsigned (SmartScreen warns on first launch) and Android packages carry a one-off release test key. Each release's notes state exact signing status and include `SHA256SUMS`. Packaged server bundles run Factory builds on Modal or the demo sandbox; the local Docker sandbox uses the development setup below.

## Quick start (development)

From the repository root, run the development installer with Python 3.12+, `uv`, Node.js 22.18+, `npm`, `curl` and Docker with Compose v2:

```sh
./install.sh
```

The script prepares the Python virtual environment, installs `collab/` and `frontend/` dependencies, starts PostgreSQL, Redis and MinIO, runs Alembic migrations and waits for the app to respond while preserving any existing `.env`. Press `Ctrl+C` to stop app processes, or run `./install.sh --install-only` to install dependencies without launching.

Open `http://localhost:5173`, create an account and workspace, and click **+** next to *Pages* to create documents, databases, mind maps, drawings, folders or factories. To verify real-time sync, sign up a second user in a private browser window, add them under *Members* and open the same page side by side.

AI works out of the box with the offline demo model (`YMER_AI_PROVIDER=fake`). To connect a real provider:

- **Anthropic Claude:** set `YMER_AI_PROVIDER=anthropic` and `YMER_AI_API_KEY`. Because Claude has no embeddings API, keep `YMER_AI_EMBEDDING_PROVIDER=fake` or point it at an OpenAI-compatible embeddings endpoint, then run `flask --app wsgi ai-reindex` inside `backend/`.
- **OpenAI or local models (Ollama/vLLM):** set `YMER_AI_PROVIDER=openai`, `YMER_AI_BASE_URL` and `YMER_AI_MODEL`, or register multiple models in `YMER_AI_MODELS`.
- **Real Factory builds:** set `YMER_FACTORY_SANDBOX=docker` (runs `make factory-images`) or `YMER_FACTORY_SANDBOX=modal` with `MODAL_TOKEN_ID` and `MODAL_TOKEN_SECRET`, then rerun `./install.sh`.

Verify health and run tests:

```sh
curl http://localhost:5000/api/health/ready
make test
make lint
```

> On some Docker Compose versions, `make infra-up` may report an error once the one-shot `minio-init` container exits even when all services are healthy. Confirm with `docker compose ps` and continue with `make migrate`.

## Architecture

<p align="center">
  <img src="docs/assets/architecture.svg" alt="Ymer System Architecture: Web PWA, Desktop, Phone and Portal clients connect over REST to Flask 3 API and WebSocket to Hocuspocus 4 collab service; Flask is the sole writer of PostgreSQL 16 with pgvector, Redis 7, MinIO S3 and the AI and MCP layer; Factory workers run agent builds in throwaway Docker or Modal sandboxes and deliver via live previews, one-step hosted or SSH deploy, and Git push" width="900">
</p>

- **Frontend (`frontend/`):** Vite, React 18, TypeScript, Tailwind CSS 4, TipTap 3, React Flow 12, Excalidraw, Chart.js 4, React Query and React Router 7. Themes are CSS variable palettes (`src/lib/appearance.ts`). A Workbox service worker caches the app shell and API reads while `y-indexeddb` keeps opened Yjs docs editable offline (`src/offline/`).
- **API (`backend/`):** Flask 3, SQLAlchemy 2, Alembic and Pydantic. Single writer of the schema and sole permission authority (`WorkspaceScope`). Decodes Yjs saves via `pycrdt` to maintain search text and backlinks.
- **Realtime (`collab/`):** Hocuspocus 4 on Node 22. Hosts one Yjs room per document, mind map, drawing or row note, checks permissions through Flask's internal API and never accesses PostgreSQL directly.
- **Storage:** PostgreSQL 16 (`pgvector` + `pg_trgm`) holds structured data, Yjs state, versions, comments, databases, proposals, lineage, AI chunks, Factory state and audit events. MinIO (or any S3 bucket) holds file bytes; Redis 7 tracks rate limits and live workspace events.
- **AI and MCP layer (`backend/ymer/ai/`):** Runs inside Flask so saved keys remain server-side and workspace permissions filter every read. `make ai-worker` (`flask ai-worker`) drains the `pgvector` embedding queue in the background.
- **Factory worker (`backend/ymer/factory/`):** `make factory-worker` (`flask factory-worker`) executes queued builds in parallel across DAG task plans with automatic retries, lease heartbeats, independent review roles, skills and allowlisted MCP connectors while running all generated code exclusively in throwaway Docker or Modal sandboxes.

### Repository layout

```text
backend/     Flask API (package ymer), SQLAlchemy models, Alembic migrations, pytest suite
collab/      Hocuspocus realtime service (TypeScript, run directly on Node 22)
frontend/    React app: shell, editor, database, mindmap, drawing, charts, ai, factory, templates
desktop/     Tauri 2 desktop clients (Win/Mac/Linux) and native phone apps (Android/iOS local relay)
infra/       Docker Compose init scripts and Factory sandbox container definitions (infra/factory)
packaging/   Release Dockerfiles, Compose bundle + ymerctl, Debian .deb and Windows installer
plugins/     Claude Code and Codex marketplace packages for Ymer's built-in Factory skills
projects/    Acceptance-test relational database blueprints (SecOps and School seed datasets)
docs/        Production guide, versioned wiki, engineering specs, logos, diagrams and screenshots
scripts/     Release and version helpers (scripts/version.py syncs all packages from VERSION)
.github/     CI, security baselines and release build/verification workflows
```

## Documentation

- [Installation guide](INSTALLATION.MD) — Linux, Windows, Docker, private Vultr hosting and upgrades
- [Production operations](docs/production.md) — HTTPS with Caddy, encrypted S3 backups, monitoring and alerts
- [GitHub Wiki](https://github.com/MKlolbullen/Ymer/wiki) — Workspace, Local AI, Factory and Living Specs. Page sources are in [docs/wiki](docs/wiki/Home.md).
- [Development guide](DEVELOPMENT.md) — Service details, environment variables, [Other AI models](DEVELOPMENT.md#other-ai-models), [One-step deploy](DEVELOPMENT.md#one-step-deploy) and [Releasing](DEVELOPMENT.md#releasing)
- [Engineering docs](docs/engineering/implementation-roadmap.md) — [Agent runtime](docs/engineering/agent-runtime.md), [Skills & MCP gateway](docs/engineering/skills-and-mcp-gateway.md), [Durable builds](docs/engineering/durable-runs.md), [Parallel builds & review roles](docs/engineering/parallel-builds.md), [Portability](docs/engineering/portability.md), [Billing](docs/engineering/billing.md), [Stack packs](docs/engineering/stack-packs.md), [1.0 release checklist](docs/engineering/release-candidate.md) and [Changelog](CHANGELOG.md)

## Roadmap

| Milestone | Scope | Status |
|---|---|---|
| **0. Foundation** | Monorepo, auth, workspaces, roles, page tree, permissions and layout shell | Done |
| **1. Collaborative documents** | TipTap + Yjs editing with cursors and presence, comments, version history and S3 file uploads | Done |
| **2. Notebooks and databases** | Page hierarchy, backlinks, table/board views, relations, rollups, full-text search and sharing | Done |
| **D. Database engine v2** | Formulas, filtered and two-step rollups, weighted averages, date ranges, relational CSV/JSON import and blueprint tests | Done |
| **3. Mind maps and visuals** | Collaborative React Flow mind maps, Excalidraw whiteboards, database chart views and embedded chart blocks | Done |
| **4. AI layer** | Pluggable cloud/local LLM proxy, writing assist, note-to-map/database generation, pgvector Q&A and background indexing | Done |
| **F1–F5. Software Factory** | Briefs and Q&A, 11 stack packs, sandboxed builds, review and numbered releases, change requests and token budgets | Done |
| **C & S. Checks and Modal** | Lint/build/test/container/design CI checks, auto-fix loops, Checks database and hosted Modal sandboxes | Done |
| **H, T & M. Hardening, Templates, Offline** | `httpOnly` cookies, CSRF, rate limits, Activity log, starter sets, Notion/Markdown import and offline PWA sync | Done |
| **R & N. Releases and Native Apps** | Unified versioning, GHCR images, server `.deb`/Windows/Compose bundles, Tauri desktop and native Android/iOS apps (`v1.0.3`) | Done |
| **Deploy & Design packs** | One-step hosted and SSH Docker deployment with renewable worker leases, SSH generation verification and container rollback; design system tokens and Design CI check gate | Done |
| **A. Agent runtime, skills and MCP** | Unified build driver runtime (including OpenAI Responses/Codex driver), per-role models, AI usage ledger, 6 versioned skills, Claude Code & Codex plugin, admin-approved MCP connectors with write reconciliation and read-only Ymer MCP server | Done |
| **YM-02 & YM-07. Durable parallel builds** | DAG parallel task execution, exponential-backoff retries, sandbox limits, replayable redacted logs, independent test-evaluator and code-reviewer roles, and `factory-bench` | Done |
| **YM-05. Product portability** | `.ymer/product.yaml` handoff bundles, CycloneDX SBOM, secret-leak guard, merge-safe Git push, repository import and object-storage release artifacts | Done |
| **Portal emails & Billing** | Durable SMTP outbox notifications, `/portal` link recovery, and Stripe + Paddle one-off and recurring payment gates with revenue overview | Done |
| **LS-01 & LS-02. Living Specs & Lineage** | Human-reviewed document/database proposals, optional Factory proposal tool and server-derived spec-to-release provenance | Implemented |
| **LA-01. Local AI** | Named Ollama/vLLM endpoints, account selection, capability probes and shared embeddings | Implemented |
| **5. Polish & 1.0** | Exports, workspace presence, public snapshots, row notes, live databases, personal home and 1.0 release acceptance ([checklist](docs/engineering/release-candidate.md)) | Done |
| **SM-01. Shared memory** | Page-scoped agent memory and permission-aware context | Planned |
| **CB-01 / CB-02. Interactive blocks** | Versioned interactive blocks and isolated Factory embeds | Planned |

See the [sequenced implementation plan](docs/engineering/implementation-roadmap.md) for upcoming shared memory, governed MCP write tools and composable interactive blocks.

## Design principles

- **Yjs for everything collaborative.** Documents, mind maps, drawings and row notes all flow through one collab service.
- **One authority.** Flask owns the schema and decides every permission; every other service asks Flask.
- **Workspace-scoped reads.** All queries filter through `WorkspaceScope` and answer `404` when unauthorized.
- **Untrusted code stays isolated.** Agent-generated code runs only in locked-down Docker or Modal containers, never inside Ymer.
- **Humans approve each gate.** AI drafts; editors (and optionally customers) approve briefs, architecture plans, proposals and releases.
- **Postgres first.** PostgreSQL with `pgvector`, `pg_trgm` and JSONB covers search, embeddings and structured data without extra datastores.
- **Swappable AI and self-hostable stack.** Every AI provider can be swapped for another hosted or local server, and every dependency runs cleanly in open-source containers.
