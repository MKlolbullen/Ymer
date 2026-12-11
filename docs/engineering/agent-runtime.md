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

Not in this slice, and still open on the roadmap: a Codex or other harness driver
(YM-03-03/04), usage accounting with price provenance and budget reservations (YM-03-06),
vendor packaging of the skills for Claude Code and Codex (YM-06-02), Ymer as an MCP
server for outside agents (YM-06-03/04), and workspace-written skills.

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
