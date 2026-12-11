import { useEffect, useState } from "react";
import { Link } from "react-router";

import { fieldClass } from "@/components/Popover";
import { errorText, primary, quiet } from "@/factory/ui";
import { timeAgo } from "@/lib/format";
import { useWorkspaceLayout } from "@/pages/workspace";

import { absolute, STAGE_LABEL, useIntakePortal, useIntakePortalActions, type IntakePortal } from "./api";
import { CopyLink } from "./IntakePage";
import { BillingSettings } from "./Payments";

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

/** Who hears what by email. Shown once the portal exists; explains how to turn email on when
 * the server cannot send it. */
function EmailSettings({ portal, serverSends }: { portal: IntakePortal; serverSends: boolean }) {
  const { workspace } = useWorkspaceLayout();
  const { save } = useIntakePortalActions(workspace.id);
  const [teamEmail, setTeamEmail] = useState(portal.team_email ?? "");
  useEffect(() => setTeamEmail(portal.team_email ?? ""), [portal.team_email]);

  return (
    <section className="space-y-3 rounded-lg border border-zinc-200 p-4 dark:border-zinc-800" aria-labelledby="portal-email">
      <h2 id="portal-email" className="font-semibold">Email</h2>
      {!serverSends && (
        <p className="rounded-md bg-amber-50 p-3 text-sm text-zinc-700 dark:bg-zinc-900 dark:text-zinc-300">
          This server does not send email yet, so customers' links are shown on screen only and nobody is told about new activity. Your
          administrator can turn it on by setting <code>YMER_SMTP_HOST</code> and <code>YMER_SMTP_FROM</code> in the server's settings.
        </p>
      )}
      <label className="flex items-start gap-2 text-sm">
        <input type="checkbox" className="mt-1" checked={portal.email_customers} disabled={save.isPending} onChange={(e) => save.mutate({ email_customers: e.target.checked })} />
        <span>
          Email customers about their project
          <span className="block text-xs text-zinc-500">
            Their private link when they send a request, and a note when you take it on or decline it, write to them, have a brief to sign
            off, a release to try, or their app goes live.
          </span>
        </span>
      </label>
      <label className="flex items-start gap-2 text-sm">
        <input type="checkbox" className="mt-1" checked={portal.email_team} disabled={save.isPending} onChange={(e) => save.mutate({ email_team: e.target.checked })} />
        <span>
          Email the team when a customer does something
          <span className="block text-xs text-zinc-500">New requests, messages, answers, sign-offs, accepted releases and change requests.</span>
        </span>
      </label>
      <form
        className="flex flex-wrap items-end gap-2"
        onSubmit={(e) => {
          e.preventDefault();
          save.mutate({ team_email: teamEmail.trim() });
        }}
      >
        <label className="block min-w-64 flex-1 space-y-1">
          <span className="text-sm font-medium">Team address (optional)</span>
          <span className="block text-xs text-zinc-500">Team notices go here, and customers' replies to our emails. Empty: the workspace's owners.</span>
          <input className={fieldClass} type="email" value={teamEmail} onChange={(e) => setTeamEmail(e.target.value)} maxLength={320} placeholder="projects@example.com" />
        </label>
        <button className={quiet} disabled={save.isPending || teamEmail.trim() === (portal.team_email ?? "")}>
          Save address
        </button>
      </form>
      {!!save.error && <p className="text-sm text-rose-600">{errorText(save.error, "Could not save.")}</p>}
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
      {data.data?.can_edit && data.data.portal && <EmailSettings portal={data.data.portal} serverSends={data.data.email} />}
      {data.data?.can_edit && <BillingSettings workspaceId={workspace.id} />}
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
