import { useQuery } from "@tanstack/react-query";
import { GitBranch } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router";

import { api } from "@/lib/api";
import { useSession } from "@/lib/auth";
import { useOnline } from "@/offline/connectivity";

type Kind = "page" | "run" | "release" | "proposal";
type Node = { type: Kind; id: string; label: string; page_id: string | null };
type Edge = { id: string; from: Node; to: Node; relation: string; created_by_agent: boolean; created_at: string };
type Result = { node: Node; edges: Edge[]; truncated: boolean };

function destination(workspace: string, node: Node): string {
  const root = "/w/" + workspace;
  if (node.type === "proposal") return root + "/proposals?status=accepted&proposal=" + node.id;
  const page = root + "/p/" + node.page_id;
  if (node.type === "run") return page + "?run=" + node.id + "#factory-step-5";
  if (node.type === "release") return page + "?release=" + node.id + "#factory-step-7";
  return page;
}

export function LineagePanel({ workspaceId, kind, id }: { workspaceId: string; kind: Kind; id: string }) {
  const user = useSession()?.user.id;
  const online = useOnline();
  const [open, setOpen] = useState(false);
  const query = useQuery({
    queryKey: ["lineage", workspaceId, user, kind, id],
    queryFn: ({ signal }) => api<Result>("/workspaces/" + workspaceId + "/lineage?" + kind + "_id=" + id, { signal }),
    enabled: !!user && online && open,
    refetchInterval: open ? 15000 : false,
  });
  return <section className="my-3 rounded-lg border border-zinc-200 p-3 dark:border-zinc-700">
    <button className="flex w-full items-center gap-2 text-sm font-medium" onClick={() => setOpen(!open)} aria-expanded={open}>
      <GitBranch size={16} /> Lineage <span className="ml-auto text-xs text-zinc-500">{open ? "Hide" : "Show"}</span>
    </button>
    {open && <div className="mt-3 space-y-2 text-sm">
      {!online && <p className="text-zinc-500">Reconnect to view current lineage.</p>}
      {online && query.isLoading && <p role="status">Loading lineage…</p>}
      {online && query.isError && <p role="alert">Could not load lineage. <button className="underline" onClick={() => void query.refetch()}>Retry</button></p>}
      {online && query.data?.edges.length === 0 && <p className="text-zinc-500">No recorded provenance you can access.</p>}
      {online && query.data?.edges.map((edge) => {
        const outgoing = edge.from.type === kind && edge.from.id === id;
        const other = outgoing ? edge.to : edge.from;
        return <div key={edge.id} className="flex flex-wrap items-baseline gap-x-2 gap-y-1 border-t pt-2 dark:border-zinc-800">
          <span className="text-zinc-500">{outgoing ? edge.relation.replaceAll("_", " ") : edge.relation.replaceAll("_", " ") + " (incoming)"}</span>
          <Link className="font-medium underline" to={destination(workspaceId, other)}>{other.label}</Link>
          {edge.created_by_agent && <span className="rounded border px-1 text-[10px]">Agent</span>}
          <span className="ml-auto text-xs text-zinc-500">{new Date(edge.created_at).toLocaleDateString()}</span>
        </div>;
      })}
      {online && query.data?.truncated && <p className="text-xs text-zinc-500">Showing the latest 100 visible edges.</p>}
    </div>}
  </section>;
}
