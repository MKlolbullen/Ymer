# ADR 0001: Codex builds through the Responses API, not the Codex CLI

- Status: accepted (roadmap YM-03-03), 2026-12-11
- Deciders: Ymer maintainers; reviewed in the pull request that adds `ResponsesAgent`
- Pinned: OpenAI Responses API (`POST /v1/responses`), function tools, `store: false`.
  Models are pinned by id in `YMER_AI_MODELS`. The Codex CLI version evaluated was
  `@openai/codex` 0.177.1 (npm, published 2026-12-11).

## Context

Roadmap YM-03-03 asks for a second build driver next to Claude, built for OpenAI's Codex
models, and for a choice between running the local Codex harness (the `codex` CLI, as
`codex exec --json` or `codex app-server`) and calling the managed API. The choice is
judged on data residency, tool control, API billing and resumability, with two hard
rules: no reuse of account tokens, and no implicit transfer of data to a cloud.

Ymer's build agents already work one way (`docs/engineering/agent-runtime.md`): the
model asks for a tool, and Ymer's toolbox checks the input against the tool's schema,
asks the run's policy, and runs it in Ymer's sandbox. That central policy is what makes
denied tools stay denied, connector output stay untrusted, and every call show up in the
run's log.

## Options

### A. The local Codex harness (`codex exec --json` / `codex app-server`)

- **Tool control: fails.** The harness is an agent of its own. It runs shell commands and
  edits files with its own tools, in its own sandbox (Seatbelt, Landlock or none, by
  flag), and asks its own approval policy. Ymer would see events after the fact; its
  toolbox, schema checks, skill and connector policy, side-effect ledger and lease fence
  would all be bypassed. A denied tool would not stay denied.
- **Credentials: fails the rule.** The harness signs in with a ChatGPT account (tokens in
  `~/.codex/auth.json`) or an API key it stores itself. Running it per build in a shared
  worker invites exactly the account-token reuse the roadmap rules out.
- **Data residency:** the harness sends the same data to OpenAI as the API does, plus
  whatever its own tools read from the working tree. Where it runs decides what it can
  read; in Ymer's worker that is more than the build's files.
- **Resumability:** sessions are files on the worker's disk (`~/.codex/sessions`), so a
  build taken over by crash recovery on another worker cannot resume them.
- **Billing:** per-account plan limits or API billing, depending on how it signed in;
  usage is reported in the event stream but not per call in a form Ymer settles.
- **Versioning:** released often (0.177.1 on 2026-12-11); its event format is
  documented but changes with it.

### B. The managed Responses API, driven by Ymer (chosen)

- **Tool control: passes.** Ymer offers its own tools as function tools and nothing else:
  no hosted shell, web search or code interpreter. Every call the model asks for comes
  back to the toolbox, which refuses unknown tools ("There is no tool called ...") and
  applies the same policy as for Claude and Chat Completions models.
- **Credentials: passes.** An API key from the environment variable named in the model
  catalog (`api_key_env`), read by the worker for each run, never stored or shown.
- **No implicit cloud transfer:** requests carry only what the other drivers send (the
  run's context, the task, tool results). Every request sets `store: false`, so no
  conversation is kept at the provider between steps; the model's reasoning comes back
  encrypted (`include: ["reasoning.encrypted_content"]`) and is sent back as it came.
  Admins who need a region or a gateway point the catalog entry's `base_url` at it
  (`provider: openai-compatible`, `api: responses`).
- **Resumability:** the conversation lives in the worker's memory for one task, as with
  the other drivers; durable state is Ymer's own (tasks, checkpoints, files). A retry or
  a takeover starts the task's conversation again from those, like any other build.
- **Billing:** API usage per call (`input_tokens`, `input_tokens_details.cached_tokens`,
  `output_tokens`), which the usage ledger records with the model version that answered
  and the catalog's price.

## Decision

Option B. The second driver is `ResponsesAgent` (`backend/ymer/factory/agent.py`), chosen
for catalog models with `"api": "responses"` (providers `openai` and
`openai-compatible`). Planning answers on such a model also go through `/responses`, with
structured output as `text.format`. The Codex CLI is not used by builds.

## What the driver supports

| | Responses driver |
|---|---|
| Function tools, several per turn | yes (`parallel_tool_calls: true`) |
| Ymer's tool policy, skills, MCP connectors | yes, unchanged |
| Usage per call, cached input | yes; missing usage is estimated by size and flagged |
| Model version that answered | yes (`model` of the answer) |
| Reasoning across steps without storage | yes (encrypted reasoning items sent back) |
| Cut-off answers | calls marked "Your reply was cut off" (`incomplete`, `max_output_tokens`) |
| Refusals | `refusal` content or `content_filter`: the task ends as refused |
| Cancellation | between steps (a stop or the time limit ends the task at the next step); a request in flight runs to its timeout, as for the other drivers |
| Streaming | no: one request per step, like Chat Completions |
| Hosted tools (shell, web search, file search, code interpreter) | never offered |
| `apply_patch` edits | no: the model writes whole files with `write_file`, as on every driver |

## Consequences

- The same frozen plan builds on Chat Completions and on the Responses API with the same
  acceptance tests (`tests/test_factory_drivers.py`), and a tool that was never offered is
  refused on both.
- A Codex model whose answers need hosted tools, or that only works inside the harness,
  is out of scope; a later ADR can revisit the harness if it gains a mode where tools are
  delegated back to the caller.
- Rollback: remove the `"api": "responses"` entries from `YMER_AI_MODELS` (or the whole
  entry) and restart. Factories that picked one get a clear error until someone picks
  another model. No migration is involved.
