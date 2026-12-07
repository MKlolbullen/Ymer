# Factory stack packs

A stack pack is one kind of app the Factory can build, kept as data: a folder with a
`pack.json` manifest and the files it names. The architecture stage offers every
installed pack, the build agent follows the pack's layout and runs its test command in
its sandbox image, the checks run its scripts, and a delivered release gets its files and
CI workflows. Adding a stack means adding a pack, not changing Factory code.

Code: `backend/ymer/factory/packs/` (loader, validator, catalog). Schema:
`backend/ymer/factory/packs/schema.json` (`ymer.stack-pack/v1`).

## Layout

```
<root>/<key>/<version>/
  pack.json            the manifest
  ci/                  lint.sh, build.sh, test.sh, smoke.sh and their helpers
                       (copied into the app as .ymer-ci/)
  deliver/             files added to a delivered release, RUN.md for RELEASE.md,
                       github.yml and gitlab.yml for the CI workflow
  reference/           optional: a small app that passes the pack's checks
  feature/             optional: what the demo agent writes for each task
```

The folder names inside a pack are up to the pack; the manifest names them. Every path
must stay inside the pack folder, and links are refused.

## The manifest

| Field | What it is |
| --- | --- |
| `schema` | Always `ymer.stack-pack/v1`. |
| `key`, `version` | `key` is 3-40 lowercase letters, digits and dashes; `version` a whole number. The folder must be `<key>/<version>/`. |
| `status` | `supported` or `experimental` (shown in the stack picker). |
| `name`, `summary`, `good_for`, `languages`, `delivers`, `test_command` | Shown to people and to the model. |
| `kind`, `platforms` | `web`, `cli`, `api`, `mobile`, `desktop`, `library` or `service`; and where the app runs (`web`, `android`, `ios`, `linux`, `macos`, `windows`, ...). |
| `layout` | Where the build agent puts things, so every app of the stack has the same shape. |
| `sandbox.image`, `sandbox.test` | The image builds and checks run in (no network inside), and the command the agent's `run_tests` tool runs. The command may only start allowed programs (`node`, `npm`, `npx`, `python`, `pytest`, `sh`, `cd`, `go`, `cargo`, `dotnet`) joined by `&&`. |
| `checks` | The folder with the four check scripts. |
| `deliver.files`, `deliver.run`, `deliver.ci.github`, `deliver.ci.gitlab` | What a delivered release gets. Files never overwrite one the app already has, and may not go into `.git/` or `.ymer-ci/`. |
| `preview` | `static` when a release opens in the browser as it is; `container` when its container runs as a live preview (needs `container.port`). |
| `container` | The Dockerfile the app ships (`dockerfile`, one of `deliver.files`) and how the container check tries it: `port` (and `path`, `ready_seconds`) for a server that must answer HTTP, or `args` (like `["--help"]`) for a tool that must exit 0. |
| `design` | For stacks with a user interface: `system` (`web` for CSS custom properties, `native` for a theme module), `guide` (the design guide given to the build agent, at most 8,000 characters), `starter` (app path -> pack file, added before the first task unless the app has it) and `tokens` (the starter file whose colours the design check measures). See [Design](#design). |
| `reference`, `feature` | Optional templates; `{{app}}`, `{{name}}`, `{{title}}` and `{{detail}}` are filled in. |
| `components`, `keywords` | Used by the demo planner (`YMER_AI_PROVIDER=fake`). |

## Design

A pack with a `design` section gets the design quality pass (DEVELOPMENT.md, "Design
quality of built apps"): its starter design system is added to every app before the
first task, its guide goes into every task's context, and its checks gain a **Design**
step that reads the UI for contrast, labels, names, focus styles, placeholder copy and
use of the design tokens. The built-in UI packs share one starter (`design/theme.css`,
or `design/theme.ts` for Expo) and one guide per system; a pack may bring its own, as
long as the tokens file names its colours `--color-text`, `--color-text-muted`,
`--color-bg`, `--color-surface`, `--color-accent`, `--color-on-accent`, `--color-danger`
and `--color-success` (or `text`, `textMuted`, ... in `light: {}` and `dark: {}` blocks
of a theme module). A reference app should be built on the starter: `reference_files()`
puts the starter under it.

## Trust, digests and pinning

- Packs in `backend/ymer/factory/packs/builtin/` ship with Ymer and are trusted.
- More packs can be installed from other folders: `YMER_FACTORY_PACK_DIRS=/srv/packs`.
  Each one loads only when an admin approves its exact contents:
  `YMER_FACTORY_PACK_ALLOW=go-api@1=sha256:...`. The server log names the digest to
  approve for every pack it skipped. A pack whose files change after approval is
  skipped again, and an extra pack cannot replace a built-in key and version.
- The digest is a SHA-256 over every file name and content in the pack folder.
- Planning a factory pins `{key, version, digest}` on it (`factory_projects.stack_pack`,
  migration 0021). Each build copies the pin into its context; the checks after it, any
  auto-fix build and the release record that same pin (`factory_ci_runs.stack_pack`,
  `factory_releases.stack_pack`). So a newer installed version never changes the
  scripts a build is checked with, the files a release delivers or its preview.
- A pinned pack that is missing, or whose files changed (on disk too, while the server
  runs), stops the build, checks or delivery with a clear message. An unknown stack key
  is an error, never swapped for another stack.
- Factories planned before packs pin the newest pack on their first build. Releases and
  check runs from before 0021 have no pin and use the newest pack of their stack.
  Designing the architecture again pins the newest pack.

## Adding a pack

1. Copy the closest built-in pack to `<key>/1/` and edit `pack.json`.
2. Write the sandbox image (`infra/factory/<key>.Dockerfile` for built-in packs; any
   image the sandbox can pull for others). Builds have no network, so the image carries
   every tool and package the checks and tests need.
3. Write the four check scripts so they pass on the reference app, and the delivered CI
   workflow so it runs the same scripts.
4. For a built-in pack, add it to `make factory-images` and test it with real Docker:
   `pytest tests/test_live_services.py -k docker` (a whole build, checks, release and push per stack).

## Rolling back

Built-in packs are code: revert the commit. For an installed pack, remove its folder or
its `YMER_FACTORY_PACK_ALLOW` entry; factories pinned to it stop at their next build
with a message saying the pack is not installed, and designing the architecture again
moves them to another pack. Migration 0021 only adds nullable columns, so downgrading
it loses nothing but the pins.

## The built-in packs

| Pack | Status | Runs on | Checks in the sandbox | Built by the delivered CI |
| --- | --- | --- | --- | --- |
| `static-web`, `python-cli`, `flask-react`, `node-cli`, `python-api` | supported | web, server, terminal | see DEVELOPMENT.md; version 2 of the last four adds the container check, and `flask-react`@2 and `python-api`@2 preview live; `static-web`@2 and `flask-react`@3 add the design system and check | the same checks |
| `expo-mobile` | experimental | Android, iOS | tsc, offline Android JS bundle (`expo export`), Jest, a smoke render of `App` | a debug APK on every push; an iOS simulator build when run by hand |
| `electron-desktop` | experimental | Linux, Windows, macOS | syntax, package and page check, `node --test`, the app's window opening under Xvfb | unsigned AppImage and .deb, Setup .exe and .dmg |
| `nextjs-web` | experimental | web | `tsc`, `next build`, Vitest, `next start` serving `/` and `/api/health` | the same checks; a Dockerfile |
| `go-api` | experimental | server (one static binary) | gofmt and `go vet`, `go build`, `go test`, the server answering `/health` | the same checks; a distroless Dockerfile |
| `rust-cli` | experimental | Linux, Windows, macOS | `cargo fmt` and clippy, `cargo build`, `cargo test`, `--help` and `--version` | the same checks, then release binaries for all three systems |
| `dotnet-api` | experimental | server | `dotnet format`, `dotnet build -warnaserror`, `dotnet test` (xUnit), the API answering `/health` | the same checks; a Dockerfile |

Version 2 of `expo-mobile`, `electron-desktop` and `nextjs-web` adds the design system,
guide and check; their reference apps are built on it.

The two new packs are experimental because their native builds (Gradle, Xcode,
electron-builder) only run in the delivered CI and have not run there yet, and because
their sandbox has a fixed set of npm packages: an app that needs a navigation library or
local storage cannot be built until the image carries it.

The language packs (`nextjs-web`, `go-api`, `rust-cli`, `dotnet-api`) were chosen to
cover what customers most often ask for beyond Python and plain JavaScript: a modern
TypeScript web app, and back ends and tools in Go, Rust and C#. Their whole flow (build,
checks, release and git push) passes with real Docker, but they stay experimental until
a real-model eval run has built their sample ideas, and until their delivered CI has run
on GitHub and GitLab. Like the mobile and desktop packs, each can only use the libraries
its image carries (listed in its `layout` and in `infra/factory/README.md`): an app that
needs another one needs a new image and pack version first.
