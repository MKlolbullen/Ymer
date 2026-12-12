/**
 * Billing's API: payment requests the team sends a portal customer, and the customer's
 * checkout. Stripe and Paddle (or the fake provider in development) collect the money;
 * the server picks the provider, the page only opens the link it answers.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { api } from "@/lib/api";

import { publicApi } from "./api";

export type PaymentStatus = "open" | "paid" | "active" | "past_due" | "canceled" | "refunded";
export type PaymentGate = "none" | "approve" | "delivery";
export type ProviderName = "stripe" | "paddle" | "fake";

export type Payment = {
  id: string;
  title: string;
  description: string;
  /** In the currency's smallest unit; `amount_text` is the readable form. */
  amount: number;
  currency: string;
  amount_text: string;
  kind: "one_time" | "recurring";
  interval: "month" | "year" | null;
  gate: PaymentGate;
  status: PaymentStatus;
  provider: ProviderName;
  provider_label: string;
  paid_at: string | null;
  canceled_at: string | null;
  cancel_at_period_end: boolean;
  current_period_end: string | null;
  created_at: string;
  can_pay: boolean;
  can_manage: boolean;
  /** The last attempt to pay failed (the customer sees no reason). */
  failed: boolean;
};

export type TeamPayment = Payment & {
  last_error: string | null;
  can_cancel: boolean;
  /** Refunded or ended, and still holding its step back: an owner may stop waiting for it. */
  can_waive: boolean;
  provider_ids: { customer: string | null; subscription: string | null; payment: string | null };
  payments: { amount: number; currency: string; status: "succeeded" | "refunded"; refunded_amount: number; at: string }[];
};

export type ProviderInfo = { name: ProviderName; label: string; test_mode: boolean };

export const STATUS_TEXT: Record<PaymentStatus, string> = {
  open: "Waiting for payment",
  paid: "Paid",
  active: "Active",
  past_due: "Payment overdue",
  canceled: "Stopped",
  refunded: "Refunded",
};

export const STATUS_TONE: Record<PaymentStatus, string> = {
  open: "border-amber-500 text-amber-700 dark:text-amber-400",
  paid: "border-emerald-500 text-emerald-700 dark:text-emerald-400",
  active: "border-emerald-500 text-emerald-700 dark:text-emerald-400",
  past_due: "border-rose-500 text-rose-700 dark:text-rose-400",
  canceled: "border-zinc-400 text-zinc-600 dark:text-zinc-400",
  refunded: "border-zinc-400 text-zinc-600 dark:text-zinc-400",
};

export const GATE_TEXT: Record<PaymentGate, string> = {
  none: "Nothing waits for it",
  approve: "Work starts once it is paid",
  delivery: "Download and going live wait for it",
};

// The server's rule for a currency's smallest unit (ymer/billing/base.py, as Stripe has it):
// these have none, every other one has cents. ISK, for one, counts in hundredths there even
// though it is shown without decimals.
const ZERO_DECIMAL = new Set([
  "bif", "clp", "djf", "gnf", "jpy", "kmf", "krw", "mga", "pyg", "rwf", "ugx", "vnd", "vuv", "xaf", "xof", "xpf",
]);

/** A whole amount in a currency's smallest unit (as the server stores it), shown the reader's way. */
export function money(amount: number, currency: string): string {
  const code = currency.toUpperCase();
  const digits = ZERO_DECIMAL.has(currency.toLowerCase()) ? 0 : 2;
  const value = amount / 10 ** digits;
  // Keep the server's precision: Intl shows ISK without decimals, and would round 100.50.
  const exact = Number.isInteger(value) ? {} : { minimumFractionDigits: digits, maximumFractionDigits: digits };
  try {
    return new Intl.NumberFormat(undefined, { style: "currency", currency: code, ...exact }).format(value);
  } catch {
    return `${value.toFixed(digits)} ${code}`;
  }
}

// --- the team --------------------------------------------------------------------------------

const paymentsKey = (w: string, p: string) => ["customer-payments", w, p] as const;

type PaymentsAnswer = {
  payments: TeamPayment[];
  can_request: boolean;
  taken_on: boolean;
  providers: ProviderInfo[];
  provider: ProviderName | null;
  currency: string;
};

export function useTeamPayments(workspaceId: string, pageId: string) {
  return useQuery({
    queryKey: paymentsKey(workspaceId, pageId),
    queryFn: () => api<PaymentsAnswer>(`/workspaces/${workspaceId}/factories/${pageId}/customer/payments`),
    refetchInterval: 30_000,
  });
}

export type NewPayment = {
  title: string;
  description: string;
  amount: string;
  currency: string;
  kind: "one_time" | "recurring";
  interval: "month" | "year" | null;
  gate: PaymentGate;
  provider: ProviderName | null;
};

export function useTeamPaymentActions(workspaceId: string, pageId: string) {
  const qc = useQueryClient();
  const url = `/workspaces/${workspaceId}/factories/${pageId}/customer/payments`;
  const onSuccess = (r: { payments: TeamPayment[] }) => {
    qc.setQueryData(paymentsKey(workspaceId, pageId), (old: PaymentsAnswer | undefined) => (old ? { ...old, payments: r.payments } : old));
    void qc.invalidateQueries({ queryKey: ["factory-customer", workspaceId, pageId] });
    void qc.invalidateQueries({ queryKey: ["billing", workspaceId] });
  };
  return {
    create: useMutation({
      mutationFn: (body: NewPayment) =>
        api<{ payments: TeamPayment[] }>(url, { method: "POST", json: { ...body, provider: body.provider ?? undefined, interval: body.interval ?? undefined } }),
      onSuccess,
    }),
    cancel: useMutation({
      mutationFn: (id: string) => api<{ payments: TeamPayment[]; outcome: string }>(`${url}/${id}/cancel`, { method: "POST" }),
      onSuccess,
    }),
    waive: useMutation({
      mutationFn: (id: string) => api<{ payments: TeamPayment[]; outcome: string }>(`${url}/${id}/waive`, { method: "POST" }),
      onSuccess,
    }),
  };
}

export type BillingOverview = {
  providers: ProviderInfo[];
  default_provider: ProviderName | null;
  provider: ProviderName | null;
  chosen_provider: ProviderName | null;
  currency: string;
  webhooks: Record<"stripe" | "paddle", string>;
  totals: { currency: string; received: number; refunded: number; outstanding: number; monthly: number }[];
  requests: (TeamPayment & { customer: string; company: string | null; project: string; page_id: string })[];
};

export function useBilling(workspaceId: string, enabled: boolean) {
  return useQuery({
    queryKey: ["billing", workspaceId],
    queryFn: () => api<BillingOverview>(`/workspaces/${workspaceId}/billing`),
    enabled,
  });
}

export function useBillingSettings(workspaceId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: { provider?: string; currency?: string }) => api(`/workspaces/${workspaceId}/billing`, { method: "PUT", json: body }),
    onSuccess: () => void qc.invalidateQueries({ queryKey: ["billing", workspaceId] }),
  });
}

// --- the customer -------------------------------------------------------------------------------

/** Where the checkout sends the customer back to, remembered for this tab only: the
 * private link never goes to the payment provider. */
const RETURN_KEY = "ymer-payment-return";

export function rememberReturn(paymentId: string, token: string) {
  try {
    sessionStorage.setItem(`${RETURN_KEY}:${paymentId}`, token);
  } catch {
    // Private mode without storage: the return page explains how to get back.
  }
}

export function recallReturn(paymentId: string): string | null {
  try {
    return sessionStorage.getItem(`${RETURN_KEY}:${paymentId}`);
  } catch {
    return null;
  }
}

export function useCustomerPaymentActions(token: string) {
  const open = (path: string, paymentId: string) =>
    publicApi<{ url: string }>(`/portal/${token}/payments/${paymentId}/${path}`, { method: "POST", json: {} });
  const go = (paymentId: string) => (r: { url: string }) => {
    rememberReturn(paymentId, token);
    window.location.assign(r.url);
  };
  return {
    pay: useMutation({ mutationFn: (id: string) => open("checkout", id), onSuccess: (r, id) => go(id)(r) }),
    manage: useMutation({ mutationFn: (id: string) => open("manage", id), onSuccess: (r, id) => go(id)(r) }),
  };
}

export const paddleSetup = (paymentId: string) =>
  publicApi<{ client_token: string; environment: "sandbox" | "production" }>(`/billing/paddle/${paymentId}`);
