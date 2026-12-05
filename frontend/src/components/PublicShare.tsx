import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { Page } from "@/lib/types";

type Share = { token: string; title: string; content: string };
export function PublicShare({ page }: { page: Page }) {
  const qc = useQueryClient();
  const key = ["public-share", page.workspace_id, page.id];
  const path = "/workspaces/" + page.workspace_id + "/pages/" + page.id + "/public-share";
  const share = useQuery({ queryKey: key, queryFn: () => api<{ share: Share | null }>(path), staleTime: 0 });
  const mutate = useMutation({
    mutationFn: (method: "POST" | "DELETE") => api<{ share: Share | null }>(path, { method }),
    onSuccess: (data) => qc.setQueryData(key, data),
  });
  const value = share.data?.share;
  const url = value ? window.location.origin + "/public/" + value.token : "";
  return <section className="space-y-2 border-t border-zinc-200 pt-3 dark:border-zinc-800">
    <h3 className="text-sm font-semibold">Public document snapshot</h3>
    <p className="text-xs text-zinc-500">Anyone with the link can read the last saved document text. No private attachments, comments, subpages or future edits are shared. Republish to update and rotate the link.</p>
    {value && <>
      <input aria-label="Public link" className="w-full rounded border border-zinc-300 bg-transparent p-1 text-xs" readOnly value={url} onFocus={(e) => e.currentTarget.select()} />
      <a href={url} target="_blank" rel="noreferrer" className="text-xs underline">Preview public snapshot</a>
    </>}
    <div className="flex gap-2">
      <button type="button" disabled={!share.isSuccess || mutate.isPending} className="rounded border px-2 py-1 text-xs" onClick={() => {
        if (window.confirm("Publish the saved document text to anyone with the link?")) mutate.mutate("POST");
      }}>{value ? "Republish" : "Publish snapshot"}</button>
      {value && <button type="button" disabled={mutate.isPending} className="rounded border px-2 py-1 text-xs" onClick={() => mutate.mutate("DELETE")}>Revoke link</button>}
    </div>
    {(share.isError || mutate.isError) && <p role="alert" className="text-xs text-rose-600">Could not manage this public link.</p>}
  </section>;
}
