# Product portability (roadmap 05)

A customer who has an app built by Ymer Factory should be able to take it away, run it
without Ymer, change it by hand, and still get the next release from Ymer without losing
those changes. This note covers what was built against roadmap phase 05
(`ROADMAP/Ymer-Complete-Roadmap.zip`, `05-portability/`), how it works, and what is left.

**Ticket ids.** The product polish work merged on 2026-12-03..05 (PRs 75-81) was tracked as
YM-05-01..09 before the roadmap gave YM-05 to portability. Those polish tickets are now
called **PP-01..PP-09** (see [ticket ids](ticket-ids.md)); YM-05-xx means portability only.

## Scope against the roadmap

Before this work none of the six tickets existed on main. Delivery already had pieces to
build on: zips and pushes with `RELEASE.md`, the stack's `Dockerfile` and CI workflow
(PRs 10-11, 22), pinned stack packs (PR 84), and a three-way merge for parallel tasks
(PR 125). A push replaced the whole branch with the release, so changes people made in
the repository were overwritten.

| Ticket | State | Where |
|---|---|---|
| YM-05-01 Product manifest | Done | `ymer/factory/handoff.py` (`product_manifest`, `validate_manifest`, `read_delivered`) |
| YM-05-02 Reproducible environment | Done, except generating lock files (see below) | `handoff.py` (dev container, README, compose, `.env.example`) |
| YM-05-03 Git ownership and import | Done | `ymer/api/factory_import.py`, `ymer/factory/git.py` (`fetch_tree`), table `factory_imports` |
| YM-05-04 Artifact storage | Done: dual-write by default, object-only behind a setting | `ymer/factory/artifacts.py`, migration 0033 |
| YM-05-05 Incremental upgrades | Done | `ymer/factory/upgrade.py`, `POST .../push/plan`, `factory_pushes.upgrade` |
| YM-05-06 Handoff bundle | Done | `handoff.py` (AGENTS.md, docs, ADR, runbook, notices, SBOM, credential gate) |

Gate 05 itself (reviewer sign-off on an exact candidate SHA) is Victor's to record in
`05-portability/GATE.md`.

## How it works

**What a delivery contains (01, 02, 06).** Every download and push adds, unless the app
already has a file of that name: `README.md` (setup, checks, run, configuration),
`.devcontainer/devcontainer.json` (image from the app's main language, features for the
others, `postCreateCommand` with the install commands), `compose.yaml` for server apps,
`.env.example`, `AGENTS.md`, `docs/ARCHITECTURE.md` (the components, and the architecture
page's text as the release's build saw it), `docs/adr/0001-stack.md`, `docs/RUNBOOK.md`
(including rollback), `THIRD_PARTY_NOTICES.md` and `docs/sbom.cdx.json` (CycloneDX 1.5,
declared direct dependencies with purls). `.ymer/product.yaml` is always written and is
Ymer's own, like `.ymer-ci/`.

The manifest (`ymer.product/v1`) names the factory, the release number, the sha256 of the
approved files (`baseline_digest`), the pinned stack pack (key, version, digest), the
setup/lint/build/test/smoke/run commands, the environment variables the code reads (names,
whether they look secret, where they are used; never values) and the docs. It is written
in YAML's JSON-compatible flow style, so any YAML parser reads it and Ymer needs no YAML
library. Repositories delivered before the manifest are read by an explicit compatibility
adapter (`release-md`), which takes the release number from `RELEASE.md`.

All of it is generated from the release alone (no clock, no server version), so the same
release always gives the same bytes. Upgrades rely on that.

**Credentials (06).** `find_credentials` checks every delivery: files that only ever hold
secrets (`.env`, private keys, `.netrc`, credential JSON) and the common shapes of keys and
tokens (private key blocks, AWS, GitHub, GitLab, Slack, Stripe live, Anthropic, OpenAI and
Google keys, tokens in URLs, registry auth tokens). A release that trips it is not
downloaded, pushed or shown in the portal (409 naming the files). The brief and other
workspace pages are never part of a delivery.

**Upgrades (05).** "Check the branch" (`POST /releases/<n>/push/plan`) fetches the branch
and plans a three-way merge per file: base = what Ymer delivered there last (the release
the branch's manifest names, packaged exactly as it was; else the last push to that
branch), ours = the branch now, theirs = the new release as delivered. Human edits,
additions and deletions that Ymer did not also change are kept; both sides' edits to one
text file are merged line by line (`git merge-file`); overlapping edits are conflicts. The
plan lists what is kept, merged, added, updated and removed, and new migration files. A
push with an unresolved conflict returns 409 with the plan; the person picks a side per
file (`resolutions: {path: "repo" | "ymer"}`) or merges in the repository and checks
again. The push passes the head it planned on (`expected_head`), and stops if the branch
moved. Binary files Ymer cannot read are left as the branch has them. Each push records
its plan summary in `factory_pushes.upgrade`.

**Imports (03).** `POST /imports/plan` and `POST /imports` read a repository at a branch or
a full commit sha (`ref`) over the same allowed hosts and one-time token as pushes, text
files only (5,000 files, 1 MB each, 30 MB in all; binaries and links are listed as
skipped). The files become the factory's working files through the same three-way merge:
base = the release the repository came from, ours = the working files (keeping unreleased
Factory changes), theirs = the repository without `.ymer-ci/`, `.ymer/` and packaging
nobody changed. Conflicts resolve per file (`factory` or `repo`). Every import is recorded
in `factory_imports`: remote, ref, resolved commit, sha256 of the files read, base
release, what was kept, skipped and resolved, who and when. The next build starts from the
imported files; a release still needs passing checks.

**Artifacts (04).** `YMER_FACTORY_RELEASE_STORE` moves release files to object storage in
stages: `db` (as before), `dual` (default: also writes one immutable JSON object per
release, named by its sha256, under `factory-releases/<workspace>/<factory>/<release>/`;
reads use the database copy; a failed upload is logged and left for backfill) and
`object` (object only; the upload is read back and checked before the release row is
written, so an interrupted upload publishes nothing). Every read goes through
`release_files`, which uses the database copy when there is one, otherwise checks that the
row's key is this release's own (workspace, factory, release, digest) and that the bytes
hash to the recorded digest. `factory_releases` gains `artifact_key`, `artifact_digest`,
`artifact_size` and `file_manifest` (path -> sha256).

Migration path: deploy (dual writes new releases), run
`flask --app wsgi factory-artifacts backfill` to upload older ones, then switch to
`object`. Rolling back is setting `dual` or `db` again: rows written in `object` mode keep
working because reads fall back to the object. `flask --app wsgi factory-artifacts sweep
--hours 24` deletes objects no release points at (a deleted factory, an upload whose
release was rolled back).

## Evidence

`backend/tests/test_factory_portability.py` (18 tests) covers each acceptance line:

- 01: the manifest validates and reads back; values, bad digests and credentials are
  refused; a pre-manifest repository is read by the `release-md` adapter.
- 02: a release pushed to a bare repository is cloned fresh, and the manifest's lint,
  build and test commands pass with only `PATH` and `HOME` set (nothing from Ymer).
- 03: an import pinned to a commit ignores a later commit, skips a binary, records
  provenance, does not take in packaging or Ymer's files, and a second import is
  `unchanged`.
- 04: a database-only release and an object-only release both download; a row pointing
  at another workspace's object and a corrupted object are refused; an upload that fails
  creates no release; dual mode keeps the database copy and backfill catches up; the sweep
  deletes only unreferenced objects.
- 05: a hand edit, a new file, a binary and a rewritten README survive release 3; both
  sides' edits to one file merge; a migration is listed; an overlapping edit blocks the
  push until a side is picked; a stale `expected_head` is refused.
- 06: the handoff files are complete and deterministic, and a release with an AWS key in
  it is not delivered.

Frontend: `frontend/src/factory/Portability.test.tsx`.

## Not done, or done differently

- **Lock files are not generated.** Generating them needs the package registries, and
  Factory sandboxes have no network. The manifest and the handoff checklist list which
  projects have no lock file, and the dev container's `postCreateCommand` creates them on
  first open. Making builds write lock files is a stack-pack change.
- **Licences in the notices** are pointers to each package's registry, not the licence
  texts: the SBOM lists declared dependencies, not resolved ones.
- The upgrade base is regenerated from the stored release. If Ymer's templates for the
  generated files change between two deliveries, an untouched generated file (say the
  README) looks hand-edited and is kept as it was rather than updated.
- Import reads public hosts over HTTPS only, the same allowlist as pushes; there is no
  "new factory from a repository" flow yet: create the factory, then import into it.
