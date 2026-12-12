import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { useParams } from "react-router";

import { invalidateWorkspaceDatabases } from "@/database/live";
import { api, apiOrigin } from "@/lib/api";

export type McpToken = {
  id: string;
  name: string;
  prefix: string;
  scope: string;
  factory_ids: string[] | null;
  created_at: string | null;
  expires_at: string;
  last_used_at: string | null;
  revoked_at: string | null;
  active: boolean;
  mine: boolean;
};
type TokenList = { enabled: boolean; max_days: number; tokens: McpToken[] };

type Person = { id: string; display_name: string } | null;
export type McpRequest = {
  request_id: string;
  project_id: string;
  project_title: string;
  kind: "task_update" | "patch" | "check" | "approval";
  status: string;
  summary: string;
  created_at: string | null;
  review_note: string | null;
  result: Record<string, unknown> | null;
  payload: Record<string, unknown>;
  requested_by: Person;
  token_name: string | null;
};

const field = "mt-1.5 w-full rounded-md border border-zinc-300 bg-white px-3 py-2 text-sm dark:border-zinc-700 dark:bg-zinc-900";
const muted = "text-sm text-zinc-600 dark:text-zinc-400";
const button = "rounded-md bg-zinc-900 px-3 py-2 text-sm font-medium text-white disabled:opacity-50 dark:bg-zinc-100 dark:text-zinc-900";
const code = "block overflow-x-auto whitespace-pre rounded-md bg-zinc-100 p-3 font-mono text-xs dark:bg-zinc-900";

/** The URL AI clients connect to: Ymer's MCP endpoint on this server. */
export function mcpUrl(): string {
  const path = apiOrigin("/api/mcp");
  return /^https?:/.test(path) ? path : `${window.location.origin}${path}`;
}

/** Setup lines for the two clients the skills plugin is built for. Both read the token
 * from YMER_MCP_TOKEN, so it is never typed on the command line itself. */
export function setupText(url: string): { claude: string; codex: string } {
  return {
    claude: `export YMER_MCP_TOKEN=<your token>\nclaude mcp add --transport http ymer ${url} \\\n  --header "Authorization: Bearer $YMER_MCP_TOKEN"`,
    codex: `# ~/.codex/config.toml\n[mcp_servers.ymer]\nurl = "${url}"\nbearer_token_env_var = "YMER_MCP_TOKEN"`,
  };
}

function when(value: string | null): string {
  return value ? new Date(value).toLocaleDateString() : "never";
}

export function McpAccessPage() {
  const { workspaceId = "" } = useParams();
  const path = `/workspaces/${workspaceId}/mcp-tokens`;
  const key = ["mcp-tokens", workspaceId] as const;
  const qc = useQueryClient();
  const query = useQuery({ queryKey: key, queryFn: ({ signal }) => api<TokenList>(path, { signal }) });
  const [name, setName] = useState("");
  const [days, setDays] = useState("");
  const [write, setWrite] = useState(false);
  const [secret, setSecret] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const url = mcpUrl();
  const setup = setupText(url);

  async function create(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError("");
    try {
      const json: { name: string; days?: number; scope?: "write" } = { name: name.trim() };
      if (days) json.days = Number(days);
      if (write) json.scope = "write";
      const made = await api<{ secret: string }>(path, { method: "POST", json });
      setSecret(made.secret);
      setName("");
      setDays("");
      setWrite(false);
      await qc.invalidateQueries({ queryKey: key });
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not make the token.");
    } finally {
      setBusy(false);
    }
  }

  async function revoke(id: string) {
    setError("");
    try {
      await api(`${path}/${id}`, { method: "DELETE" });
      await qc.invalidateQueries({ queryKey: key });
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not revoke the token.");
    }
  }

  return (
    <section className="mx-auto max-w-2xl space-y-6">
      <header>
        <h1 className="text-2xl font-semibold tracking-tight">AI tools</h1>
        <p className={muted}>
          Let Claude Code, Codex or another MCP client read this workspace's Factory projects: approved briefs,
          architecture and tasks. A token can read only what you can read. A token that may ask for changes can
          propose task updates and file changes, run checks and ask for approval, but a person applies every change
          here, and no token can release or deploy.
        </p>
      </header>
      {query.isError ? (
        <p role="alert">Could not load your tokens. <button className="underline" onClick={() => void query.refetch()}>Try again</button></p>
      ) : !query.data ? (
        <p role="status">Loading…</p>
      ) : !query.data.enabled ? (
        <p role="status">The administrator turned Ymer's MCP server off on this server (YMER_MCP_GATEWAY).</p>
      ) : (
        <>
          <form onSubmit={(e) => void create(e)} className="space-y-3 rounded-lg border border-zinc-200 p-4 dark:border-zinc-800">
            <h2 className="font-medium">New token</h2>
            <label className="block text-sm">
              Name
              <input className={field} value={name} maxLength={80} required placeholder="Claude Code on my laptop" onChange={(e) => setName(e.target.value)} />
            </label>
            <label className="block text-sm">
              Days until it expires
              <input className={field} type="number" min={1} max={query.data.max_days} value={days} placeholder={String(query.data.max_days)} onChange={(e) => setDays(e.target.value)} />
            </label>
            <label className="flex items-center gap-2 text-sm">
              <input type="checkbox" checked={write} onChange={(e) => setWrite(e.target.checked)} />
              May ask for changes (needs the editor role)
            </label>
            <button className={button} disabled={busy || !name.trim()}>Make token</button>
          </form>
          {secret && (
            <div role="status" className="space-y-2 rounded-lg border border-amber-300 bg-amber-50 p-4 dark:border-amber-800 dark:bg-amber-950">
              <p className="text-sm font-medium">Copy your token now. Ymer will not show it again.</p>
              <code className={code} aria-label="New token">{secret}</code>
            </div>
          )}
          {error && <p role="alert" className="text-sm text-red-600">{error}</p>}
          <div className="space-y-2">
            <h2 className="font-medium">Connect a client</h2>
            <p className={muted}>Server URL: <code className="font-mono">{url}</code></p>
            <p className="text-sm">Claude Code</p>
            <code className={code} aria-label="Claude Code setup">{setup.claude}</code>
            <p className="text-sm">Codex</p>
            <code className={code} aria-label="Codex setup">{setup.codex}</code>
          </div>
          <McpRequests workspaceId={workspaceId} />
          <div className="space-y-2">
            <h2 className="font-medium">Tokens</h2>
            {query.data.tokens.length === 0 ? (
              <p className={muted}>No tokens yet.</p>
            ) : (
              <ul className="divide-y divide-zinc-200 dark:divide-zinc-800">
                {query.data.tokens.map((t) => (
                  <li key={t.id} className="flex items-center justify-between gap-3 py-2 text-sm">
                    <div>
                      <div className="font-medium">{t.name}{!t.mine && <span className={muted}> (someone else's)</span>}</div>
                      <div className={muted}>
                        <code className="font-mono">{t.prefix}…</code> · {t.scope === "write" ? "reads, asks for changes" : "reads"} · last used {when(t.last_used_at)} ·{" "}
                        {t.revoked_at ? "revoked" : t.active ? `expires ${when(t.expires_at)}` : "expired"}
                      </div>
                    </div>
                    {t.active && (
                      <button className="rounded-md border border-zinc-300 px-2 py-1 text-xs dark:border-zinc-700" onClick={() => void revoke(t.id)}>
                        Revoke
                      </button>
                    )}
                  </li>
                ))}
              </ul>
            )}
          </div>
        </>
      )}
    </section>
  );
}

function RequestDetail({ request }: { request: McpRequest }) {
  const p = request.payload;
  if (request.kind === "task_update") {
    return (
      <div className={muted}>
        {p.status != null && <div>Status: {String(p.status_before)} → {String(p.status)}</div>}
        {p.detail != null && <div className="whitespace-pre-wrap">New detail: {String(p.detail)}</div>}
        {Boolean(p.reason) && <div>Why: {String(p.reason)}</div>}
      </div>
    );
  }
  if (request.kind === "patch") {
    const files = (p.files ?? {}) as Record<string, string | null>;
    return (
      <div className="space-y-1">
        {Object.entries(files).map(([path, content]) => (
          <details key={path} className="text-sm">
            <summary className="cursor-pointer font-mono text-xs">{content === null ? `delete ${path}` : path}</summary>
            {content !== null && <code className={code}>{content}</code>}
          </details>
        ))}
      </div>
    );
  }
  if (request.kind === "approval") {
    return (
      <div className={muted}>
        <div>Why: {String(p.reason)}</div>
        <div>Approving only records your answer. Release or deploy from the project page.</div>
      </div>
    );
  }
  return null;
}

/** What AI tools asked for with write tokens, for a person to apply or reject. */
export function McpRequests({ workspaceId }: { workspaceId: string }) {
  const path = `/workspaces/${workspaceId}/mcp-requests`;
  const key = ["mcp-requests", workspaceId] as const;
  const qc = useQueryClient();
  const query = useQuery({
    queryKey: key,
    queryFn: ({ signal }) => api<{ requests: McpRequest[] }>(`${path}?status=pending`, { signal }),
    // New requests arrive from AI tools, not from this page: look again now and then.
    refetchInterval: 15_000,
  });
  const [error, setError] = useState("");
  const [busy, setBusy] = useState("");

  async function decide(id: string, decision: "apply" | "reject") {
    setBusy(id);
    setError("");
    try {
      const out = await api<{ request: McpRequest }>(`${path}/${id}/decision`, { method: "POST", json: { decision } });
      if (out.request.status === "failed") {
        const conflicts = (out.request.result?.conflicts as string[] | undefined) ?? [];
        setError(`Not applied: ${conflicts.join(", ")} changed since the AI tool asked.`);
      }
      // An applied task update changed a Tasks row that other views may have cached.
      if (out.request.status === "applied") invalidateWorkspaceDatabases(qc, workspaceId);
      await qc.invalidateQueries({ queryKey: key });
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not save your answer.");
    } finally {
      setBusy("");
    }
  }

  const requests = query.data?.requests ?? [];
  return (
    <div className="space-y-2">
      <h2 className="font-medium">Waiting for you</h2>
      {error && <p role="alert" className="text-sm text-red-600">{error}</p>}
      {query.isError ? (
        <p role="alert" className="text-sm">Could not load the requests.</p>
      ) : requests.length === 0 ? (
        <p className={muted}>{query.data ? "Nothing to review." : "Loading…"}</p>
      ) : (
        <ul className="divide-y divide-zinc-200 dark:divide-zinc-800">
          {requests.map((r) => (
            <li key={r.request_id} className="space-y-2 py-3 text-sm">
              <div>
                <div className="font-medium">{r.summary}</div>
                <div className={muted}>
                  {r.project_title} · asked by {r.token_name ?? "a deleted token"} for {r.requested_by?.display_name ?? "someone"}
                </div>
              </div>
              <RequestDetail request={r} />
              <div className="flex gap-2">
                <button className={button} disabled={busy === r.request_id} onClick={() => void decide(r.request_id, "apply")}>
                  {r.kind === "approval" ? "Approve" : "Apply"}
                </button>
                <button
                  className="rounded-md border border-zinc-300 px-3 py-2 text-sm dark:border-zinc-700"
                  disabled={busy === r.request_id}
                  onClick={() => void decide(r.request_id, "reject")}
                >
                  Reject
                </button>
              </div>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
