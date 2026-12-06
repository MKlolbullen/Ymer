import { useEffect, useState } from "react";
import { Link } from "react-router";

import { fieldClass } from "@/components/Popover";
import { errorText, primary, quiet } from "@/factory/ui";
import { timeAgo } from "@/lib/format";
import { useWorkspaceLayout } from "@/pages/workspace";

import { absolute, STAGE_LABEL, useIntakePortal, useIntakePortalActions, type IntakePortal } from "./api";
import { CopyLink } from "./IntakePage";

function Settings({ portal }: { portal: IntakePortal | null }) {
  const { workspace } = useWorkspaceLayout();
  const { save, rotate } = useIntakePortalActions(workspace.id);
  const [title, setTitle] = useState(portal?.title ?? `Start a project with ${workspace.name}`);
  const [intro, setIntro] = useState(portal?.intro ?? "");
  useEffect(() => {
    if (portal) {
      setTitle(portal.title);
      setIntro(portal.intro);
    }
  }, [portal]);
  const error = save.error ?? rotate.error;

  return (
    <section className="space-y-4 rounded-lg border border-zinc-200 p-4 dark:border-zinc-800" aria-labelledby="portal-form">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 id="portal-form" className="font-semibold">Intake form</h2>
        <label className="flex items-center gap-2 text-sm">
          <input type="checkbox" checked={!!portal?.enabled} disabled={save.isPending} onChange={(e) => save.mutate({ enabled: e.target.checked })} />
          Open to the public
        </label>
      </div>
      <p className="text-sm text-zinc-500">
        Anyone with the form's link can send in an idea, without a Ymer account. Each idea becomes a factory under “Customer requests”, with
        the customer's words as its spec, and the customer gets a private page to follow it: answer the brief's questions, sign it off, try each
        release and ask for changes.
      </p>
      <label className="block space-y-1">
        <span className="text-sm font-medium">Title</span>
        <input className={fieldClass} value={title} onChange={(e) => setTitle(e.target.value)} maxLength={200} />
      </label>
      <label className="block space-y-1">
        <span className="text-sm font-medium">Introduction</span>
        <textarea className={`${fieldClass} min-h-20`} value={intro} onChange={(e) => setIntro(e.target.value)} maxLength={4000} placeholder="What you build, and what happens after someone sends in an idea." />
      </label>
      <button className={primary} disabled={save.isPending || !title.trim()} onClick={() => save.mutate({ title, intro })}>
        Save
      </button>
      {portal && (
        <div className="space-y-2 border-t border-zinc-200 pt-4 dark:border-zinc-800">
          <p className="text-sm font-medium">Link to the form</p>
          <CopyLink url={absolute(portal.path)} />
          <button className={quiet} onClick={() => window.confirm("Replace the link? The current one stops working.") && rotate.mutate()}>
            Replace the link
          </button>
        </div>
      )}
      {!!error && <p className="text-sm text-rose-600">{errorText(error, "Could not save.")}</p>}
    </section>
  );
}

/** The workspace's customer portal: the intake form (owners) and the requests that came in. */
export function PortalSettingsPage() {
  const { workspace, setHeader } = useWorkspaceLayout();
  const data = useIntakePortal(workspace.id);
  useEffect(() => {
    setHeader(<span className="text-sm text-zinc-500">Customer portal</span>);
    return () => setHeader(null);
  }, [setHeader]);

  return (
    <div className="mx-auto max-w-3xl space-y-6">
      <div>
        <h1 className="text-2xl font-semibold tracking-tight">Customer portal</h1>
        <p className="mt-1 text-sm text-zinc-500">Take ideas from customers who are not members of this workspace, and keep them in the loop while the Factory builds.</p>
      </div>
      {data.data?.can_edit && <Settings portal={data.data.portal} />}
      <section aria-labelledby="portal-requests">
        <h2 id="portal-requests" className="mb-2 font-semibold">Requests</h2>
        {data.data && data.data.projects.length === 0 && <p className="text-sm text-zinc-500">No requests yet.</p>}
        <ul className="divide-y divide-zinc-200 rounded-lg border border-zinc-200 dark:divide-zinc-800 dark:border-zinc-800">
          {data.data?.projects.map((p) => (
            <li key={p.id}>
              <Link to={`/w/${workspace.id}/p/${p.page_id}`} className="flex flex-wrap items-center gap-2 px-3 py-2 hover:bg-zinc-50 dark:hover:bg-zinc-900">
                <span className="min-w-0 flex-1">
                  <span className="block truncate text-sm font-medium">{p.title}</span>
                  <span className="block truncate text-xs text-zinc-500">
                    {p.name}
                    {p.company ? `, ${p.company}` : ""} · {timeAgo(p.submitted_at)}
                  </span>
                </span>
                <span className="rounded-full border border-zinc-300 px-2 py-0.5 text-xs dark:border-zinc-700">{p.status === "new" ? "New" : STAGE_LABEL[p.stage]}</span>
              </Link>
            </li>
          ))}
        </ul>
      </section>
    </div>
  );
}
