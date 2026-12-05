import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { api } from "@/lib/api";
import { IN_APP } from "@/lib/app";
import { useOnline } from "@/offline/connectivity";
import type { Page } from "@/lib/types";

type Share = { token: string; title: string; content: string };
export function PublicShare({ page }: { page: Page }) {
  const qc = useQueryClient();
  const online = useOnline();
  const [origin, setOrigin] = useState(IN_APP ? "" : window.location.origin);
  const [copied, setCopied] = useState(false);
  useEffect(() => {
    if (!IN_APP) return;
    let active = true;
    fetch("/__ymer/server", { cache: "no-store" }).then((res) => {
      if (!res.ok) throw new Error("Server address unavailable");
      return res.json() as Promise<{ server: string | null }>;
    }).then(({ server }) => {
      if (active && server) setOrigin(new URL(server).origin);
    }).catch(() => { if (active) setOrigin(""); });
    return () => { active = false; };
  }, []);
  const key = ["public-share", page.workspace_id, page.id];
  const path = "/workspaces/" + page.workspace_id + "/pages/" + page.id + "/public-share";
  const share = useQuery({ queryKey: key, queryFn: () => api<{ share: Share | null }>(path), staleTime: 0, enabled: online });
  const mutate = useMutation({
    mutationFn: (method: "POST" | "DELETE") => api<{ share: Share | null }>(path, { method }),
    onSuccess: async (data) => {
      await qc.cancelQueries({ queryKey: key, exact: true });
      qc.setQueryData(key, data);
      setCopied(false);
    },
  });
  const value = share.data?.share;
  const url = value && origin && online ? origin + "/public/" + value.token : "";
  return <section className="space-y-2 border-t border-zinc-200 pt-3 dark:border-zinc-800">
    <h3 className="text-sm font-semibold">Public document snapshot</h3>
    <p className="text-xs text-zinc-500">Anyone with the link can read the last saved document text. No private attachments, comments, subpages or future edits are shared. Republish to update and rotate the link.</p>
    {!online && <p className="text-xs text-zinc-500">Reconnect to manage public links.</p>}
    {url && <>
      <input aria-label="Public link" className="w-full rounded border border-zinc-300 bg-transparent p-1 text-xs" readOnly value={url} onFocus={(e) => e.currentTarget.select()} />
      <div className="flex items-center gap-3">
        {navigator.clipboard && <button type="button" className="text-xs underline" onClick={() => {
          void navigator.clipboard.writeText(url).then(() => setCopied(true)).catch(() => setCopied(false));
        }}>{copied ? "Copied" : "Copy link"}</button>}
        <a href={url} target="_blank" rel="noreferrer" className="text-xs underline">Preview public snapshot</a>
      </div>
    </>}
    <div className="flex gap-2">
      <button type="button" disabled={!online || !origin || !share.isSuccess || mutate.isPending} className="rounded border px-2 py-1 text-xs" onClick={() => {
        if (window.confirm("Publish the saved document text to anyone with the link?")) mutate.mutate("POST");
      }}>{value ? "Republish" : "Publish snapshot"}</button>
      {value && <button type="button" disabled={!online || mutate.isPending} className="rounded border px-2 py-1 text-xs" onClick={() => mutate.mutate("DELETE")}>Revoke link</button>}
    </div>
    {(share.isError || mutate.isError) && <p role="alert" className="text-xs text-rose-600">Could not manage this public link.</p>}
  </section>;
}
