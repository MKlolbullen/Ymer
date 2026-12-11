# Changelog

Ymer's version lives in `VERSION` and is copied into every package by
`python scripts/version.py set <version>`. Pushing a `v<version>` tag builds the
release (see [Releasing](DEVELOPMENT.md#releasing)). The release workflow takes
its notes from the section below whose heading names that version, so add one
before tagging. If the section is missing or empty, GitHub generates the notes.

## [Unreleased]

- **Independent review before every release:** after a build's checks pass, a **test evaluator** runs the tests in a fresh sandbox and judges whether they really test what was asked (deleted or weakened tests count against it), and an independent **reviewer** reads the change since the last release against the brief for bugs, security problems and claims the code does not back up. Each works in its own conversation with read-only tools; the build agent cannot review or approve its own work. A rejection blocks the release, and its findings become a fix task for the next build. The Checks panel shows each verdict, the model that gave it and its findings. Their tokens count in the workspace's monthly budget. `YMER_FACTORY_REVIEW_MODEL` picks another model to judge with, `YMER_FACTORY_RELEASE_SEPARATE_APPROVER=true` makes another editor approve a release than the one who started its builds, and `YMER_FACTORY_REVIEW=false` turns the review off. See [Parallel builds, review roles and scaling](docs/engineering/parallel-builds.md).
- **Safer under load:** a task can be merged only once per build and two Release clicks make one release, even with several workers. `flask --app wsgi factory-bench` measures queue latency, attempt sizes and failure rates with concurrent workers; on the measured loads a workflow engine such as Temporal is not needed.
- **Customers own what Ymer builds:** every download and push of a release now carries what a new owner needs without Ymer: a product manifest (`.ymer/product.yaml`: release, digest of the approved files, stack, commands, the environment variables the app reads), a dev container, a README with setup and check commands, `compose.yaml` for server apps, `.env.example`, `AGENTS.md`, architecture docs, an ADR, a runbook, licence notices and an SBOM. A release whose files look like they hold a key or token is not handed out. **Pushing no longer overwrites the repository:** "Check the branch" shows how a release lands, keeps changes people made there, merges edits to the same file, lists new migrations, and asks which side to keep where both changed the same lines. **Import from a repository** brings hand-made changes (a branch, or a pinned commit) back into the factory with a record of where they came from. Release files can live in object storage (`YMER_FACTORY_RELEASE_STORE`, migration 0033). See [Portability](docs/engineering/portability.md). The older product polish ids YM-05-01..09 are now PP-01..09 ([ticket ids](docs/engineering/ticket-ids.md)).
- **Customer portal emails:** with an SMTP server set (`YMER_SMTP_HOST` and `YMER_SMTP_FROM`, the same settings as alert emails), customers get their private project link by email when they send a request, and hear when the team takes it on or declines it, writes to them, has a brief ready to sign off, a release ready to try, or their app goes live. The team (the workspace's owners, or a team address set under **Customer portal**) hears when a request comes in and whenever a customer writes, answers a question, signs off, accepts a release or asks for changes. A new link made in the Customer panel is emailed to the customer, and customers who lost their link can get a new one by email at `/portal`. Mail goes through a durable outbox and is retried when the SMTP server is down; sent messages keep no body. Test the settings with `flask --app wsgi send-email --test you@example.com`. Without SMTP settings nothing changes.
- **Parallel Factory builds:** a build now builds independent tasks side by side instead of strictly one after another. Each build runs a frozen, numbered version of the task plan; a dependency on a task that does not exist, or tasks that depend on each other in a circle, are refused before the build starts. Each task works in its own copy of the files, and its changes are merged into the app when it finishes (tested again if other tasks changed the files meanwhile). A task whose changes clash with another's is started again on the newer files, then stops for a person. A blocked task now stops only the tasks that need it. The Build section shows the plan as steps, with what each task is waiting on. `YMER_FACTORY_PARALLEL_TASKS=1` builds one task at a time as before. See [Parallel builds](docs/engineering/parallel-builds.md).
- **Agent runtime, skills and MCP connectors:** Factory build agents now run through one runtime: typed driver contracts with declared capabilities, a single toolbox that checks and allows every tool call, and named end states for each task. The build agent can load six versioned **skills** (planning, implementation, architecture, security review, test gaps, handoff) when a task calls for one, and `factory-skill-eval` measures whether a model loads the right ones. Admins can approve **MCP connectors** in `YMER_MCP_SERVERS` (tools allowlisted by name or read-only), editors turn them on per factory under **Change agent tools**, every call is logged on the build, connector output is treated as data, and turning a connector off stops a running build from calling it. `YMER_FACTORY_SKILLS=false` restores the previous behaviour. See [Agent runtime](docs/engineering/agent-runtime.md).
- **One-step deploy of built apps:** pick once where a factory's app lives, then deploy any release with one button (or by itself when the customer accepts it in the portal). **Hosted by this server** serves it at its own public address under `YMER_DEPLOY_DOMAIN`: static web apps straight from their files, server apps in their own always-on container with a data volume. **Your own server** builds and runs it with Docker over SSH, with a key Ymer makes and keeps encrypted and the server's host key pinned. A new release takes over only once it answers, so a broken one never replaces a working one; deploying an earlier release rolls back. The portal shows the customer where their app is live. See [One-step deploy](DEVELOPMENT.md#one-step-deploy).
- **Designed apps from the Factory:** web, desktop and mobile apps now start from a design system (colour, type, spacing and shape tokens with light and dark palettes, and ready styles for headers, cards, forms, buttons, tables, alerts and empty states), the build agent follows a design guide (layout, every view's loading, empty and error states, accessibility, real copy), and the architecture sets a design direction for each product (personality, accent colour, key screens). A new **Design** check fails apps with unreadable colours, unlabelled inputs, nameless buttons, missing alt text, removed focus outlines, placeholder text or colours outside the design system, and blocks their release until fixed. New pack versions: `static-web`@2, `flask-react`@3, `nextjs-web`@2, `electron-desktop`@2, `expo-mobile`@2.

## [1.0.0-rc.3] - 2026-12-08

- **Releases complete again.** Pushing a version tag ends in a draft release with every installer, as it did up to 0.1.0. Three things had stopped that:
  - The secret scan that gates a release failed on three old findings that are not secrets. They are now listed one by one, by exact commit and line, in `scripts/security/secret-baseline.txt`; anything new still fails.
  - Android builds failed when Maven Central rate-limited the build runner. Gradle now asks Google's mirror of Maven Central first.
  - A release needed an Android signing key and a Windows signing account before it would publish anything. Both are now used when they are set up, and are otherwise left out: Windows installers are then unsigned, Android packages carry a one-off test key, and the release notes say so. Set the repository variable `YMER_REQUIRE_SIGNED_RELEASE=true` to refuse such a release.
- **Every installer is tried before it is published.** The desktop `.deb`, `.AppImage` and `.rpm` are installed in clean containers and must open their window; the Windows setup `.exe` and `.msi` are installed and started; the macOS disk image is opened and the app started; the Android `.apk` is installed and started on an emulator.
- **macOS:** the desktop client is signed ad hoc, so Apple Silicon Macs no longer call the downloaded app damaged. It is still not notarized: right-click the app and choose **Open** the first time.
- **Releases made on the GitHub Releases page work.** Creating a release there creates the tag; the workflow now adds the files to that release instead of failing because it already exists.
- **Internal test builds** work while the repository is public: they stay a draft release that only collaborators can open.

## [1.0.0-rc.1] - 2026-12-06

- **Other AI models for Factory builds:** builds run on OpenAI, xAI, Gemini, Venice and self-hosted OpenAI-compatible models (Ollama, vLLM), not only Claude. The server lists the models it offers in `YMER_AI_MODELS`, each factory picks one for planning and one for building, **Check it can build** tests a model's tool calling, and `factory-eval --model` with `factory-eval-compare` measures models side by side. Claude stays the default. See [Other AI models](DEVELOPMENT.md#other-ai-models).
- **Four more Factory stacks (experimental):** a full-stack Next.js web app in TypeScript, a Go HTTP API, a Rust command-line tool with release binaries for Linux, Windows and macOS, and a C# ASP.NET Core API on .NET 10. Each comes with a sandbox image, a reference app, its checks, a Dockerfile and CI workflows, and two sample ideas in the Factory eval. See [stack packs](docs/engineering/stack-packs.md).
- **Live previews and container checks:** the checks now build the Dockerfile a web app, API or command-line tool ships with and try it (the server must answer, the tool must run), and a failure blocks the release like any other check. Flask + React and FastAPI releases open as live previews: the app runs in its own container at its own private address, for the team on the factory page and for the customer in the portal, and stops by itself when nobody uses it. Set `YMER_PREVIEW_DOMAIN` (production) or `YMER_FACTORY_PREVIEW_URL` (development).
- **Customer portal:** a public intake form per workspace turns customers' ideas into factories, and each customer follows their project on a private page without a Ymer account: answer the brief's questions, sign the brief off, try and download releases, accept them or ask for changes, and talk to the team. See the README's "Customer portal".

## [0.1.0] - 2026-11-28

- **Production on one Linux VM** ([guide](docs/production.md)):
  - HTTPS with automatic Let's Encrypt certificates through Caddy: `ymerctl https <domain> <email>`, or `YMER_DOMAIN` with `ymerctl init`.
  - `ymerctl backup` puts a database dump and every stored file in one archive, optionally encrypted (`YMER_BACKUP_PASSPHRASE`) and copied to any S3-compatible bucket (`YMER_BACKUP_S3_*`). `ymerctl restore` checks the archive, takes a safety backup and replaces all data. The `.deb` backs up daily with `ymer-backup.timer`; `ymerctl update` backs up first.
  - Monitoring (`YMER_MONITORING=true`): Prometheus metrics from the API (`/metrics`, internal only) and collab service, Postgres, MinIO and host exporters, 15 alert rules sent through Alertmanager to Slack, a webhook or email, and a Grafana "Ymer overview" dashboard.
  - JSON logs (`YMER_LOG_FORMAT=json`) with an `X-Request-ID` that follows each request from Caddy to the API.
  - `ymerctl check` lists what still stands between a server and production.

- **Phone apps:** Ymer for Android (`.apk`, `.aab`) and iOS (`.ipa`, opt-in build on macOS). They bundle the web app and reach your server through a small relay inside the app, so they start and edit offline, even after a restart. Pick the server on first launch; **Change server** is in the sidebar.

- Private installations can disable public sign-ups with `YMER_REGISTRATION_ENABLED=false` and create individual accounts with `flask --app wsgi create-user`. Registration stays open by default.
- The [installation guide](INSTALLATION.MD) covers private Vultr hosting and setting up two owners with equal workspace permissions.
- Release checks exercise both registration modes against the packaged server bundle. The private check verifies that a third sign-up is rejected and both provisioned owners can independently rename their shared workspace.

## [0.1.0-beta.1] - unreleased

The first beta. Everything in the README's "What works today" is in it:

- **Collaborative documents:** live editing with cursors over Hocuspocus, comments, version history, file uploads to S3-compatible storage.
- **Notebooks and databases:** table, board and chart views, relations, rollups (filtered and two-step), formulas, backlinks and full-text search.
- **Mind maps, drawings and charts** as pages and as blocks inside documents.
- **Templates and import:** workspace templates, Notion and Markdown import with relations kept.
- **AI layer:** writing assist, ask your workspace, semantic search, AI-built databases and mind maps (needs an Anthropic API key).
- **Factory:** brief, architecture, build in a Docker or hosted (Modal) sandbox, checks (lint, build, tests, smoke), review, delivery to GitHub or GitLab, and iterating on a built app.
- **Phones and offline:** installable PWA that keeps editing offline and resyncs.
- **Hardening:** httpOnly cookie sessions with CSRF, rate limits and an activity log.

Installers, new in this beta:

- **Docker images** `ghcr.io/mklolbullen/ymer-api`, `-collab` and `-web` for amd64 and arm64.
- **Server bundle** (`ymer-server-<version>.tar.gz`/`.zip`): Docker Compose with PostgreSQL, Redis and MinIO,
  a single port (8080), generated secrets and `ymerctl` (start, stop, status, logs, update).
- **Debian/Ubuntu package** (`ymer_<version>_all.deb`): the bundle as the `ymer` systemd service.
- **Windows installer** (`Ymer-Setup-<version>.exe`): the bundle with Start menu shortcuts, on Docker Desktop.
- **Desktop client** (`Ymer-Desktop-*`): a Tauri app for Windows, macOS and Linux that opens a Ymer server.

Known gaps: the installers and the desktop client are not code-signed yet, so Windows SmartScreen and macOS
Gatekeeper warn on first launch (on macOS, right-click the app and choose Open). The bundle's Factory cannot use
the Docker sandbox. Pushes to GitHub/GitLab and a real Claude key are untested in automated runs.
