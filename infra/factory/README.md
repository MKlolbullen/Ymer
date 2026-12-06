# Factory sandbox images

Builds run the code the AI writes inside these images, one throwaway container per
command, with no network (see `backend/ymer/factory/sandbox/docker.py`). Build them once
with `make factory-images`, then set `YMER_FACTORY_SANDBOX=docker`.

With `YMER_FACTORY_SANDBOX=modal` the same Dockerfiles are built by Modal instead, on
the first run of each stack, so no local Docker is needed. Keep each file self-contained
(no `COPY` from this folder), since Modal builds it without a build context.

| Stack | Image | Test command |
| --- | --- | --- |
| static-web | `ymer-factory/static-web:1` | `node --test 'tests/**/*.test.mjs'` |
| python-cli | `ymer-factory/python-cli:1` | `python -m pytest -q` |
| flask-react | `ymer-factory/flask-react:1` | `cd backend && python -m pytest -q` |
| node-cli | `ymer-factory/node-cli:1` | `node --test 'tests/**/*.test.mjs'` |
| python-api | `ymer-factory/python-api:1` | `python -m pytest -q` |
| expo-mobile | `ymer-factory/expo-mobile:1` | Jest with jest-expo (`/opt/ymer/run-tests.sh`) |
| electron-desktop | `ymer-factory/electron-desktop:1` | `node --test 'tests/**/*.test.mjs'` |
| go-api | `ymer-factory/go-api:1` | `go test ./...` (`/opt/ymer/run-tests.sh`) |
| rust-cli | `ymer-factory/rust-cli:1` | `cargo test -q` |
| dotnet-api | `ymer-factory/dotnet-api:1` | `dotnet test App.slnx` |
| nextjs-web | `ymer-factory/nextjs-web:1` | Vitest (`/opt/ymer/run-tests.sh`) |

The mobile and desktop images keep their npm packages in `/opt/ymer/node_modules` (Expo,
React Native, Jest and TypeScript; Electron with Xvfb). The check scripts link it into
the app as `node_modules`, since the sandbox cannot run `npm install`. They are larger
(about 1.2 and 1.5 GB) and take a few minutes to build.

The language images carry what their stack may use, ready offline: Go's standard library
with a warm build cache (copied to `/tmp` by the image's entrypoint and by the check
scripts, because the sandbox's `/tmp` cannot run programs and the root is read-only);
Rust with rustfmt, clippy and the crates clap, serde, serde_json and anyhow in Cargo's
registry; the .NET 10 SDK with Microsoft.Data.Sqlite, xUnit and
Microsoft.AspNetCore.Mvc.Testing restored into `/opt/ymer/nuget`; and Next.js, React,
better-sqlite3, Vitest and TypeScript in `/opt/ymer/node_modules`. Builds that load native
code (Go test binaries, .NET's SQLite) keep their temporary files in the app folder
(`.ymer-tmp/`). Each is 1-1.6 GB.

Because there is no network inside the sandbox, a build can only use the packages baked
into its image. Add a package here (and bump the tag in the stack pack's `pack.json`,
under `backend/ymer/factory/packs/builtin/`) when a stack needs it. See
[docs/engineering/stack-packs.md](../../docs/engineering/stack-packs.md).

## Checks

The same images run each app's checks (each pack's `ci/` folder): lint,
build, tests and a smoke run, one `sh .ymer-ci/<step>.sh` per container. The Python
images carry `ruff` for the lint step. Images built before ruff was added still work:
lint then falls back to a syntax check, and says so in its output. Run
`make factory-images` again (or push the images to your Modal registry again) to get the
full lint.
