import { CreditCard, ExternalLink } from "lucide-react";
import { useEffect, useState, type FormEvent } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router";

import { fieldClass } from "@/components/Popover";
import { Icon } from "@/components/icons";
import { errorText, primary, quiet, secondary } from "@/factory/ui";
import { formatDateTime, timeAgo } from "@/lib/format";

import { problem } from "./api";
import {
  GATE_TEXT,
  money,
  paddleSetup,
  recallReturn,
  STATUS_TEXT,
  STATUS_TONE,
  useBilling,
  useBillingSettings,
  useCustomerPaymentActions,
  useTeamPaymentActions,
  useTeamPayments,
  type NewPayment,
  type Payment,
  type PaymentGate,
  type TeamPayment,
} from "./billing";
import { PortalShell } from "./IntakePage";

const inputField = `block w-full ${fieldClass}`;

function StatusPill({ p }: { p: Payment }) {
  return <span className={`rounded-full border px-2 py-0.5 text-xs ${STATUS_TONE[p.status]}`}>{STATUS_TEXT[p.status]}</span>;
}

function periodText(p: Payment): string | null {
  if (p.kind !== "recurring" || !p.current_period_end) return null;
  const when = new Date(p.current_period_end).toLocaleDateString();
  if (p.status === "canceled") return null;
  return p.cancel_at_period_end ? `Ends on ${when}` : `Renews on ${when}`;
}

// --- the customer's side ----------------------------------------------------------------------

/** Payments the team asked for, on the customer's project page. */
export function CustomerPayments({
  token,
  payments,
  card,
  button,
  plain,
}: {
  token: string;
  payments: Payment[];
  card: string;
  button: string;
  plain: string;
}) {
  const { pay, manage } = useCustomerPaymentActions(token);
  if (payments.length === 0) return null;
  const error = pay.error ?? manage.error;
  return (
    <section className={card} aria-labelledby="payments">
      <h2 id="payments" className="flex items-center gap-2 text-lg font-semibold">
        <Icon icon={CreditCard} size={18} className="text-zinc-500" />
        Payments
      </h2>
      <ul className="divide-y divide-zinc-200 dark:divide-zinc-800">
        {payments.map((p) => (
          <li key={p.id} className="py-3">
            <div className="flex flex-wrap items-center gap-2">
              <span className="font-medium">{p.title}</span>
              <StatusPill p={p} />
            </div>
            <p className="text-sm">{p.amount_text}</p>
            {p.description && <p className="mt-1 text-sm whitespace-pre-wrap text-zinc-600 dark:text-zinc-400">{p.description}</p>}
            {p.status === "open" && p.gate !== "none" && <p className="mt-1 text-xs text-zinc-500">{GATE_TEXT[p.gate]}.</p>}
            {periodText(p) && <p className="mt-1 text-xs text-zinc-500">{periodText(p)}</p>}
            {p.failed && (p.status === "open" || p.status === "past_due") && (
              <p className="mt-1 text-sm text-rose-600">The last payment did not go through. Try again, or use another card.</p>
            )}
            <div className="mt-2 flex flex-wrap gap-2">
              {p.can_pay && (
                <button className={button} disabled={pay.isPending} onClick={() => pay.mutate(p.id)}>
                  Pay {p.amount_text}
                </button>
              )}
              {p.can_manage && (
                <button className={plain} disabled={manage.isPending} onClick={() => manage.mutate(p.id)}>
                  <Icon icon={ExternalLink} size={14} className="mr-1 inline-block align-[-2px]" />
                  Manage subscription
                </button>
              )}
            </div>
            {p.can_pay && <p className="mt-1 text-xs text-zinc-500">Paid securely through {p.provider_label}. You come back here afterwards.</p>}
          </li>
        ))}
      </ul>
      {!!error && <p className="mt-2 text-sm text-rose-600">{problem(error)}</p>}
    </section>
  );
}

/** Where a checkout sends the customer back: to their project page, found again from this
 * tab's memory (the private link never went to the payment provider). */
export function PaymentReturnPage() {
  const [params] = useSearchParams();
  const navigate = useNavigate();
  const payment = params.get("payment") ?? "";
  const result = params.get("result") === "paid" ? "paid" : "canceled";
  const token = payment ? recallReturn(payment) : null;
  useEffect(() => {
    if (token) navigate(`/portal/${token}?payment=${result}&id=${encodeURIComponent(payment ?? "")}`, { replace: true });
  }, [token, result, navigate]);
  if (token) return <PortalShell><p className="text-sm text-zinc-500">Taking you back to your project…</p></PortalShell>;
  return (
    <PortalShell>
      <h1 className="text-xl font-semibold">{result === "paid" ? "Thank you for your payment" : "No payment was made"}</h1>
      <p className="mt-2 text-sm text-zinc-500">
        Open your project with the private link from the team's email to see where things stand.{" "}
        <Link to="/portal" className="text-brand-600 underline">Lost the link?</Link>
      </p>
    </PortalShell>
  );
}

type PaddleGlobal = {
  Environment: { set: (env: string) => void };
  Initialize: (options: { token: string; eventCallback?: (event: { name?: string }) => void }) => void;
};

/** Paddle's checkout runs in Paddle.js on a page of our own: Paddle sends the customer here
 * with `?_ptxn=<transaction>`, and Paddle.js opens the checkout for it by itself. */
export function PaddleCheckoutPage() {
  const { paymentId = "" } = useParams();
  const navigate = useNavigate();
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    let gone = false;
    let later: ReturnType<typeof setTimeout> | undefined;
    paddleSetup(paymentId)
      .then((setup) => {
        const script = document.createElement("script");
        script.src = "https://cdn.paddle.com/paddle/v2/paddle.js";
        script.async = true;
        script.onload = () => {
          const paddle = (window as unknown as { Paddle?: PaddleGlobal }).Paddle;
          if (!paddle || gone) return;
          if (setup.environment === "sandbox") paddle.Environment.set("sandbox");
          paddle.Initialize({
            token: setup.client_token,
            eventCallback: (event) => {
              if (gone) return; // the customer already left this page
              if (event.name === "checkout.completed") {
                later = setTimeout(() => navigate(`/portal/return?payment=${paymentId}&result=paid`, { replace: true }), 1500);
              } else if (event.name === "checkout.closed") {
                navigate(`/portal/return?payment=${paymentId}&result=canceled`, { replace: true });
              }
            },
          });
        };
        script.onerror = () => setError("The payment page could not load. Check your connection and try again.");
        document.head.appendChild(script);
      })
      .catch(() => setError("This payment page is not available. Go back to your project and try again."));
    return () => {
      gone = true;
      if (later !== undefined) clearTimeout(later);
    };
  }, [paymentId, navigate]);
  return (
    <PortalShell>
      <h1 className="text-xl font-semibold">Payment</h1>
      {error ? <p className="mt-2 text-sm text-rose-600">{error}</p> : <p className="mt-2 text-sm text-zinc-500">Opening the secure checkout…</p>}
    </PortalShell>
  );
}

// --- the team's side --------------------------------------------------------------------------

const EMPTY: NewPayment = { title: "", description: "", amount: "", currency: "", kind: "one_time", interval: "month", gate: "none", provider: null };

function NewPaymentForm({
  workspaceId,
  pageId,
  currency,
  providers,
  provider,
  onDone,
}: {
  workspaceId: string;
  pageId: string;
  currency: string;
  providers: { name: string; label: string; test_mode: boolean }[];
  provider: string | null;
  onDone: () => void;
}) {
  const { create } = useTeamPaymentActions(workspaceId, pageId);
  const [form, setForm] = useState<NewPayment>({ ...EMPTY, currency: currency.toUpperCase() });
  const set = (patch: Partial<NewPayment>) => setForm((f) => ({ ...f, ...patch }));
  const submit = (e: FormEvent) => {
    e.preventDefault();
    create.mutate(
      // The provider the form shows, so a default changed elsewhere meanwhile does not decide.
      { ...form, provider: form.provider ?? (provider as NewPayment["provider"]), interval: form.kind === "recurring" ? form.interval : null },
      {
        onSuccess: () => {
          setForm({ ...EMPTY, currency: form.currency });
          onDone();
        },
      },
    );
  };
  return (
    <form onSubmit={submit} className="mt-3 space-y-3 rounded-md bg-zinc-50 p-3 dark:bg-zinc-900" aria-label="Ask for a payment">
      <label className="block space-y-1">
        <span className="text-sm font-medium">What it is for</span>
        <input className={inputField} value={form.title} onChange={(e) => set({ title: e.target.value })} maxLength={200} required placeholder="Deposit, final invoice, monthly hosting…" />
      </label>
      <div className="flex flex-wrap gap-3">
        <label className="block w-40 space-y-1">
          <span className="text-sm font-medium">Amount</span>
          <input className={inputField} inputMode="decimal" value={form.amount} onChange={(e) => set({ amount: e.target.value })} required placeholder="1250.00" />
        </label>
        <label className="block w-24 space-y-1">
          <span className="text-sm font-medium">Currency</span>
          <input className={inputField} value={form.currency} onChange={(e) => set({ currency: e.target.value.toUpperCase() })} maxLength={3} minLength={3} required />
        </label>
        <label className="block space-y-1">
          <span className="text-sm font-medium">How often</span>
          <select
            className={inputField}
            value={form.kind === "one_time" ? "once" : (form.interval ?? "month")}
            onChange={(e) =>
              e.target.value === "once" ? set({ kind: "one_time" }) : set({ kind: "recurring", interval: e.target.value as "month" | "year" })
            }
          >
            <option value="once">Once</option>
            <option value="month">Every month</option>
            <option value="year">Every year</option>
          </select>
        </label>
        {providers.length > 1 && (
          <label className="block space-y-1">
            <span className="text-sm font-medium">Collected by</span>
            <select className={inputField} value={form.provider ?? provider ?? ""} onChange={(e) => set({ provider: e.target.value as NewPayment["provider"] })}>
              {providers.map((p) => (
                <option key={p.name} value={p.name}>
                  {p.label}
                  {p.test_mode ? " (test mode)" : ""}
                </option>
              ))}
            </select>
          </label>
        )}
      </div>
      <label className="block space-y-1">
        <span className="text-sm font-medium">Waits for it</span>
        <select className={inputField} value={form.gate} onChange={(e) => set({ gate: e.target.value as PaymentGate })}>
          <option value="none">Nothing</option>
          <option value="approve">Approving the brief (a deposit before work starts)</option>
          <option value="delivery">The customer's download and going live</option>
        </select>
      </label>
      <label className="block space-y-1">
        <span className="text-sm font-medium">Note for the customer (optional)</span>
        <textarea className={`${inputField} min-h-16`} value={form.description} onChange={(e) => set({ description: e.target.value })} maxLength={2000} />
      </label>
      <div className="flex gap-2">
        <button className={primary} disabled={create.isPending || !form.title.trim() || !form.amount.trim()}>Send to the customer</button>
        <button type="button" className={quiet} onClick={onDone}>Cancel</button>
      </div>
      {!!create.error && <p className="text-sm text-rose-600">{errorText(create.error, "Could not ask for the payment.")}</p>}
    </form>
  );
}

function TeamPaymentRow({
  p,
  canEdit,
  onCancel,
  onWaive,
  busy,
}: {
  p: TeamPayment;
  canEdit: boolean;
  onCancel: () => void;
  onWaive: () => void;
  busy: boolean;
}) {
  const received = p.payments.reduce((sum, x) => sum + x.amount - x.refunded_amount, 0);
  return (
    <li className="py-2">
      <div className="flex flex-wrap items-center gap-2 text-sm">
        <span className="font-medium">{p.title}</span>
        <span>{p.amount_text}</span>
        <StatusPill p={p} />
        <span className="text-xs text-zinc-500">via {p.provider_label}</span>
      </div>
      <p className="text-xs text-zinc-500">
        Asked <span title={formatDateTime(p.created_at)}>{timeAgo(p.created_at)}</span>
        {p.paid_at && <> · first paid {timeAgo(p.paid_at)}</>}
        {p.payments.length > 0 && <> · received {money(received, p.currency)} in {p.payments.length} payment{p.payments.length === 1 ? "" : "s"}</>}
        {p.gate !== "none" && <> · {GATE_TEXT[p.gate].toLowerCase()}</>}
        {periodText(p) && <> · {periodText(p)}</>}
      </p>
      {p.last_error && <p className="text-xs text-rose-600">{p.last_error}</p>}
      {canEdit && p.can_cancel && (
        <button
          className={quiet}
          disabled={busy}
          onClick={() =>
            window.confirm(
              p.status === "open"
                ? "Withdraw this payment request? The customer can no longer pay it."
                : "Stop this subscription at the end of the period already paid for?",
            ) && onCancel()
          }
        >
          {p.status === "open" ? "Withdraw" : "Stop subscription"}
        </button>
      )}
      {canEdit && p.can_waive && (
        // Refunded or ended: no payment can clear it, so only an owner lets its step go on.
        <button
          className={quiet}
          disabled={busy}
          onClick={() =>
            window.confirm(
              `Stop waiting for this payment? It was ${p.status === "refunded" ? "refunded" : "stopped"}, so the customer cannot pay it. ${
                p.gate === "approve" ? "Approving the brief, the download and going live" : "The download and going live"
              } no longer wait for it. With automatic deploys on, a release the customer accepted goes live once nothing else is waited for, unless it was live before, or the team stopped its deploy or took the app down after the customer accepted it.`,
            ) && onWaive()
          }
        >
          Stop waiting for it
        </button>
      )}
    </li>
  );
}

/** Payments on the team's customer panel: what was asked, what came in, and a form. */
export function TeamPayments({ workspaceId, pageId }: { workspaceId: string; pageId: string }) {
  const data = useTeamPayments(workspaceId, pageId);
  const { cancel, waive } = useTeamPaymentActions(workspaceId, pageId);
  const [adding, setAdding] = useState(false);
  const error = cancel.error ?? waive.error;
  const d = data.data;
  if (!d) return null;
  const off = d.providers.length === 0;
  if (off && d.payments.length === 0 && !d.can_request) return null;
  return (
    <details className="mt-4" open={d.payments.some((p) => p.status === "open" || p.status === "past_due" || p.can_waive)}>
      <summary className="cursor-pointer text-sm font-medium">Payments ({d.payments.length})</summary>
      {d.payments.length > 0 && (
        <ul className="mt-2 divide-y divide-zinc-200 dark:divide-zinc-800">
          {d.payments.map((p) => (
            <TeamPaymentRow
              key={p.id}
              p={p}
              canEdit={d.can_request}
              busy={cancel.isPending || waive.isPending}
              onCancel={() => cancel.mutate(p.id)}
              onWaive={() => waive.mutate(p.id)}
            />
          ))}
        </ul>
      )}
      {!!error && <p className="text-sm text-rose-600">{errorText(error, "That did not work.")}</p>}
      {d.can_request && off && (
        <p className="mt-2 text-xs text-zinc-500">
          Payments are not set up on this server. Your administrator adds Stripe or Paddle keys to the server's settings (see the Customer portal page).
        </p>
      )}
      {d.can_request && !off && !d.taken_on && (
        <p className="mt-2 text-xs text-zinc-500">Take this request on first; then you can ask the customer for a payment.</p>
      )}
      {d.can_request && !off && d.taken_on && !adding && (
        <button className={`${secondary} mt-2`} onClick={() => setAdding(true)}>
          <Icon icon={CreditCard} size={14} className="mr-1 inline-block align-[-2px]" />
          Ask for a payment
        </button>
      )}
      {adding && (
        <NewPaymentForm workspaceId={workspaceId} pageId={pageId} currency={d.currency} providers={d.providers} provider={d.provider} onDone={() => setAdding(false)} />
      )}
    </details>
  );
}

/** The workspace's billing: which provider collects, totals per currency, every request. */
export function BillingSettings({ workspaceId }: { workspaceId: string }) {
  const data = useBilling(workspaceId, true);
  const save = useBillingSettings(workspaceId);
  const [currency, setCurrency] = useState("");
  useEffect(() => {
    if (data.data) setCurrency(data.data.currency.toUpperCase());
  }, [data.data]);
  const d = data.data;
  if (!d) return null;
  return (
    <section className="space-y-3 rounded-lg border border-zinc-200 p-4 dark:border-zinc-800" aria-labelledby="portal-billing">
      <h2 id="portal-billing" className="font-semibold">Payments</h2>
      {d.providers.length === 0 ? (
        <p className="rounded-md bg-amber-50 p-3 text-sm text-zinc-700 dark:bg-zinc-900 dark:text-zinc-300">
          This server takes no payments yet. Your administrator sets up Stripe (<code>YMER_STRIPE_SECRET_KEY</code>,{" "}
          <code>YMER_STRIPE_WEBHOOK_SECRET</code>) or Paddle (<code>YMER_PADDLE_API_KEY</code>, <code>YMER_PADDLE_WEBHOOK_SECRET</code>,{" "}
          <code>YMER_PADDLE_CLIENT_TOKEN</code>) in the server's settings. Both can be set up at once.
        </p>
      ) : (
        <>
          <p className="text-sm text-zinc-500">
            Ask a customer for a deposit, an invoice or a subscription from their factory's Customer section. They pay on the provider's
            page; Stripe sends receipts from your account, Paddle sells as merchant of record and handles sales tax and VAT.
          </p>
          <div className="flex flex-wrap items-end gap-3">
            <label className="block space-y-1">
              <span className="text-sm font-medium">New payments go through</span>
              <select className={inputField} value={d.chosen_provider ?? ""} disabled={save.isPending} onChange={(e) => save.mutate({ provider: e.target.value })}>
                <option value="">Server default ({d.providers.find((p) => p.name === d.default_provider)?.label ?? "none"})</option>
                {d.providers.map((p) => (
                  <option key={p.name} value={p.name}>
                    {p.label}
                    {p.test_mode ? " (test mode)" : ""}
                  </option>
                ))}
              </select>
            </label>
            <form
              className="flex items-end gap-2"
              onSubmit={(e) => {
                e.preventDefault();
                save.mutate({ currency: currency.trim().toLowerCase() });
              }}
            >
              <label className="block w-24 space-y-1">
                <span className="text-sm font-medium">Currency</span>
                <input className={inputField} value={currency} onChange={(e) => setCurrency(e.target.value.toUpperCase())} maxLength={3} />
              </label>
              <button className={quiet} disabled={save.isPending || currency.toLowerCase() === d.currency}>Save</button>
            </form>
          </div>
        </>
      )}
      {d.totals.length > 0 && (
        <table className="w-full text-sm">
          <thead>
            <tr className="text-left text-xs text-zinc-500">
              <th className="py-1 font-medium">Currency</th>
              <th className="py-1 font-medium">Received</th>
              <th className="py-1 font-medium">Waiting for</th>
              <th className="py-1 font-medium">Subscriptions a month</th>
            </tr>
          </thead>
          <tbody>
            {d.totals.map((t) => (
              <tr key={t.currency} className="border-t border-zinc-200 dark:border-zinc-800">
                <td className="py-1">{t.currency.toUpperCase()}</td>
                <td className="py-1 tabular-nums">{money(t.received, t.currency)}</td>
                <td className="py-1 tabular-nums">{money(t.outstanding, t.currency)}</td>
                <td className="py-1 tabular-nums">{money(t.monthly, t.currency)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {d.requests.length > 0 && (
        <ul className="divide-y divide-zinc-200 rounded-md border border-zinc-200 dark:divide-zinc-800 dark:border-zinc-800">
          {d.requests.slice(0, 50).map((r) => (
            <li key={r.id}>
              <Link to={`/w/${workspaceId}/p/${r.page_id}`} className="flex flex-wrap items-center gap-2 px-3 py-2 text-sm hover:bg-zinc-50 dark:hover:bg-zinc-900">
                <span className="min-w-0 flex-1 truncate">
                  {r.title} · {r.customer}
                  <span className="text-zinc-500"> · {r.project}</span>
                </span>
                <span className="tabular-nums">{r.amount_text}</span>
                <StatusPill p={r} />
              </Link>
            </li>
          ))}
        </ul>
      )}
      {d.providers.length > 0 && (
        <details className="text-xs text-zinc-500">
          <summary className="cursor-pointer">Webhook addresses for the providers</summary>
          <p className="mt-1">
            Stripe: <code>{d.webhooks.stripe}</code>
          </p>
          <p>
            Paddle: <code>{d.webhooks.paddle}</code>
          </p>
        </details>
      )}
      {!!save.error && <p className="text-sm text-rose-600">{errorText(save.error, "Could not save.")}</p>}
    </section>
  );
}
