import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { Link, useSearchParams } from "react-router";

import { api } from "@/lib/api";
import { useSession } from "@/lib/auth";
import { usePages } from "@/lib/queries";
import { atLeast } from "@/lib/types";
import { useOnline } from "@/offline/connectivity";
import { useWorkspaceLayout } from "@/pages/workspace";

type Kind = "create_page" | "create_database" | "rename_page";
type Status = "pending" | "accepted" | "rejected";
type Proposal = {
  id: string; kind: Kind; status: Status; anchor_page_id: string | null;
  payload: { title: string; content_md: string }; reviewed_payload: { title: string; content_md: string } | null; expected_title: string | null;
  source_run_id: string | null; result_page_id: string | null;
  review_note: string | null; created_at: string;
};
const names: Record<Kind, string> = { create_page: "New document", create_database: "New database", rename_page: "Rename page" };
const field = "w-full rounded-md border bg-transparent px-3 py-2 text-sm";
const primary = "rounded-md bg-brand-600 px-3 py-2 text-sm text-on-brand disabled:opacity-50";
const secondary = "rounded-md border px-3 py-2 text-sm disabled:opacity-50";

export function ProposalsPage() {
  const { workspace } = useWorkspaceLayout();
  return <Queue key={workspace.id} />;
}

function Queue() {
  const { workspace } = useWorkspaceLayout();
  const user = useSession()?.user.id;
  const online = useOnline();
  const qc = useQueryClient();
  const pages = usePages(workspace.id);
  const [params, setParams] = useSearchParams();
  const rawStatus = params.get("status");
  const status: Status = rawStatus === "accepted" || rawStatus === "rejected" ? rawStatus : "pending";
  const proposalId = params.get("proposal");
  const setStatus = (next: Status) => setParams({ status: next }, { replace: true });
  const [draft, setDraft] = useState(false);
  const root = "/workspaces/" + workspace.id + "/proposals";
  const key = ["proposals", workspace.id, user];
  const query = useQuery({
    queryKey: [...key, status, proposalId],
    queryFn: ({ signal }) => api<{ proposals: Proposal[] }>(root + "?" + new URLSearchParams({ status, ...(proposalId ? { proposal_id: proposalId } : {}) }), { signal }),
    enabled: !!user && online, refetchInterval: 15000,
  });
  const refresh = () => {
    void qc.invalidateQueries({ queryKey: key });
    void qc.invalidateQueries({ queryKey: ["pages", workspace.id] });
    void qc.invalidateQueries({ queryKey: ["dashboard", workspace.id] });
    void qc.invalidateQueries({ queryKey: ["lineage", workspace.id] });
  };
  const editable = (pages.data ?? []).filter((p) => atLeast(p.my_role, "editor"));
  const rootAllowed = workspace.role !== null && atLeast(workspace.role, "editor");
  return <section className="mx-auto max-w-4xl space-y-4 p-4 sm:p-8">
    <div className="flex flex-wrap items-center justify-between gap-3">
      <div><h1 className="text-2xl font-semibold">Proposals</h1>
        <p className="text-sm text-zinc-500">Review suggested workspace changes before they become pages.</p></div>
      {(rootAllowed || editable.length > 0) && <button className={primary} disabled={!online} onClick={() => setDraft(!draft)}>{draft ? "Close draft" : "New proposal"}</button>}
    </div>
    {!online && <p role="status" className="text-sm">Reconnect to view and review proposals.</p>}
    {draft && online && <NewProposal root={root} editable={editable} rootAllowed={rootAllowed} onSaved={() => { setDraft(false); setStatus("pending"); refresh(); }} />}
    <div className="flex gap-2" aria-label="Proposal status">
      {(["pending", "accepted", "rejected"] as Status[]).map((value) => <button key={value} aria-pressed={status === value} onClick={() => setStatus(value)} className={status === value ? primary : secondary}>{value}</button>)}
    </div>
    {proposalId && <button className="text-sm underline" onClick={() => setStatus(status)}>Show all {status} proposals</button>}
    {online && query.isError && <p role="alert">Could not load proposals. <button className="underline" onClick={() => void query.refetch()}>Retry</button></p>}
    {online && query.isLoading && <p role="status">Loading proposals…</p>}
    {online && query.data?.proposals.length === 0 && <p className="rounded-lg border p-6 text-sm text-zinc-500">No {status} proposals you can review.</p>}
    {online && query.data?.proposals.map((proposal) => <ReviewCard key={proposal.id} proposal={proposal} root={root} workspaceId={workspace.id} anchorTitle={pages.data?.find((p) => p.id === proposal.anchor_page_id)?.title} onSaved={refresh} />)}
  </section>;
}

function NewProposal({ root, editable, rootAllowed, onSaved }: { root: string; editable: { id: string; title: string }[]; rootAllowed: boolean; onSaved: () => void }) {
  const [kind, setKind] = useState<Kind>("create_page");
  const [anchor, setAnchor] = useState(rootAllowed ? "" : editable[0]?.id ?? "");
  const [title, setTitle] = useState("");
  const [content, setContent] = useState("");
  const create = useMutation({
    mutationFn: () => api(root, { method: "POST", json: { kind, anchor_page_id: anchor || null, title: title.trim(), content_md: kind === "create_page" ? content : "" } }),
    onSuccess: onSaved,
  });
  function submit(e: FormEvent) { e.preventDefault(); create.mutate(); }
  return <form onSubmit={submit} className="space-y-3 rounded-xl border p-4">
    <h2 className="font-medium">Draft a workspace change</h2>
    <label className="block text-sm">Operation<select className={field} value={kind} onChange={(e) => setKind(e.target.value as Kind)}>{Object.entries(names).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</select></label>
    <label className="block text-sm">{kind === "rename_page" ? "Target page" : "Parent page"}<select className={field} value={anchor} onChange={(e) => setAnchor(e.target.value)}>{rootAllowed && kind !== "rename_page" && <option value="">Workspace root</option>}{editable.map((p) => <option key={p.id} value={p.id}>{p.title || "Untitled"}</option>)}</select></label>
    <label className="block text-sm">Title<input className={field} required maxLength={500} value={title} onChange={(e) => setTitle(e.target.value)} /></label>
    {kind === "create_page" && <label className="block text-sm">Markdown content<textarea className={field} rows={7} maxLength={50000} value={content} onChange={(e) => setContent(e.target.value)} /></label>}
    <button className={primary} disabled={create.isPending || !title.trim() || (kind === "rename_page" && !anchor)}>Submit for review</button>
    {create.isError && <p role="alert" className="text-sm">{create.error.message}</p>}
  </form>;
}

function ReviewCard({ proposal, root, workspaceId, anchorTitle, onSaved }: { proposal: Proposal; root: string; workspaceId: string; anchorTitle?: string; onSaved: () => void }) {
  const [editing, setEditing] = useState(false);
  const [title, setTitle] = useState(proposal.payload.title);
  const [content, setContent] = useState(proposal.payload.content_md);
  const [comment, setComment] = useState("");
  const review = useMutation({
    mutationFn: (decision: "accept" | "reject") => api(root + "/" + proposal.id + "/" + decision, { method: "POST", json: { comment, ...(decision === "accept" && editing ? { title, ...(proposal.kind === "create_page" ? { content_md: content } : {}) } : {}) } }),
    onSuccess: onSaved,
  });
  return <article className="space-y-3 rounded-xl border p-4">
    <div className="flex items-start justify-between gap-2"><div><p className="text-xs text-zinc-500">{names[proposal.kind]} · {proposal.source_run_id ? "Factory agent" : "Human draft"}</p><h2 className="font-semibold">{proposal.payload.title}</h2></div><span className="text-xs text-zinc-500">{proposal.status}</span></div>
    <p className="text-sm text-zinc-500">{proposal.anchor_page_id ? <Link className="underline" to={`/w/${workspaceId}/p/${proposal.anchor_page_id}`}>{anchorTitle || "Open target"}</Link> : "Workspace root"} · {new Date(proposal.created_at).toLocaleString()}</p>
    {proposal.source_run_id && <p className="break-all text-xs text-zinc-500">Source run: {proposal.source_run_id}</p>}
    {proposal.kind === "rename_page" && <p className="text-sm">Before: {proposal.expected_title || "Untitled"} → After: {proposal.payload.title}</p>}
    {proposal.payload.content_md && !editing && <pre className="max-h-80 overflow-auto whitespace-pre-wrap break-words rounded bg-zinc-100 p-3 text-sm dark:bg-zinc-900">{proposal.payload.content_md}</pre>}
    {proposal.status === "pending" && <>
      {editing && <div className="space-y-2"><label className="block text-sm">Reviewed title<input className={field} value={title} maxLength={500} onChange={(e) => setTitle(e.target.value)} /></label>{proposal.kind === "create_page" && <label className="block text-sm">Reviewed Markdown<textarea className={field} rows={7} value={content} maxLength={50000} onChange={(e) => setContent(e.target.value)} /></label>}</div>}
      <label className="block text-sm">Review comment (optional)<textarea className={field} rows={2} maxLength={2000} value={comment} onChange={(e) => setComment(e.target.value)} /></label>
      <div className="flex flex-wrap gap-2"><button className={primary} disabled={review.isPending || (editing && !title.trim())} onClick={() => review.mutate("accept")}>Accept{editing ? " edited draft" : ""}</button><button className={secondary} disabled={review.isPending} onClick={() => setEditing(!editing)}>{editing ? "Cancel edit" : "Edit before accepting"}</button><button className={secondary} disabled={review.isPending} onClick={() => review.mutate("reject")}>Reject</button></div>
    </>}
    {review.isError && <p role="alert" className="text-sm text-rose-600">{review.error.message}</p>}
    {proposal.reviewed_payload && (proposal.reviewed_payload.title !== proposal.payload.title || proposal.reviewed_payload.content_md !== proposal.payload.content_md) && <div className="space-y-2 border-t pt-3"><p className="text-sm font-medium">Accepted revision: {proposal.reviewed_payload.title}</p>{proposal.reviewed_payload.content_md && <pre className="max-h-80 overflow-auto whitespace-pre-wrap break-words rounded bg-zinc-100 p-3 text-sm dark:bg-zinc-900">{proposal.reviewed_payload.content_md}</pre>}</div>}
    {proposal.review_note && <p className="text-sm">Review: {proposal.review_note}</p>}
    {proposal.result_page_id && <Link className="text-sm underline" to={`/w/${workspaceId}/p/${proposal.result_page_id}`}>Open resulting page</Link>}
  </article>;
}
