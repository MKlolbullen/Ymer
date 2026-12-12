# Agent runtime, skills and MCP connectors

This is the first slice of roadmap phases **YM-03 (universal agent runtime)** and
**YM-06 (skills, plugins and MCP)** from `ROADMAP/Ymer-Complete-Roadmap.zip`. It changes how
a Factory build talks to its model and calls tools; it does not change what a build
produces when nothing new is turned on.

## What is in this slice

| Roadmap ticket | What exists now | Where |
|---|---|---|
| YM-03-01 Driver protocol | Typed contracts: `Capability`, `SessionSpec`, `AgentTurn` with `Usage`, `ToolCall` / `ToolResult`, the `Driver` protocol, and the `Outcome` terminal states of a task (`done`, `blocked`, `stopped`, `out_of_steps`, `out_of_budget`, `no_progress`, `refused`, `error`). Provider ids stay opaque and are never used as run, task or file keys. | `backend/ymer/factory/runtime/protocol.py` |
| YM-03-02 Wrap the current paths | Claude (`AnthropicAgent`), OpenAI-style Chat Completions (`ChatCompletionsAgent`) and the demo agent are drivers behind `ProviderDriver`. Each declares its capabilities; a build that needs one a driver lacks fails with `UnsupportedFeature` before the first request. The old constructors still work. | `backend/ymer/factory/agent.py` |
| (central tool policy) | Every tool a build can call is a `Tool` with a source (builtin, skill, connector) and an effect (read, write, exec, control, external read, external write) in one `Toolbox` per run. Drivers only see definitions; every call comes back to the toolbox, which checks the input against the tool's JSON Schema, asks the run's policy (the gate), and only then runs it. | `backend/ymer/factory/runtime/toolbox.py`, `run_tools.py`, `schema.py` |
| YM-06-01 Canonical skill registry | Versioned `SKILL.md` playbooks with a contract in front matter (trigger, inputs, outputs, stop condition) and an `evals.json` of trigger cases each. Six ship with Ymer: planning, implementation, architecture, security-review, test-gaps, handoff. | `backend/ymer/factory/skills/` |
| YM-06-05 / 06-06, client side | Admin-approved MCP servers (`YMER_MCP_SERVERS`) that a factory can turn on for its builds. Tool allowlists, untrusted-output wrapping, an audit line per call, and revocation that applies to the next call of a running build. | `backend/ymer/factory/mcp/` |

The second slice finishes YM-03:

| Roadmap ticket | What exists now | Where |
|---|---|---|
| YM-03-03 Codex adapter spike | ADR: Codex builds go through the managed Responses API with Ymer's own tools; the Codex CLI harness is not used (it runs its own tools past Ymer's policy and signs in with account tokens). | `docs/engineering/adr/0001-codex-driver.md` |
| YM-03-04 Second driver | `ResponsesAgent`: function calling over `/responses` with `store: false` and encrypted reasoning sent back, usage and model version per call, cut-off, refusal and failure handling. Tool calls go through the same toolbox as every driver. The same frozen plan builds alike on Chat Completions and Responses; a tool never offered is refused on both. | `backend/ymer/factory/agent.py`, `tests/test_factory_drivers.py` |
| YM-03-05 Provider configuration | A project default (`default`) and per-role overrides for `plan`, `build` and `review`. Catalog entries gain `api`, `tools` (false: plans only) and `price`. The picker shows each model's capabilities and price and will not offer a model without tools for build or review; that is also refused when saved. Keys stay named by environment variable and are never sent to the browser. | `backend/ymer/factory/ai_choice.py`, `backend/ymer/ai/catalog.py`, `frontend/src/factory/Models.tsx` |
| YM-03-06 Usage accounting | The `ai_usage` ledger: every model call of a build or review role reserves tokens against the run's cap and the workspace's monthly budget under a row lock, then is settled with input, cached and output tokens, the model version, the cost at the catalog's price and that price's source. Unknown prices are NULL and reported as unknown. | `backend/ymer/factory/usage.py`, migration 0037 |

Still open on the roadmap: vendor packaging of the skills for Claude Code and Codex
(YM-06-02), Ymer as an MCP server for outside agents (YM-06-03/04), and workspace-written
skills.

## How a build uses it

1. **Queueing** (`POST .../factories/<id>/runs`) stores in the run's context the full
   text, version and digest of each skill the factory uses, and the connector ids it
   turned on. Retries, crash recovery and auto-fix builds reuse exactly that.
2. **Starting**: `RunTools` builds the toolbox: the seven built-in tools, `use_skill`
   when the run has skills, and the approved tools of each connector (it connects,
   initialises and lists tools; a connector that is down is logged and skipped, and the
   build goes on without it).
3. The run's context (cached by drivers that cache) gains a `<skills>` index (one line per
   skill: name, description, "use when") and, with connectors, the rules for their output.
   The system prompt is unchanged.
4. **Each tool call** goes through `Toolbox.call`: schema check, gate, handler. Skill
   loads and connector calls are logged as `skill` and `connector` events on the run; the
   run's JSON reports `agent.skills_used` and `agent.connector_calls`.

With skills turned off and no connectors, the tool list and prompts are exactly those of
1.0.0-rc.1.

## Skills

```
backend/ymer/factory/skills/builtin/security-review/
  SKILL.md      front matter: name, version, description, when, inputs, outputs, stop, default
  evals.json    {"cases": [{"task": ..., "detail": ..., "use": true|false}, ...]}
```

- Every skill needs at least one case that should load it and one that should not.
  `flask --app wsgi factory-skill-eval [--model id] [--only a,b] [--out file]` asks a real
  model, one turn per case, which skills it would load, and scores each skill.
- Admins add skill folders with `YMER_FACTORY_SKILL_DIRS` (comma separated). A bad skill
  or a name clash stops the server at start.
- A factory follows the server's default skills (those with `default: true`) until an
  editor picks a list under **Change agent tools**.
- `YMER_FACTORY_SKILLS=false` turns skills off for every build.

## MCP connectors

```bash
export DOCS_MCP_AUTH="Bearer ..."
export YMER_MCP_SERVERS='[
  {"id": "docs", "label": "Library docs", "url": "https://mcp.example.com/mcp",
   "headers_env": {"Authorization": "DOCS_MCP_AUTH"}, "tools": "read_only"},
  {"id": "issues", "label": "Issue tracker (read)", "url": "https://issues.example.com/mcp",
   "tools": ["search_issues", "get_issue"]}
]'
```

- `tools` is required and is the admin's approval: tool names, or `"read_only"` for the
  tools the server annotates `readOnlyHint: true`. That annotation is the server's own
  claim, so list tools by name for any server you do not control. Other tools are never
  shown to the agent, and calling one by name is refused as an unknown tool.
- https only, unless `allow_http: true` (a server on a private network). Redirects are not
  followed. Header values come from environment variables, never from the list, the
  database, logs or the browser. A missing variable stops the server at start.
- The client speaks MCP Streamable HTTP, protocol 2025-11-25 (2025-06-18 and 2025-03-26
  are accepted), JSON or SSE answers, at most 2 MB each. The connector's `timeout` covers
  the whole exchange, and an SSE answer is read only up to the event that answers the
  request. It was checked against servers built with the official Python SDK 1.30.0 and
  2.3.0, in both answer modes.
- A server's own error text never reaches the browser, the run log or the model: Ymer
  reports the HTTP status or JSON-RPC error code in its own words, because a server could
  echo a header value or instructions there.
- Tool lists are read up to 200 tools or 10 pages. A longer catalog is flagged in the
  connector check and the build log, since an approved tool past that point is missing.
- Calls run in the worker, not the sandbox. Their events record tool identity, read/write
  effect, authorization rule and outcome, without argument values or response bodies.
  A write with an uncertain result stops the build for human reconciliation. Successful
  write responses still have a bounded, redacted replay record; it is not a general
  connector event log. Older retained events are not retroactively scrubbed.
- What a connector returns reaches the model inside `<connector_output>`, with any
  closing tag in it escaped, and a note that it is data from an outside service.
- A connector's tool names, descriptions and input schemas also come from the server and
  reach the model as tool definitions (descriptions are cut at 1,000 characters). They
  cannot add tools or permissions, but approve only servers whose descriptions you trust.
- The factory's choice is read again before every connector call: turning a connector
  off on the factory page refuses the running build's next call.
- Before each connector call the worker checks it still holds the run's lease, so a
  worker whose build was taken over by crash recovery cannot reach outside services.
- `GET /api/ai/connectors` lists connectors (id, label, host, tool rule).
  `POST /api/ai/connectors/<id>/check` connects and says which tools builds may call.
  `PUT /api/workspaces/<ws>/factories/<id>/agent-tools`
  `{"skills": [names] | null, "connectors": [ids]}` (editor) picks a factory's tools.
  Leaving out `skills` keeps the current skill choice.

## Measuring

`flask --app wsgi factory-eval --skills none` runs the sample ideas without skills, so a
real-model run with and without them can be compared with `factory-eval-compare`. Each
idea's result lists the skills its builds loaded and how many connector calls they made.
The fake-model eval in CI is unchanged (22/22, same token counts).

## Rollback

- Skills: `YMER_FACTORY_SKILLS=false`. Builds get the 1.0.0-rc.1 tool list and prompt,
  including builds queued before the switch, and factories keep their skill choice for
  when skills are turned on again.
- Connectors: remove an entry from `YMER_MCP_SERVERS` (or empty it) and restart. A
  factory that had it on simply no longer gets it.
- Migration 0029 only adds the nullable `factory_projects.agent_tools` column; its
  downgrade drops it.

Packaging the skills for Claude Code and Codex (YM-06-02), Ymer's own MCP server
(YM-06-03) and its governed write tools (YM-06-04) are in
[skills-and-mcp-gateway.md](skills-and-mcp-gateway.md).

## Models per role (YM-03-05)

`PUT /api/workspaces/<ws>/factories/<id>/ai-models` takes
`{"default": id|null, "plan": id|null, "build": id|null, "review": id|null}` (editor).

- `default` is the project's own default: every role without a pick of its own uses it.
- With nothing picked, roles behave as before: the person's own model, else the server
  default; the review roles use `YMER_FACTORY_REVIEW_MODEL`, else the build's model.
- A factory's `review` pick (or its project default) now comes before
  `YMER_FACTORY_REVIEW_MODEL`.
- A catalog model with `"tools": false` can be picked for `plan` only. Saving it for
  `default`, `build` or `review` answers 422, so a build never finds out at start.
- `GET /api/ai/models` and the factory's `ai.options` list, per model, `capabilities`
  (from its driver: tools, parallel_tools, prompt_cache, thinking, usage, streaming),
  `tools`, `api` (when `responses`) and `price` (or null). Never a key, a variable name
  or a self-hosted URL.

## Usage ledger and reservations (YM-03-06)

Each model call of a build task or a review role:

1. **Reserves** before it is sent: at least `YMER_FACTORY_CALL_RESERVE_TOKENS` (20,000),
   or 1.25 times what the conversation's last turn cost, capped at what is left. The
   reservation takes a row lock on the workspace, adds up this month's used tokens and
   every open reservation (in one statement), and refuses when nothing is left: the
   build ends out-of-budget, the review role gives no verdict. When tokens are left but
   other running calls hold them all, a build task waits for those to settle and tries
   again (still stopping for a stop or the time limit) instead of ending. The run's own
   cap is checked the same way against the run's tokens and its open reservations.
2. **Settles** when the model answers, under the same workspace lock and in the same
   transaction that adds the tokens to the run: input, cached input, output, the weighted total the budgets count, whether the
   provider reported usage (estimated by size when not, never zero), the model version
   that answered, and `cost_usd` at the catalog's price with its `price_source`.
3. **Releases** when the call fails, unless the provider reported what the failed call
   used (a refusal can): that is settled and counted. A run that ends releases what it
   still holds; a reservation a crashed worker left stops counting after
   `YMER_FACTORY_RESERVATION_TTL_SECONDS` (1,800), and never sooner than four model
   request timeouts plus ten minutes, so a slow live call is never counted out.

Reservations decide which calls may start: no two calls can reserve the same remaining
tokens. They do not cap what a call uses, so calls running side by side can together use
more than the limit, each by what it used beyond its own reservation. Prices: catalog `price` per model, and
`YMER_AI_DEFAULT_PRICE` for the server's default model (same JSON). A person's own key,
and any model without a price, has an unknown cost: `cost_usd` is null, and totals with
such calls say `cost_complete: false` ("at least $X" in the UI).

Where it shows: `run.usage` on every build (calls, tokens, cost, unpriced and estimated
calls), and `budget.reserved` plus `budget.usage` (per model: calls, tokens, cost,
versions, price sources, roles) on the factory's budget line, under
**Usage by model this month**. Planning answers (brief, architecture, change requests)
are single requests outside the build budgets and are not in the ledger.

Rollback: there is no switch for the ledger itself; it only adds rows and checks budgets
that already existed. `YMER_FACTORY_CALL_RESERVE_TOKENS` controls how many calls are let
in at once near a limit: a higher floor lets fewer calls run side by side on what is
left. It does not stop a call while any tokens remain (a call reserves what is left, even
if that is less than the floor), and it does not limit what a call uses.
Migration 0037 only adds the `ai_usage` table; its downgrade drops it.
