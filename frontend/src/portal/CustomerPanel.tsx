import { Link2, Link2Off, UserRound } from "lucide-react";
import { useState } from "react";

import { Icon } from "@/components/icons";
import type { Factory } from "@/factory/api";
import { errorText, primary, quiet, secondary } from "@/factory/ui";
import { formatDateTime, timeAgo } from "@/lib/format";
import type { Page } from "@/lib/types";

import { STAGE_LABEL, useCustomer, useCustomerActions } from "./api";
import { ShareLink } from "./IntakePage";
import { TeamPayments } from "./Payments";
import { MessageBox, Timeline } from "./PortalPage";

const STATUS_TONE: Record<string, string> = {
  new: "border-amber-500 text-amber-700 dark:text-amber-400",
  active: "border-emerald-500 text-emerald-700 dark:text-emerald-400",
  declined: "border-rose-500 text-rose-700 dark:text-rose-400",
  closed: "border-zinc-400 text-zinc-600 dark:text-zinc-400",
};

/**
 * The customer side of a factory that came in through the portal: who asked, where they
 * are, the conversation, and the controls to take it on, turn it down or send a new link.
 */
export function CustomerPanel({ page, factory }: { page: Page; factory: Factory }) {
  const customer = useCustomer(page.workspace_id, page.id);
  const actions = useCustomerActions(page.workspace_id, page.id);
  /** The path of the link just made. The API answers it only once. */
  const [link, setLink] = useState<string | null>(null);
  const [emailed, setEmailed] = useState(false);
  const [declining, setDeclining] = useState(false);
  const [reason, setReason] = useState("");
  const editable = factory.can_edit;
  const c = customer.data;
  if (!c) return null;
  const pending = [actions.accept, actions.decline, actions.close, actions.newLink, actions.revokeLink, actions.settings].find((m) => m.error);

  return (
    <section aria-labelledby="factory-customer" className="mb-10 rounded-xl border border-zinc-200 p-4 dark:border-zinc-800">
      <div className="flex flex-wrap items-center gap-2">
        <Icon icon={UserRound} className="text-zinc-500" />
        <h2 id="factory-customer" className="text-lg font-semibold tracking-tight">Customer</h2>
        <span className={`rounded-full border px-2 py-0.5 text-xs ${STATUS_TONE[c.status]}`}>{c.status === "new" ? "New request" : c.status}</span>
        <span className="text-xs text-zinc-500">Their page shows: {STAGE_LABEL[c.stage]}</span>
      </div>
      <p className="mt-2 text-sm">
        <span className="font-medium">{c.name}</span>
        {c.company && <span className="text-zinc-500">, {c.company}</span>} · <a className="text-brand-600 hover:underline" href={`mailto:${c.email}`}>{c.email}</a>
      </p>
      <p className="text-xs text-zinc-500">
        Sent in <span title={formatDateTime(c.submitted_at)}>{timeAgo(c.submitted_at)}</span>
        {c.last_seen_at ? <> · last opened their page {timeAgo(c.last_seen_at)}</> : " · has not opened their page yet"}
      </p>

      {editable && (
        <div className="mt-3 flex flex-wrap items-center gap-2">
          {c.status === "new" && (
            <>
              <button className={primary} disabled={actions.accept.isPending} onClick={() => actions.accept.mutate()}>Take it on</button>
              <button className={secondary} onClick={() => setDeclining((v) => !v)}>Decline…</button>
            </>
          )}
          {c.status === "active" && <button className={quiet} onClick={() => actions.close.mutate()}>Mark finished</button>}
          {(c.status === "declined" || c.status === "closed") && (
            <button className={quiet} onClick={() => actions.accept.mutate()}>Reopen</button>
          )}
          <button
            className={quiet}
            onClick={() =>
              actions.newLink.mutate(undefined, {
                onSuccess: (r) => {
                  setLink(r.path ?? null);
                  setEmailed(!!r.emailed);
                },
              })
            }
          >
            <Icon icon={Link2} size={12} className="mr-1 inline-block align-[-1px]" />
            {c.link_active ? "New link for the customer" : "Give the customer a link"}
          </button>
          {c.link_active && (
            <button className={quiet} onClick={() => window.confirm("Turn the customer's link off? They lose access until you send a new one.") && actions.revokeLink.mutate()}>
              <Icon icon={Link2Off} size={12} className="mr-1 inline-block align-[-1px]" />Turn link off
            </button>
          )}
          <label className="flex items-center gap-1.5 text-xs text-zinc-600 dark:text-zinc-300">
            <input type="checkbox" checked={c.require_signoff} onChange={(e) => actions.settings.mutate(e.target.checked)} />
            Wait for the customer's sign-off before approving the brief
          </label>
        </div>
      )}
      {declining && (
        <form
          className="mt-3 space-y-2"
          onSubmit={(e) => {
            e.preventDefault();
            actions.decline.mutate(reason, { onSuccess: () => setDeclining(false) });
          }}
        >
          <textarea
            className="w-full rounded-md border border-zinc-300 bg-transparent px-3 py-2 text-sm dark:border-zinc-700"
            placeholder="Why, in words the customer will read"
            aria-label="Reason for declining"
            value={reason}
            onChange={(e) => setReason(e.target.value)}
            required
            maxLength={4000}
          />
          <button className={secondary} disabled={!reason.trim() || actions.decline.isPending}>Decline the request</button>
        </form>
      )}
      {link && (
        <div className="mt-3 rounded-md bg-amber-50 p-3 dark:bg-zinc-900">
          <p className="mb-2 text-xs text-zinc-600 dark:text-zinc-300">
            {emailed
              ? `We emailed this link to ${c.email}. It is shown only now, and the previous link no longer works.`
              : `Send this link to ${c.name}. It is shown only now, and the previous link no longer works.`}
          </p>
          <ShareLink path={link} />
        </div>
      )}
      {c.require_signoff && factory.brief && (
        <p className="mt-3 text-xs text-zinc-500">
          {c.brief_signed ? "The customer signed off the current brief." : "The customer has not signed off the current brief yet."}
        </p>
      )}
      {pending && <p className="mt-2 text-sm text-rose-600">{errorText(pending.error, "That did not work.")}</p>}

      <TeamPayments workspaceId={page.workspace_id} pageId={page.id} />

      <details className="mt-4" open={c.events.some((e) => e.kind === "message")}>
        <summary className="cursor-pointer text-sm font-medium">Conversation ({c.events.length})</summary>
        <div className="mt-3">
          <Timeline events={c.events} viewer="team" />
          <MessageBox
            label={`Write to ${c.name}`}
            pending={actions.message.isPending}
            error={actions.message.error}
            onSend={(body, done) => actions.message.mutate(body, { onSuccess: done })}
          />
        </div>
      </details>
    </section>
  );
}
