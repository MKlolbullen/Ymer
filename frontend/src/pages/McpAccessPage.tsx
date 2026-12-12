import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { useParams } from "react-router";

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
      const json: { name: string; days?: number } = { name: name.trim() };
      if (days) json.days = Number(days);
      const made = await api<{ secret: string }>(path, { method: "POST", json });
      setSecret(made.secret);
      setName("");
      setDays("");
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
          architecture and tasks. A token can read only what you can read, and nothing else. It cannot change anything.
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
                        <code className="font-mono">{t.prefix}…</code> · last used {when(t.last_used_at)} ·{" "}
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
