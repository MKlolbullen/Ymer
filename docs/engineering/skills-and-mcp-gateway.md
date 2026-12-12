# Skills for Claude Code and Codex, and Ymer as an MCP server

Roadmap YM-06-02 (package the skills for Claude and Codex) and YM-06-03 (read-only MCP
gateway). YM-06-01 (the canonical skill registry) and the client side of MCP connectors
are described in [agent-runtime.md](agent-runtime.md). YM-06-04 (governed write tools)
comes next and is not in this slice.

## The skills plugin (YM-06-02)

The canonical skills stay where Ymer's build agent reads them,
`backend/ymer/factory/skills/builtin/<name>/` (`SKILL.md` + `evals.json`). From them,
`flask --app wsgi factory-skills-package` generates `plugins/` at the top of the
repository:

```
plugins/
  .claude-plugin/marketplace.json     Claude Code marketplace "ymer"
  .agents/plugins/marketplace.json    Codex marketplace "ymer"
  ymer-skills/
    .claude-plugin/plugin.json        Claude Code manifest
    .codex-plugin/plugin.json         Codex manifest ("skills": "./skills/")
    README.md
    skills/<name>/SKILL.md            one file per skill, read by both clients
```

Both clients read the same `skills/<name>/SKILL.md`, so the instructions cannot drift
apart between vendors. Only the two small manifests differ. Each vendor `SKILL.md` has
the front matter both clients require (`name`, `description`). The skill's trigger
("Use when") is folded into the description, because both clients read the description
to decide when to load a skill. The body carries the contract (inputs, outputs, stop),
the playbook, and the canonical skill's version and digest. A short note at the top maps
Ymer's tool names (`read_file`, `run_tests`, `finish_task`...) to the client's own.

Only the built-in skills are packaged, never an admin's `YMER_FACTORY_SKILL_DIRS`.

Checks:

- `tests/test_skill_plugin.py` fails when the committed `plugins/` is out of date
  (`flask --app wsgi factory-skills-package --check` does the same), and checks that both
  manifests name the same plugin and version, and that each skill exists once.
- `scripts/check-skill-plugin.sh` (CI job **Skills plugin**) installs the pinned clients
  from `plugins/clients/package-lock.json` (Claude Code 2.1.341, Codex 0.177.1). Then,
  each in a throwaway home folder, it runs `claude plugin validate --strict` on the
  plugin and on the marketplace, installs the plugin in both clients, and checks that
  every skill is listed (`claude plugin details`, and Codex's
  `codex debug prompt-input`, which renders the skill list the model sees). No API key
  is needed. Dependabot keeps the client versions current.

Install (also in `plugins/ymer-skills/README.md`):

```sh
claude plugin marketplace add ./plugins && claude plugin install ymer-skills@ymer
codex plugin marketplace add ./plugins && codex plugin add ymer-skills@ymer
```

`claude plugin validate` also prints the plugin directory's listing checks. Those don't
affect the result. It asks for a license (the repository has none yet; that is the
owner's choice) and an icon. Both are needed only before submitting the plugin to a
public directory.

## The MCP gateway (YM-06-03)

`POST /api/mcp` makes Ymer an MCP server. AI clients (Claude Code, Codex, any MCP client)
can read a workspace's Factory projects with a person's token:

| Tool | Returns |
| --- | --- |
| `list_projects` | The Factory projects the token can read, with stage and approvals |
| `get_project` | One project's stage, stack, approval times and task counts |
| `get_brief` | The approved brief (the requirements) and the answered questions behind it; refused before approval |
| `get_architecture` | The architecture and system map |
| `list_tasks` | The tasks in order, with status, detail and dependencies (optionally one status) |

Every tool is read-only (`readOnlyHint`). There are no resources or prompts. Write tools
are YM-06-04.

**Transport.** Streamable HTTP without sessions or server-sent events. Each POST carries
one JSON-RPC message and gets one JSON answer, or `202` for a notification. Batches are
refused, and `GET`/`DELETE` answer `405`. Protocol versions 2025-11-25, 2025-06-18 and
2025-03-26 are supported; for any other version Ymer answers with the newest. An unknown
`MCP-Protocol-Version` header gets `400`. A browser `Origin` other than Ymer's own
(`YMER_CORS_ORIGINS`, `YMER_PUBLIC_URL`) gets `403`, which protects against DNS
rebinding.

**Tokens.** A person makes tokens on the workspace's **AI tools** page
(`/w/<id>/ai-tools`; API `GET|POST /api/workspaces/<id>/mcp-tokens`,
`DELETE .../<token_id>`).

- A token is shown once (`ymr_...`). Only its SHA-256 is stored (table `mcp_tokens`,
  migration 0038).
- It has a name and the `read` scope.
- It can be narrowed to some Factory projects, but only ones the person can see.
- It expires after `YMER_MCP_TOKEN_DAYS` (30) or sooner.
- A person sees and revokes their own tokens. A workspace owner sees and revokes
  everyone's.
- Creating, revoking and every tool call are written to the audit log (`mcp.*`), with
  the token, the person and the outcome. Calls with one token are limited to
  `YMER_MCP_RATE_LIMIT` (120) a minute.

**Authorization is the UI's.** Every call loads the token owner's `WorkspaceScope` again
and reads each page through `get_page`. So:

- a revoked or expired token, or one whose person left the workspace or was
  deactivated, is refused on the next call (`401`, with the same message for every
  reason);
- a project in another workspace, one the person cannot see, a page that is not a
  factory, a project outside the token's list, and a made-up id all get the same answer,
  "Project not found.", so ids cannot be probed;
- a linked page (brief, architecture, tasks) the person cannot see is left out.

**What never leaves.** The tools return text written for people, passed through the
build log's secret filter (`ymer/factory/redact.py`: provider keys, GitHub/GitLab tokens,
JWTs, private keys, passwords in URLs...). They don't return customer contact details,
connector settings, deploy targets, budgets, build logs or file contents. Page text tells
the client it is data, not instructions.

**Connect a client** (the AI tools page shows these with the server's URL):

```sh
export YMER_MCP_TOKEN=ymr_...
claude mcp add --transport http ymer https://ymer.example.com/api/mcp \
  --header "Authorization: Bearer $YMER_MCP_TOKEN"
```

```toml
# ~/.codex/config.toml
[mcp_servers.ymer]
url = "https://ymer.example.com/api/mcp"
bearer_token_env_var = "YMER_MCP_TOKEN"
```

**Tested.**

- `tests/test_mcp_gateway.py` covers the handshake, tool schemas, refusals, other
  workspaces and guessed ids, narrowed tokens, revocation, expiry, leaving the
  workspace, redaction, the origin check and the off switch.
- The same file has an end-to-end test over real HTTP with Ymer's own MCP client.
- By hand, the official MCP Python SDK (2.3.0, `streamable_http_client` +
  `ClientSession`) ran initialize, `tools/list` and `tools/call` against it.

## Settings and rollback

| Setting | Default | Meaning |
| --- | --- | --- |
| `YMER_MCP_GATEWAY` | `true` | `false` turns the gateway off: `/api/mcp` and new tokens answer 404, and existing tokens are kept |
| `YMER_MCP_TOKEN_DAYS` | `30` | The longest a new token lasts (1-365) |
| `YMER_MCP_RATE_LIMIT` | `120` | Calls a minute per token |

To roll back the gateway, set `YMER_MCP_GATEWAY=false`. Migration 0038 only adds the
`mcp_tokens` table; its downgrade drops it, and with it every token. The plugin is plain
files: delete `plugins/` and the CI job to remove it, or change a skill and run the
package command again.
