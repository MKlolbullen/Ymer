<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/logo-dark.svg">
    <img src="docs/assets/logo-light.svg" alt="Ymer" width="360">
  </picture>
</p>

<p align="center">
  <b>A self-hostable, multi-user workspace for writing, planning and thinking together.</b><br>
  Live documents, databases, mind maps, drawings and charts, an AI layer, and a Factory that turns your specs into working apps.
</p>

<p align="center">
  <img alt="Status: Phases 0 to 4 done, Factory 5 of 5 with CI" src="https://img.shields.io/badge/status-phases%200%E2%80%934%20done%20%C2%B7%20Factory%205%2F5%20%2B%20CI-6366f1">
  <img alt="Flask 3" src="https://img.shields.io/badge/backend-Flask%203-3f3f46">
  <img alt="React 18" src="https://img.shields.io/badge/frontend-React%2018%20%2B%20Tailwind%204-3f3f46">
  <img alt="Yjs" src="https://img.shields.io/badge/realtime-Yjs%20%2B%20Hocuspocus-3f3f46">
  <img alt="Visuals" src="https://img.shields.io/badge/visuals-React%20Flow%20%C2%B7%20Excalidraw%20%C2%B7%20Chart.js-3f3f46">
  <img alt="AI" src="https://img.shields.io/badge/AI-Claude%20%C2%B7%20OpenAI--compatible%20%C2%B7%20pgvector-3f3f46">
</p>

---

Ymer (it shares its name with the giant of Norse myth from whose body the world was shaped) aims to be one place for
collaborative documents, Notion-style notebooks and databases, mind maps, drawings, charts and file handling,
with an optional AI layer on top. Everything collaborative is live: two people on the same page see each other's
edits, cursors and selections as they happen. On top of that, the Factory turns the pages a team writes into a
working app, one reviewed stage at a time. Ymer is built in phases; this README separates what runs today from
what is planned.

<p align="center">
  <img src="docs/assets/screenshots/editor-comments.png" alt="Two people editing the same document: Bob's live cursor in the text, and Alice's comment anchored to a highlighted phrase" width="900">
  <br><sub>Alice and Bob editing the same page. Bob's cursor is live, and Alice's comment is anchored to the highlighted text.</sub>
</p>

## What works today

### Collaborative documents

| Feature | What you get |
|---|---|
| **Live editing** | TipTap rich-text editor (headings, lists, task lists, quotes, code, links) synced through Yjs, with presence avatars and named cursors. Viewers and commenters get read-only connections. |
| **Comments** | Threads with replies, anchored to a text range that follows edits. Resolve, reopen, delete. |
| **Version history** | Automatic snapshots every 10 minutes while people edit, plus named versions. Preview and restore without losing the current state. Works for documents, mind maps and drawings. |
| **Files** | Image and file uploads into S3-compatible storage, served through short-lived presigned URLs after a permission check. |
| **Page links** | Type `@` to link a page; every page lists its backlinks. |

<p align="center">
  <img src="docs/assets/screenshots/version-history.png" alt="Version history panel listing a named version and an automatic snapshot" width="900">
  <br><sub>Version history: named versions and automatic snapshots.</sub>
</p>

**Markdown export:** use **Markdown** in a document's toolbar to download its current content, including local edits on a previously synced offline page. The export includes the page title, headings, lists, task checkboxes, formatting, code and ordinary links. Page mentions retain their labels; uploaded images, attachments and live charts are represented by descriptive placeholders (no binary files or chart data are embedded). External HTTP(S) images retain their URLs. Use **PDF** to open the browser print dialog and save a paginated PDF. Mind maps, drawings and charts offer PNG export; database views export the current rows and visible columns as CSV. Workspace members see an active-member count and names refreshed every 15 seconds (45-second expiry). Workspace owners can explicitly publish or revoke a read-only text snapshot of a saved document; the link does not expose future edits, child pages, comments or attachments. Native-client print/download support requires device verification.

### Notebooks and databases

| Feature | What you get |
|---|---|
| **Databases** | Notion-style databases with title, text, number, select, multi-select, date, date range, checkbox, URL, person and file properties. A person can be a member or just a name ("K. Lind"), which links to the member with that name once they join. Files are uploads or links (`https://`, `s3://`). |
| **Views** | Table, board and chart views, each with its own filters and sorts (and grouping for boards). Drag rows and cards to reorder. |
| **Relations and rollups** | One- or two-way relations between databases. Rollups count, sum, average, take the median, min or max, a weighted average, the highest option (worst severity) or the percent checked. They can filter the rows they reach (open findings: status is none of Closed, False Positive), follow a second relation (Students → Enrollments → Courses credits), compare with the row itself (this enrollment's student), and build on formulas and other rollups. |
| **Formulas** | `prop("Score") / prop("Max Points") * 100`, `ifs(prop("Grade") >= 90, "A", …)`: arithmetic, comparisons, `if`/`ifs`, text, rounding and date functions over a row's properties. Renaming a property keeps formulas working. |
| **Relational import** | A zip of CSV or JSON tables that point at each other by id (`engagement_id`) becomes linked databases: id columns become two-way relations, columns that repeat the related row's name are dropped, copied values (an assignment's max points on each grade) become lookups, `start_date`/`end_date` pairs become date ranges, and `s3://` paths become files. |
| **AI and Factory workbench** | Search and rename private conversations, choose a saved provider/model for a question, restrict retrieval to selected pages, inspect build history and progress, filter/download logs, and search/copy/download generated files. |
| **Workspace home** | Personal favourites with ordering, recent pages, recently modified documents and databases, quick creation for every page type, and workspace search. Navigation history follows the account across devices. |
| **Live databases** | Server-originated workspace events refresh rows, boards, charts, relations and rollups without waiting for the polling interval. PostgreSQL remains authoritative, with reconnect refresh and polling fallback. |
| **Row notes** | Open a database row and create its own collaborative notes document. Use the same rich-text editor, comments, files, history and offline editing as ordinary documents. The row panel links to the notes; database duplication preserves the relationship. |
| **Search** | Ctrl/Cmd+K searches page titles, document text, mind map ideas, drawing text and database rows, with typo tolerance. Results only show what you may see. |
| **Page tree and sharing** | Drag pages to nest and reorder them. Share a page by email and manage members and roles. |

<p align="center">
  <img src="docs/assets/screenshots/board-view.png" alt="A database shown as a board grouped by status" width="900">
  <br><sub>A database as a board, grouped by a select property.</sub>
</p>

<table>
  <tr>
    <td width="50%"><img src="docs/assets/screenshots/relations-and-rollups.png" alt="A table with a relation column and rollup values"></td>
    <td width="50%"><img src="docs/assets/screenshots/search-and-backlinks.png" alt="The search dialog listing pages and database rows"></td>
  </tr>
  <tr>
    <td align="center"><sub>Relations and rollups between two databases.</sub></td>
    <td align="center"><sub>Search across pages and rows.</sub></td>
  </tr>
</table>

<table>
  <tr>
    <td width="50%"><img src="docs/assets/screenshots/filtered-rollup.png" alt="Rollup settings counting open critical and high findings per engagement"></td>
    <td width="50%"><img src="docs/assets/screenshots/two-step-rollup.png" alt="A rollup through two relations with a weighted average of grades"></td>
  </tr>
  <tr>
    <td align="center"><sub>Imported SecOps tables: open Critical/High findings per engagement, a filtered rollup.</sub></td>
    <td align="center"><sub>Imported school tables: an enrollment's weighted grade, through Course → Grades for this student.</sub></td>
  </tr>
</table>

<p align="center">
  <img src="docs/assets/screenshots/formula.png" alt="Editing a formula that turns a numeric grade into a letter" width="900">
  <br><sub>A formula property: letter grades from the numeric grade.</sub>
</p>

The two example workspaces in [`projects/`](projects) (a SecOps platform and a school platform) are the acceptance
tests for the database engine: `backend/tests/test_blueprints.py` imports each seed zip as it is, adds the formulas
and rollups the blueprint describes and checks every benchmark number, plus the suggested stress tests.

### Mind maps, drawings and charts

| Feature | What you get |
|---|---|
| **Mind maps** | React Flow canvas over Yjs, so several people edit one map at once and see who has which idea selected. Build it from the keyboard (Tab for a child, Enter for a sibling, F2 or just type to rename, arrows to move around), drag a branch to move it with everything under it, drop an idea onto another to re-parent it, tidy the layout in one click, colour branches, undo your own changes. Ideas can link to pages and show up in their backlinks. |
| **Drawings** | An Excalidraw whiteboard per page, live between everyone on it, with each person's pointer and name. Shapes, arrows, text and freehand; export to PNG or SVG. Text in drawings is searchable. |
| **Chart views** | Turn any database view into a bar, horizontal bar, line, area, pie or doughnut chart. Group by any property (dates by day, week, month, quarter or year), count rows or sum, average, min or max a number, split into series, stack, or show a running total. The view's filters apply. |
| **Chart blocks** | Drop a chart of any database into a document (📊 in the toolbar). It redraws as the rows change, and readers without access to the database see a notice instead. Every chart has a "Show data" table. |

<p align="center">
  <img src="docs/assets/screenshots/mindmap.png" alt="A mind map with coloured branches; the idea Bob has selected carries Bob's name tag" width="900">
  <br><sub>A mind map edited by two people: Alice's selection is ringed, Bob's idea carries his name.</sub>
</p>

<p align="center">
  <img src="docs/assets/screenshots/drawing.png" alt="An Excalidraw architecture sketch with Alice's live pointer" width="900">
  <br><sub>A shared drawing: Bob sees Alice's pointer while she sketches.</sub>
</p>

<table>
  <tr>
    <td width="50%"><img src="docs/assets/screenshots/chart-view.png" alt="A stacked bar chart of deal amounts per month, split by region"></td>
    <td width="50%"><img src="docs/assets/screenshots/chart-block.png" alt="A doughnut chart of deal amounts by stage inside a document"></td>
  </tr>
  <tr>
    <td align="center"><sub>A chart view: sum of deal amounts per month, split by region.</sub></td>
    <td align="center"><sub>A chart block in a document, drawn from the same database.</sub></td>
  </tr>
</table>

### Templates and import

New workspaces do not have to start empty, and neither do new pages.

| Feature | What you get |
|---|---|
| **Starter sets** | Creating a workspace offers *Getting started* (a short tour, a task list and a mind map), *Team wiki*, *Personal notes*, *Product team*, or blank. They can also be added to an existing workspace later. |
| **Page templates** | Meeting notes, project brief, weekly plan, decision record, retrospective, task tracker, reading list, bug tracker and brainstorm, from *Templates* in the sidebar or *From a template or import…* in any **+** menu. Dates in titles are filled in. |
| **Your own templates** | *Save as template* in a page's **⋯** menu offers that page, with everything inside it, to the whole workspace. Using one makes a full copy, as does *Duplicate*: documents, mind maps, drawings, databases with their rows and views, and attached files, with links inside the copy pointing at the copied pages. |
| **Notion import** | Drop a Notion *Markdown & CSV* export zip as it is. Pages keep their tree and their order, databases become Ymer databases with typed columns (select, multi-select, date or date range, number, checkbox, URL, person), links between pages become page mentions with backlinks, and linked images and files are attached. Database row pages with their own content come along as sub-pages. |
| **Markdown import** | Single `.md` files, CSV files, or a zip of a folder of notes (an Obsidian vault works, `[[wiki links]]` included). Folders become the page tree, front matter titles are used, and everything is searchable straight away. |

Imports map onto what Ymer documents can hold: tables become text blocks for now, and anything that could not be
brought over is listed when the import finishes.

<table>
  <tr>
    <td width="50%"><img src="docs/assets/screenshots/templates-new-workspace.png" alt="Creating a workspace, with starter sets to pick from"></td>
    <td width="50%"><img src="docs/assets/screenshots/templates-gallery.png" alt="The template gallery with page templates and starter sets"></td>
  </tr>
  <tr>
    <td align="center"><sub>A new workspace starts from a starter set.</sub></td>
    <td align="center"><sub>Page templates and starter sets, from the sidebar or any + menu.</sub></td>
  </tr>
</table>

<p align="center">
  <img src="docs/assets/screenshots/notion-import.png" alt="A page imported from Notion: the callout, page links, a database link and an image came across" width="900">
  <br><sub>A Notion export after import: callout, links to sub-pages and a database, and the image, with the page tree on the left.</sub>
</p>

### AI layer

**Local AI:** administrators can register named Ollama/vLLM OpenAI-compatible endpoints in `YMER_AI_MODELS` with `provider: "local"`. Accounts choose them in AI settings, probe chat/embedding/tool calling, or override the model in Ask AI and writing assist. Factory roles use the same catalog; embeddings remain server-wide, with explicit failure rather than cloud fallback. See [Local AI wiki](docs/wiki/Local-AI.md).

Open **AI settings** beside your account name in the workspace sidebar. Choose Anthropic,
OpenAI, xAI, Gemini or Venice.ai, enter the exact chat model ID available to your account,
and save your API key. Your choice follows you across workspaces. Each provider remembers its
own model and key. Leave the key blank to keep it, enter a new key to replace it, or choose
**Server default** to switch back. Saving settings makes no provider call. AI requests send
the relevant content to your selected provider and may incur charges.

Ymer encrypts personal keys before saving them. For a manual installation, set a stable
random `YMER_AI_CREDENTIAL_SECRET` (generate one with `openssl rand -hex 32`) on the API and
Factory worker. Otherwise Ymer derives the key from `YMER_SECRET_KEY` (minimum 32 characters).
Back up the secret separately from the database. Changing it requires users to re-enter their keys.
Existing installations need the database migration (`make migrate`). Embeddings use the server
configuration. Setting `YMER_AI_PROVIDER=off` disables chat for everyone. Factory code builds
support Anthropic, compatible function-calling providers (including configured local models), and the server demo. Structured generation requires a compatible model.

| Feature | What you get |
|---|---|
| **Writing assist** | ✨ AI in the editor toolbar. Select text and improve it, fix spelling and grammar, shorten, expand, summarize, turn it into bullets, or give your own instruction. You see the result first, then replace the selection, insert it below, or copy it. With nothing selected, anyone who can read the page can summarize it. |
| **Generate from notes** | ✨ Generate in a page's header turns that page (or notes you paste) into a new mind map or a new database, created inside the page. Databases get typed properties, select options with colours, a table view and a board view. |
| **Semantic search** | Ctrl/Cmd+K adds a *Related by meaning* section under the keyword results: pages and database rows that match what you meant, even without the same words. |
| **Workspace Q&A** | ✨ Ask AI answers questions from your pages and rows, with numbered citations that link to each source. Follow-up questions keep the context. Conversations are private to the person who asked. |
| **Permissions first** | Everything the AI reads goes through the same permission checks as the rest of the app: search hits, answer sources and summaries only use pages you can open, and rewriting needs edit access. |
| **Pluggable models** | Claude through the Anthropic API, any OpenAI-compatible server (hosted, or local such as Ollama or vLLM), or a built-in offline demo model that needs no key. Embeddings are configured separately, and a background worker keeps them current. |

<table>
  <tr>
    <td width="50%"><img src="docs/assets/screenshots/ai-assist.png" alt="The AI assist menu showing an improved version of the selected paragraph, with Replace selection and Insert below buttons"></td>
    <td width="50%"><img src="docs/assets/screenshots/ai-ask.png" alt="Ask AI answering a question with numbered citations and source cards"></td>
  </tr>
  <tr>
    <td align="center"><sub>Writing assist: review the rewrite, then replace or insert it.</sub></td>
    <td align="center"><sub>Workspace Q&A with citations that link to each source.</sub></td>
  </tr>
  <tr>
    <td width="50%"><img src="docs/assets/screenshots/ai-mindmap.png" alt="A mind map generated from a page of meeting notes"></td>
    <td width="50%"><img src="docs/assets/screenshots/ai-database.png" alt="A database table generated from notes, with select and date properties"></td>
  </tr>
  <tr>
    <td align="center"><sub>A mind map generated from a page of notes.</sub></td>
    <td align="center"><sub>A database generated from the same notes.</sub></td>
  </tr>
</table>

<p align="center">
  <img src="docs/assets/screenshots/ai-search.png" alt="The search dialog with keyword results and a Related by meaning section" width="900">
  <br><sub>Search finds pages related by meaning, under the keyword matches.</sub>
</p>

> The screenshots use the offline demo model, which is why its output is simple and marked "Demo model". Set
> `YMER_AI_PROVIDER=anthropic` (or `openai`) and a key to use a real model.

### Factory

The Factory turns what your team writes in Ymer into a working app, one reviewed stage at a time:
brief, architecture, build, review and delivery, and then changes to the delivered app, which go through the
same build and review into the next release.

| Feature | What you get |
|---|---|
| **Factory pages** | A new page type (🏭). Pick the pages to build from: specs, notes, requirement tables, mind maps, sketches. Sources are read with your own access, so a page you cannot open is left out. |
| **The brief** | The AI writes a brief as an ordinary document under the factory: summary, users, features by priority, constraints, out of scope, decisions and links to the sources. Edit it like any page. Rewriting keeps the earlier draft. |
| **Questions** | What the sources do not say (who uses it, where it runs, what it stores, sign-in) comes back as questions. Answer them or mark them not needed, and the next brief includes your answers as decisions. |
| **Approval** | An editor approves the brief once no questions are open. The approved text is saved as a named version, and the brief is frozen until someone reopens it. |
| **Architecture** | From the approved brief, the AI picks one of eleven stacks (static web tool, Python command-line tool, Node.js command-line tool, FastAPI JSON API, Flask + React web app, and, experimental, an Expo / React Native mobile app for Android and iOS, an Electron desktop app for Linux, Windows and macOS, a Next.js full-stack web app in TypeScript, a Go HTTP API, a Rust command-line tool and a C# ASP.NET Core API), or uses the one you choose, and designs the app: an Architecture document (stack, components, data model, interfaces, risks), a System map mind map, and a Tasks database with status, component, priority, size and dependencies, shown as a table and a board. An editor approves the plan; redesigning keeps earlier drafts. |
| **Build** | An AI agent works through the approved tasks in order. For each one it reads the files so far, writes code and tests, runs the tests in a sandbox, and marks the task Done in the Tasks database when they pass. Follow it in a live log, stop it at any time, and browse the files it wrote. A build stops at the first task it cannot finish, and the next build picks up from there. |
| **Review and release** | When a build passes, the page lists the files it added, changed and removed since the last release. An editor adds release notes and approves it as release 1, 2, 3... A release is a frozen copy, so later builds never change what was approved. |
| **Deliver** | Download a release as a zip, with a `RELEASE.md` on how to run it, a `.gitignore` and, for apps that run in a container, a `Dockerfile`, which the checks build and try before a release. Preview a web app right on the page; web apps with a server and APIs run as a live preview in their own container, at their own private address. Deploy a release with one button, hosted by your Ymer server at its own public address or on a server of your own over SSH with Docker; a failed hosted release leaves the one before it running. Over SSH the app is briefly down while the new release starts, and if that release fails Ymer starts the one before it again and its log says whether that worked. The customer's acceptance can deploy a release by itself. Push a release to a GitHub, GitLab, Bitbucket or Codeberg repository: Ymer adds one commit on top of the branch, never force-pushes, and uses your token for that push only. |
| **Change requests** | Once the plan is approved, anyone who can edit asks for changes on the factory page, with a title and details. When a source page is edited after the brief, the factory notices, shows which pages changed, and turns the edits into change requests for you. |
| **Rebuild only what changed** | Planning turns open change requests into new tasks at the end of the Tasks database. Tasks already Done stay Done, so the next build works only on the new ones, starting from the files the last build left. The review then shows what changed, and the release lists the requests it includes, also in its `RELEASE.md`. |
| **Checks (CI)** | After every passed build, the app's checks run in the sandbox: lint (ruff, TypeScript, or Node's syntax check), build (the package or site is complete; mobile apps bundle their Android JavaScript), tests, and a smoke run that starts the app or command (a desktop app opens its window on a virtual display). Each step's output is on the factory page, and every run is a row in a **Checks** database under the factory, with a chart of passes and failures per day. A release needs the checks to have passed on exactly the files it ships. When they fail, a fix task with the failing output is added to the Tasks database, so the next build repairs it; turn on auto-fix and that build starts by itself, up to three times in a row. Delivered apps get the same check scripts (`.ymer-ci/`) and a GitHub Actions or GitLab CI workflow that runs them. Mobile apps also get a debug Android APK (and an iOS simulator build on request) from that workflow, and desktop apps get installers for Linux, Windows and macOS. |
| **Skills and connectors** | The build agent can load **skills**, short versioned playbooks for planning, implementation, architecture, security review, test gaps and handoff, when a task calls for one. An admin can approve **MCP connectors** (outside tool servers such as library docs or an issue tracker) and editors turn them on per factory. Connector tools are allowlisted by the admin, every call is in the build log, what they send back is treated as data rather than instructions, and turning one off stops a running build from calling it. See [Agent runtime](docs/engineering/agent-runtime.md). |
| **Budgets** | Every workspace has a monthly token budget for builds (20 million tokens unless the server sets another default). The build step shows how much is used. Workspace owners can raise, lower or remove the limit; when it runs out, builds stop and say why. |
| **Sandbox** | Code the AI writes never runs inside Ymer. Each command runs in a throwaway container with no network and limits on memory, CPU and time: Docker on your own server (also with a read-only system, no privileges and a process limit), or a hosted Modal sandbox when the server has no Docker. Builds also have budgets for steps and tokens. In development a demo sandbox checks the files without running anything. |

<table>
  <tr>
    <td width="50%"><img src="docs/assets/screenshots/factory-brief.png" alt="A factory page with two source pages, the brief, and an answered question from the AI"></td>
    <td width="50%"><img src="docs/assets/screenshots/factory-brief-doc.png" alt="The generated brief document with features, out of scope, decisions and linked sources"></td>
  </tr>
  <tr>
    <td align="center"><sub>A factory: sources, the brief and the AI's questions.</sub></td>
    <td align="center"><sub>The brief it wrote, as an editable document.</sub></td>
  </tr>
  <tr>
    <td width="50%"><img src="docs/assets/screenshots/factory-architecture.png" alt="The architecture step: stack choices, links to the architecture, system map and tasks, and the approved plan"></td>
    <td width="50%"><img src="docs/assets/screenshots/factory-map.png" alt="The system map: the app, its components and the tasks in each"></td>
  </tr>
  <tr>
    <td align="center"><sub>The architecture step, with the plan approved.</sub></td>
    <td align="center"><sub>The system map it drew: components and their tasks.</sub></td>
  </tr>
</table>

<p align="center">
  <img src="docs/assets/screenshots/factory-tasks.png" alt="The generated task database as a board grouped by status" width="900">
  <br><sub>The plan's tasks, ready for the build stage: a database like any other, shown as a board.</sub>
</p>

<table>
  <tr>
    <td width="50%"><img src="docs/assets/screenshots/factory-build.png" alt="The build step: a passed build of six tasks and its log of files written and tests run"></td>
    <td width="50%"><img src="docs/assets/screenshots/factory-files.png" alt="The build log above a file browser showing the code the build wrote"></td>
  </tr>
  <tr>
    <td align="center"><sub>A finished build and its log, task by task.</sub></td>
    <td align="center"><sub>The files it wrote, in the file browser.</sub></td>
  </tr>
</table>

<p align="center">
  <img src="docs/assets/screenshots/factory-tasks-done.png" alt="The task board after the build, with every task in Done" width="900">
  <br><sub>After the build, every task has moved to Done.</sub>
</p>

<table>
  <tr>
    <td width="50%"><img src="docs/assets/screenshots/factory-review.png" alt="The review step: files added since the last release, release notes, and the Approve as release 1 button"></td>
    <td width="50%"><img src="docs/assets/screenshots/factory-deliver.png" alt="The deliver step: release 1 with a zip download, a live preview of the web app, and the form to push it to a git repository"></td>
  </tr>
  <tr>
    <td align="center"><sub>Review what changed, then approve it as a release.</sub></td>
    <td align="center"><sub>Download it, preview it, or push it to your repository.</sub></td>
  </tr>
</table>

<table>
  <tr>
    <td width="50%"><img src="docs/assets/screenshots/factory-change-spec.png" alt="The change step: a banner says the spec page was edited, with a button to turn the edits into change requests, above an open request"></td>
    <td width="50%"><img src="docs/assets/screenshots/factory-change-planned.png" alt="Two change requests, one asked by a person and one found in the spec edits, both planned into tasks"></td>
  </tr>
  <tr>
    <td align="center"><sub>The spec was edited after release 1, and someone asked for a change.</sub></td>
    <td align="center"><sub>Both requests, planned as new tasks.</sub></td>
  </tr>
  <tr>
    <td width="50%"><img src="docs/assets/screenshots/factory-change-build-ready.png" alt="The build step offering to build two changes, with the workspace's monthly budget below the button"></td>
    <td width="50%"><img src="docs/assets/screenshots/factory-change-release.png" alt="Release 2, which includes the two change requests, above release 1 in the earlier releases"></td>
  </tr>
  <tr>
    <td align="center"><sub>Only the new tasks are built, within the workspace's budget.</sub></td>
    <td align="center"><sub>Release 2 lists the changes it includes.</sub></td>
  </tr>
</table>

<table>
  <tr>
    <td width="50%"><img src="docs/assets/screenshots/factory-checks-failed.png" alt="Checks #3 failed: ruff finds an undefined name, a test fails and the smoke run crashes; a fix task is planned"></td>
    <td width="50%"><img src="docs/assets/screenshots/factory-checks-history.png" alt="The Checks database under the factory: one row per run with status, trigger, date and each step"></td>
  </tr>
  <tr>
    <td align="center"><sub>Checks that failed, with each step's output and the fix task they planned.</sub></td>
    <td align="center"><sub>Every run in the Checks database, with a chart view of passes per day.</sub></td>
  </tr>
</table>

<table>
  <tr>
    <td width="50%"><img src="docs/assets/screenshots/factory-agent-tools.png" alt="Change agent tools: six skills with what each is for and when to use it, two connectors with their host and approved tools, and a passed connection test"></td>
    <td width="50%"><img src="docs/assets/screenshots/factory-build-log.png" alt="A build log where the agent loads the security-review skill before working on a task"></td>
  </tr>
  <tr>
    <td align="center"><sub>Pick the skills and connectors a factory's builds may use.</sub></td>
    <td align="center"><sub>The build loads a skill when a task calls for it.</sub></td>
  </tr>
</table>

> These screenshots use the demo model and the demo sandbox, so the code is placeholder and the tests were checked
> rather than run (the checks screenshots ran in the real Docker sandbox). With `YMER_AI_PROVIDER=anthropic` and `YMER_FACTORY_SANDBOX=docker` (or `modal`) the agent
> writes real code and the tests really run. A factory can also plan and build with OpenAI, xAI, Gemini, Venice or a
> self-hosted model listed in `YMER_AI_MODELS` ([Other AI models](DEVELOPMENT.md#other-ai-models)).

### Customer portal

Customers bring an idea without becoming workspace members. An owner opens the intake form under
**Customer portal** in the sidebar and shares its link. Each idea that comes in becomes a factory under
"Customer requests", with the customer's own words as its spec page, and the customer gets a private
project page (a link only they hold, shown once; the team can replace or turn it off):

- **Follow along:** Received, Brief, Design, Build, Your review, Delivered, in plain words.
- **Shape the brief:** read it, answer the Factory's questions, and sign it off. By default the team cannot
  approve a brief until the customer has signed off that exact version (a rewritten brief needs a new sign-off).
- **Review releases:** try web apps in the sandboxed preview or as a live preview of the running app, download any release, accept it or ask for
  changes. A change request lands in the factory's change list like any other, ready to plan and build.
- **Talk to the team:** one conversation per project, with sign-offs, answers and decisions in it.

The team sees who asked, their email and the conversation in a **Customer** panel on the factory, and takes
the request on or declines it with a reason the customer reads. Customers never see the workspace's other pages,
the architecture, the build log or the code outside a release. The form has a hidden bot trap and rate limits
per address and per day; customer links are stored only as hashes.

<table>
  <tr>
    <td width="50%"><img src="docs/assets/screenshots/portal-intake-form.png" alt="The public intake form: name, email, company, the idea, goals, users, platforms, timeline and budget"></td>
    <td width="50%"><img src="docs/assets/screenshots/portal-project.png" alt="The customer's project page: progress steps, release 1 with Try it, Download, Accept and Ask for changes, the signed-off brief with answered questions, and the conversation"></td>
  </tr>
  <tr>
    <td align="center"><sub>Anyone with the link sends in an idea.</sub></td>
    <td align="center"><sub>The customer's own page: the brief, questions, releases and the conversation.</sub></td>
  </tr>
  <tr>
    <td width="50%"><img src="docs/assets/screenshots/portal-team-panel.png" alt="The Customer panel on a factory: who asked, status, link controls, the sign-off setting and the conversation"></td>
    <td width="50%"><img src="docs/assets/screenshots/portal-settings.png" alt="The Customer portal page: the intake form's settings and link, and the list of requests"></td>
  </tr>
  <tr>
    <td align="center"><sub>The team's side, on the factory.</sub></td>
    <td align="center"><sub>Form settings and every request that came in.</sub></td>
  </tr>
</table>

### Appearance

Choose System, Light, Dark, Darcula, Midnight Blue/Teal or GitHub Dark from the Theme picker at the bottom of the
workspace sidebar. On a phone, open the navigation menu to find it. System follows your device, the choice applies
to every page type (documents, canvases, charts and the Factory), and this browser remembers it across visits.

<p align="center">
  <img src="docs/assets/screenshots/theme-midnight.png" alt="A factory page in the Midnight Blue/Teal theme, with the Theme picker at the bottom of the sidebar" width="900">
  <br><sub>The Midnight Blue/Teal theme, picked at the bottom of the sidebar.</sub>
</p>

### Phones and offline

Ymer works on a phone and keeps working without a network. Install it from the browser ("Add to Home Screen" or
"Install app") and it opens like an app, full screen with its own icon.

| Feature | What you get |
|---|---|
| **Phone layout** | The sidebar becomes a slide-in menu, page actions shrink to icons, long titles wrap, and controls that only showed on hover are always visible on touch screens. Panels (comments, history) open full screen. |
| **Installable app** | A web app manifest and a service worker. The app shell is cached on first visit, so Ymer starts offline; when a new version is out, a prompt offers to reload. |
| **Offline editing** | Every document, mind map and drawing you open keeps a copy on the device (IndexedDB). Offline, those pages open and stay editable; when the connection comes back, Yjs merges your edits with everyone else's. Pages with edits that have not reached the server yet are pushed in the background, even if you closed them, and the sidebar counts them until they have. |
| **Offline reading** | The sidebar's page list and other pages' details come from the last answer the server gave, so you can find your way around. A page never opened on this device says so instead of showing an empty copy. |
| **Privacy** | Signing out deletes every offline copy and the cached responses (it warns first if edits have not synced). Signing in as someone else on the same browser deletes the previous user's copies. Sign-out needs a connection, so the server really ends the session. |

<table>
  <tr>
    <td width="50%"><img src="docs/assets/screenshots/phone-offline-editing.png" alt="Ymer on a phone with no network: the Offline badge in the header and a note that edits are saved on the device, with a line typed offline"></td>
    <td width="50%"><img src="docs/assets/screenshots/phone-offline-menu.png" alt="The phone menu while offline: the page list still shows, and the sidebar notes one page with offline edits waiting to sync"></td>
  </tr>
  <tr>
    <td><sub>Editing on a phone with no network. The edit is saved on the device.</sub></td>
    <td><sub>The page list still works offline, and the menu counts pages waiting to sync.</sub></td>
  </tr>
</table>

Offline support needs the production build (the service worker is not registered by the dev server) and HTTPS, or
localhost. Databases, comments, uploads, search and AI still need a connection; changes there wait until you are
back online.

### Foundation

| Area | What you get |
|---|---|
| **Accounts and workspaces** | Email/password sign-up, workspaces with members and roles (owner, editor, commenter, viewer). The browser's session lives in httpOnly cookies that page scripts cannot read, with CSRF protection; scripts and other API clients can still use bearer tokens. |
| **Security** | Rate limits on sign-in (per address and per account), sign-up, uploads, git pushes and the whole API. An audit log of sign-ins, member and sharing changes, deletions, uploads and Factory builds, releases and pushes, which owners read under **Activity log** in the sidebar. |
| **Permissions** | Per-page grants that inherit down the tree and can widen access for guests or narrow it for members. Every query is workspace-scoped; no access answers 404, never 403. |
| **Dev stack** | Docker Compose with Postgres 16 (pgvector and pg_trgm), Redis 7 and MinIO; a `make` target for each service, the AI worker, the Factory worker and the sandbox images; tests for backend, collab service and frontend. |

<p align="center">
  <img src="docs/assets/screenshots/activity-log.png" alt="The Activity log page listing an upload and the workspace being created, with filters for members, pages, files, Factory and workspace events" width="900">
  <br><sub>Owners see who changed what under Activity log.</sub>
</p>

## Architecture

<p align="center">
  <img src="docs/assets/architecture.svg" alt="Architecture diagram: the browser talks REST to Flask and WebSocket to the Hocuspocus collab service; collab loads and saves through Flask's internal API; Flask uses Postgres, Redis, MinIO and the AI layer; the Factory worker uses Postgres and the AI layer and runs code in a Docker sandbox" width="900">
</p>

- **Frontend** (`frontend/`): Vite, React 18, TypeScript, Tailwind CSS 4, TipTap 3, React Flow 12, Excalidraw,
  Chart.js 4, React Query, react-router 7. Themes are CSS variables chosen per palette (`src/lib/appearance.ts`).
  A Workbox service worker (vite-plugin-pwa) caches the app and recent API reads; y-indexeddb keeps each opened
  page's Yjs document on the device (`src/offline/`).
- **API** (`backend/`): Flask 3, SQLAlchemy 2, Alembic, pydantic. It is the only writer of the schema and the only place
  that decides permissions.
- **Realtime** (`collab/`): a small Hocuspocus service on Node 22. One Yjs room per page, whether the page is a
  document, a mind map or a drawing. It asks Flask whether a user may open a page and loads and saves state through
  Flask's internal API, so it never touches Postgres itself. Flask decodes each save (pycrdt) to refresh search text
  and backlinks.
- **Storage**: Postgres for everything structured (Yjs state, versions, comments, databases, full-text search),
  MinIO (any S3 API) for file bytes. Redis holds the rate limit counters.
- **AI layer** (`backend/ymer/ai/`): part of the Flask app, not a separate service. Flask proxies every model call,
  uses saved keys server-side, and applies workspace permissions to each read. Pages and database rows are
  split into chunks and embedded into pgvector; edits put the page on a queue that `make ai-worker` (`flask
  ai-worker`) drains in the background. The chat model and the embedding model are configured separately with
  `YMER_AI_*` settings.
- **Factory builds** (`backend/ymer/factory/`): queued in Postgres and run by `make factory-worker` (`flask
  factory-worker`), one build per worker. The agent talks to the model over tool use and runs code only through a
  sandbox interface with two real backends: local Docker containers (`YMER_FACTORY_SANDBOX=docker`, images from
  `make factory-images`) or hosted [Modal](https://modal.com) sandboxes (`YMER_FACTORY_SANDBOX=modal`), so the
  server needs no Docker at all.

Deeper notes on each part (routes, settings, the permission rules, how collab storage works) are in
[DEVELOPMENT.md](DEVELOPMENT.md).

## Install a release

For Windows and Linux setup, Docker commands, upgrades and troubleshooting, see the [installation guide](INSTALLATION.MD).

Releases are on the [Releases page](https://github.com/MKlolbullen/Ymer/releases). All server options run the same
Docker images (`ghcr.io/mklolbullen/ymer-api`, `-collab`, `-web`) together with PostgreSQL, Redis and MinIO, and serve
Ymer on port 8080. The first start downloads about 1 GB of images.

| You have | Download | Then |
|---|---|---|
| Debian or Ubuntu server | `ymer_<version>_all.deb` | `sudo apt install ./ymer_<version>_all.deb`. It runs as the `ymer` systemd service; settings are in `/etc/ymer/ymer.env`, and `ymerctl status` / `ymerctl logs` help. |
| Windows PC | `Ymer-Setup-<version>.exe` | Needs [Docker Desktop](https://www.docker.com/products/docker-desktop/) (WSL 2). Use **Start Ymer**, **Stop Ymer** and **Ymer settings** in the Start menu. |
| Any machine with Docker | `ymer-server-<version>.tar.gz` (or `.zip`) | Unpack it and run `./ymerctl start` (`ymerctl.ps1 start` on Windows). |
| A Ymer server already | `Ymer-Desktop-*` (`.msi`/`-setup.exe`, `.dmg`, `.AppImage`/`.deb`) | The desktop client opens your server in its own window; pick the server on first launch. |
| A Ymer server and an Android phone | `Ymer-Android-<version>.apk` | Install it (allow installs from your browser or file manager), enter the server's address on first launch. Works offline once you've opened your pages. |
| A Ymer server and an iPhone | `Ymer-iOS-<version>.ipa` (when the release has one) | Needs an Apple Developer account to sign it, or TestFlight. See [Phone apps](DEVELOPMENT.md#phone-apps-ios-and-android). |

Open http://localhost:8080 (or the server's address) and create an account. To reach Ymer from other machines, set
`YMER_PUBLIC_URL` to the address people use and `YMER_HTTP_BIND=0.0.0.0` in the settings file, then restart (the
`.deb` does this for you, using the machine's host name). For a public server, `ymerctl https ymer.example.com
you@example.com` adds HTTPS with an automatic certificate; the [production guide](docs/production.md) covers that,
backups with `ymerctl backup` / `restore`, monitoring and alerts, and `ymerctl check` before launch. AI and Factory settings go in the same file; see the bundle's
README. The bundle's Factory runs builds on Modal or in the demo sandbox; the Docker sandbox needs the development
setup below.

## Quick start (development)

From the repository root, run the local development installer with Python 3.12+, uv 0.13.12, Node.js 22.18+, npm, curl, and a running Docker engine with Compose v2.

```sh
./install.sh
```

The installer prepares the Python environment, installs both Node projects, starts the infrastructure, applies migrations, and waits for the application to respond. It preserves an existing `.env`. Press Ctrl+C to stop the application processes. Run `docker compose stop` when you also want to stop the infrastructure. For dependency installation alone, use `./install.sh --install-only`. The [development guide](DEVELOPMENT.md) covers running services individually.

Open http://localhost:5173, create an account, then a workspace. The **+** next to *Pages* creates a document,
database, mind map, drawing, folder or factory. To see live editing, sign up a second user in a private window, add them to
the workspace under *Members*, and open the same page in both windows.

AI features work out of the box with the offline demo model (`YMER_AI_PROVIDER=fake`), which needs no key and
writes simple, clearly labelled stand-in output. `.env.example` also indexes pages as they are saved, so the worker
is optional in development. To use Claude, set `YMER_AI_PROVIDER=anthropic` and `YMER_AI_API_KEY`; for an
OpenAI-compatible server (including local ones) set `YMER_AI_PROVIDER=openai`, `YMER_AI_BASE_URL` and
`YMER_AI_MODEL`. Claude has no embeddings API, so semantic search uses `YMER_AI_EMBEDDING_PROVIDER` (`fake` for a
built-in hashing embedder, or `openai` for any OpenAI-compatible embeddings endpoint). After changing the embedding
model, run `flask --app wsgi ai-reindex` (from `backend/`) to rebuild the index. Factory builds use the demo
sandbox by default. To run the code they write, pick a real sandbox and rerun the installer:

- **Docker on this machine:** `YMER_FACTORY_SANDBOX=docker`. The installer calls `make factory-images`.
- **Hosted on Modal, no Docker needed:** `YMER_FACTORY_SANDBOX=modal` plus `MODAL_TOKEN_ID` and
  `MODAL_TOKEN_SECRET` from a [Modal](https://modal.com) account (`modal token new` creates them). The installer adds
  the Modal client. Modal builds the images from `infra/factory/` on the first run and caches them; you pay Modal
  per second that a command runs. [DEVELOPMENT.md](DEVELOPMENT.md) lists every setting.

`curl localhost:5000/api/health/ready` should report `database`, `redis` and `storage` as `ok`.
`make test` runs all test suites and `make lint` the linters and type checks. `make help` lists every target.

> **Note:** on some Docker Compose versions `make infra-up` exits with an error once the one-shot `minio-init`
> container finishes, even though every service is healthy. Check with `docker compose ps` and carry on with
> `make migrate`.

## Repository layout

```
backend/     Flask API (Python package `ymer`), models, Alembic migrations, pytest suite
collab/      Hocuspocus realtime service (TypeScript, run directly by Node 22)
frontend/    React app: app shell and page tree, editor (src/editor), databases (src/database),
             mind maps (src/mindmap), drawings (src/drawing), charts (src/charts), AI (src/ai), Factory (src/factory),
             templates and import (src/templates)
infra/       Init scripts for the Compose services, and the Factory's sandbox images (infra/factory)
docs/assets/ Logo, architecture diagram and screenshots used in this README
packaging/   Release images (packaging/docker), the Compose bundle and ymerctl, the .deb and the Windows installer
desktop/     Desktop client and phone apps (Tauri); the phone apps bundle the web app with a local relay
scripts/     Release helpers: scripts/version.py keeps every package on the version in VERSION
.github/     Release workflow: a v<version> tag builds and drafts a GitHub release (see CHANGELOG.md)
```

## Living specifications and agent proposals

The workspace **Proposals** queue lets editors draft documents, databases and title changes without applying them. Reviewers can inspect Markdown or the old/new title, edit the draft, accept or reject. Accepted changes are audited; Factory can optionally submit document proposals inside its own project (`YMER_FACTORY_WORKSPACE_PROPOSALS=true`). No agent may directly modify live document content. See [Living Specs wiki](docs/wiki/Living-Specs.md).

**Specification lineage:** accepted proposals, successful Factory builds and approved releases record durable provenance. Open **Lineage** on a page or an inspected Factory run to navigate authorized relationships. Both endpoints must remain visible; proposal history requires editor access. Existing provenance is backfilled by migration 0027.

## Documentation wiki

The versioned [documentation wiki](docs/wiki/Home.md) covers the existing workspace, local AI, Factory and proposal workflows. The original screenshots and logo assets remain in `docs/assets/`.

## Roadmap

| Phase | Scope | Status |
|---|---|---|
| **0. Foundation** | Monorepo and dev stack, auth, workspaces and roles, page tree and permissions, layout shell | ✅ Done |
| **1. Collaborative documents** | TipTap + Yjs editing with presence and cursors, comments, version history, file uploads | ✅ Done |
| **2. Notebooks and databases** | Page hierarchy and backlinks, database engine (properties, rows, table and board views), relations and rollups, full-text search, sharing | ✅ Done |
| **D. Database engine v2** | Formulas, filtered rollups and rollups through two relations, weighted averages, date range / file / person-by-name properties, relational import of linked CSV/JSON tables, the `projects/` blueprints as acceptance tests | ✅ Done |
| **3. Mind maps and visuals** | Collaborative React Flow mind maps, Excalidraw drawings, chart views and chart blocks from database data | ✅ Done |
| **4. AI layer** | Pluggable LLM proxy (hosted or local models), summarize / rewrite / expand on a selection, generate mind maps or databases from notes, workspace Q&A over pgvector, background jobs | ✅ Done |
| **F1. Factory: brief** | Factory pages, source pages, AI brief with open questions, answers and approval | ✅ Done |
| **F2. Factory: architecture** | Pick a stack; generate an architecture document, a system mind map and a task database; approve them | ✅ Done |
| **F3. Factory: build** | Locked-down sandboxes, an agent loop that writes code and runs tests, a live run log and file browser | ✅ Done |
| **F4. Factory: deliver** | Review and numbered releases, zip download with packaging files (Dockerfile where it fits), isolated preview of web apps, push to a git repository | ✅ Done |
| **F5. Factory: iterate** | Change requests from reviews and from spec edits, rebuilding only the new tasks, Node.js CLI and FastAPI stacks, monthly budgets per workspace | ✅ Done |
| **C. Factory: checks (CI)** | Lint, build, tests and a smoke run on every passed build, releases gated on them, failures turned into fix tasks (optionally built automatically), a Checks history database with a chart, and GitHub Actions / GitLab CI workflows delivered with each app | ✅ Done |
| **S. Hosted sandbox** | Factory builds on hosted Modal sandboxes, from the same images, so the server needs no Docker | ✅ Done |
| **H. Hardening** | Sessions in httpOnly cookies with CSRF protection, rate limits, an audit log with an Activity log page, the Docker sandbox, MinIO uploads and git pushes checked against real services | ✅ Done |
| **T. Templates and import** | Starter sets for new workspaces, page templates, saving any page as a template, duplicating pages, Notion and Markdown import | ✅ Done |
| **M. Mobile and offline** | Phone layout, installable app (manifest, service worker), offline editing with local Yjs copies and background resync, offline start-up | ✅ Done |
| **R. Beta release** | One version for every package, Docker images on GHCR, a Compose bundle with `ymerctl`, a `.deb` with a systemd service, a Windows installer, a desktop client for Windows, macOS and Linux, all built and drafted as a GitHub release from a version tag | ✅ Done |
| **N. Native phone apps** | iOS and Android apps (Tauri) that bundle the web app and reach the server through a local relay, so they start and edit offline; Android built and signed in CI, iOS opt-in on macOS | ✅ Done |
| **A. Agent runtime, skills and MCP (first slice)** | Driver contracts and terminal states for build agents, one toolbox and policy for every tool call, six versioned skills with trigger evals, admin-approved MCP connectors per factory with audit and revocation ([details](docs/engineering/agent-runtime.md)) | In review |
| **5. Polish** | Exports, presence, public snapshots, row notes, live databases, personal dashboard, AI and Factory workbench | Release acceptance in progress — see [1.0 release candidate checklist](docs/engineering/release-candidate.md) |
| **LA-01. Local AI** | Named local inference, account selection, probes, shared embeddings, Factory model catalog | Implemented; live endpoint verification pending |
| **LS-01. Living Specs** | Durable human-reviewed document/database creation and title changes, optional Factory proposal tool | Merged; functional CI passed |
| **LS-02. Lineage** | Server-derived proposal, page, run and release provenance; visible page and run history | Implemented; verification pending |
| **SM-01. Shared memory** | Page-scoped agent memory and permission-aware context | Planned |
| **CB-01 / CB-02** | Versioned interactive blocks and isolated Factory embeds | Planned |

### Data model

Today's schema: `users`, `workspaces`, `workspace_members`, `pages` (document, database, mindmap, drawing, folder,
factory; `is_template` marks pages saved as templates), `page_permissions`, `page_links`, `document_content` and `document_versions` (Yjs state for every live
page type), `comments`, `files`, `database_properties`, `database_rows`, `database_relations` and `database_views`
(table, board, chart), and for the AI layer `ai_chunks` (text chunks with pgvector embeddings), `ai_index_queue` (pages waiting to be
re-embedded), `ai_conversations` and `ai_messages`, and for the Factory `factory_projects`, `factory_sources`,
`factory_questions`, `factory_runs`, `factory_run_events`, `factory_files`, `factory_releases`,
`factory_pushes`, `factory_changes` and `factory_ci_runs`, and `audit_events` for the audit log. Mind maps and drawings need no
tables of their own: they are Yjs documents like the rest ([DEVELOPMENT.md](DEVELOPMENT.md) describes their format).

Phase 5 adds public document snapshots, workspace presence and exports. Stage 2 introduces optional collaborative row documents (migration 0018), live database invalidations, and private per-account navigation state (migration 0019).

## Design principles

- **Yjs (CRDT) for anything collaborative.** Documents, mind maps and drawings all go through one collab service.
- **One authority.** Flask decides every permission and owns the schema; other services ask it.
- **Workspace-scoped everything.** Every read goes through a scope object filtered by workspace, and tests cover the rules.
- **Untrusted code stays out.** Code the Factory's agent writes runs only in a sandbox, never in the Ymer process,
  and model output is cleaned and capped before it is stored.
- **People approve each step.** The AI drafts; editors approve the brief and the plan before anything is built, and
  each release before it leaves Ymer. Pushes to git use a token for that push only and never rewrite history.
- **Postgres first.** pg_trgm and full-text search before adding a search engine; JSONB before a document store.
- **Swappable AI.** All model calls go behind one service, so providers or local models can be swapped.
- **Self-hosting friendly.** Every dependency has an open-source, container-friendly option.
