/**
 * The customer portal's API.
 *
 * Public calls (the intake form and the customer's project page) never send Ymer's login
 * cookies: the link in the address bar is the customer's only credential. Team calls go
 * through the normal signed-in `api` helper.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { api, ApiError } from "@/lib/api";
import { factoryKey, previewStarting, type LivePreview } from "@/factory/api";

import type { Payment } from "./billing";

const API_BASE = import.meta.env.VITE_API_BASE_URL ?? "/api";

export const PLATFORM_NAMES: Record<string, string> = {
  web: "Web app",
  android: "Android",
  ios: "iPhone and iPad",
  windows: "Windows",
  macos: "Mac",
  linux: "Linux",
  api: "API or backend service",
  cli: "Command line tool",
  other: "Something else",
};

export type CustomerStage = "received" | "brief" | "design" | "build" | "review" | "delivered" | "declined";
export type CustomerStatus = "new" | "active" | "declined" | "closed";

export type CustomerEvent = {
  id: string;
  kind:
    | "submitted"
    | "message"
    | "answer"
    | "signoff"
    | "accepted"
    | "declined"
    | "release_accepted"
    | "changes_requested"
    | "payment_requested"
    | "payment_received";
  author: "customer" | "team";
  /** The member's display name on team events. */
  name: string | null;
  body: string;
  release: number | null;
  at: string;
};

export type PortalQuestion = {
  id: string;
  question: string;
  reason: string;
  status: "open" | "answered";
  answer: string | null;
};

export type PortalRelease = {
  number: number;
  notes: string | null;
  created_at: string;
  preview: boolean;
  preview_kind: "static" | "live" | null;
  requests: { number: number; title: string }[];
  decision: "accepted" | "changes" | null;
};

export type PortalProject = {
  title: string;
  /** The workspace's name: the team building it. */
  team: string;
  name: string;
  company: string | null;
  status: CustomerStatus;
  stage: CustomerStage;
  stage_text: string;
  steps: { key: string; label: string }[];
  decline_reason: string | null;
  request: string | null;
  brief: string | null;
  brief_signed: boolean;
  signed_at: string | null;
  can_answer: boolean;
  can_sign: boolean;
  questions: PortalQuestion[];
  releases: PortalRelease[];
  can_request_changes: boolean;
  /** Where the app is live, and a deploy going on (null before the first deploy). */
  live: {
    url: string | null;
    release_number: number | null;
    live_at: string | null;
    /** A demo server recorded the deploy, but nothing runs at the address. */
    simulated?: boolean;
    deploying_release: number | null;
  } | null;
  /** Payments the team asked for (``ymer.billing``). */
  payments: Payment[];
  /** The download and going live wait for a payment. */
  delivery_waits_for_payment: boolean;
  /** They wait, but for nothing the customer can pay (a refunded or ended payment the team lets go). */
  delivery_waits_for_team?: boolean;
  events: CustomerEvent[];
  submitted_at: string;
};

export type IntakeForm = { title: string; intro: string; team: string; platforms: string[]; emails?: boolean };

export type IntakeAnswers = {
  name: string;
  email: string;
  company: string;
  title: string;
  idea: string;
  goals: string;
  audience: string;
  platforms: string[];
  timeline: string;
  budget: string;
  website: string;
};

async function toError(response: Response): Promise<ApiError> {
  try {
    const body = await response.json();
    return new ApiError(response.status, body.message ?? response.statusText, body.errors);
  } catch {
    return new ApiError(response.status, `${response.status} ${response.statusText}`);
  }
}

/** A call to a public portal route: no cookies, no cache, no referrer. */
export async function publicApi<T>(path: string, init: { method?: string; json?: unknown } = {}): Promise<T> {
  const response = await fetch(`${API_BASE}${path}`, {
    method: init.method ?? "GET",
    headers: {
      Accept: "application/json",
      ...(init.json !== undefined ? { "Content-Type": "application/json" } : {}),
    },
    body: init.json !== undefined ? JSON.stringify(init.json) : undefined,
    credentials: "omit",
    cache: "no-store",
    referrerPolicy: "no-referrer",
  });
  if (!response.ok) throw await toError(response);
  return (await response.json()) as T;
}

/** The first field error, else the message. */
export function problem(error: unknown): string | null {
  if (!error) return null;
  if (error instanceof ApiError) return error.errors?.[0]?.message?.replace(/^Value error, /, "") ?? error.message;
  return "Something went wrong. Check your connection and try again.";
}

// --- the customer's project ---------------------------------------------------------------

const portalKey = (token: string) => ["portal", token] as const;

export function usePortalProject(token: string) {
  return useQuery({
    queryKey: portalKey(token),
    queryFn: () => publicApi<{ project: PortalProject }>(`/portal/${token}`).then((r) => r.project),
    refetchInterval: 30_000,
    retry: false,
  });
}

export function usePortalActions(token: string) {
  const qc = useQueryClient();
  const base = `/portal/${token}`;
  const settle = { onSuccess: (r: { project: PortalProject }) => qc.setQueryData(portalKey(token), r.project) };
  const post = (path: string, json?: unknown) => publicApi<{ project: PortalProject }>(`${base}${path}`, { method: "POST", json: json ?? {} });
  return {
    message: useMutation({ mutationFn: (body: string) => post("/messages", { body }), ...settle }),
    answer: useMutation({ mutationFn: ({ id, answer }: { id: string; answer: string }) => post(`/questions/${id}`, { answer }), ...settle }),
    signoff: useMutation({ mutationFn: () => post("/signoff"), ...settle }),
    accept: useMutation({ mutationFn: ({ number, comment }: { number: number; comment: string }) => post(`/releases/${number}/accept`, { comment }), ...settle }),
    changes: useMutation({
      mutationFn: ({ number, title, detail }: { number: number; title: string; detail: string }) => post(`/releases/${number}/changes`, { title, detail }),
      ...settle,
    }),
    preview: useMutation({
      mutationFn: (number: number) =>
        publicApi<{ kind: "static"; url: string } | { kind: "live"; preview: LivePreview }>(`${base}/releases/${number}/preview`, {
          method: "POST",
          json: {},
        }),
      onSuccess: (r) => {
        if (r.kind === "live") qc.setQueryData(livePreviewKey(token), r.preview);
      },
    }),
  };
}

const livePreviewKey = (token: string) => ["portal-live-preview", token] as const;

/** The project's live preview (a server app running for the customer to try). */
export function usePortalLivePreview(token: string, enabled: boolean) {
  return useQuery({
    queryKey: livePreviewKey(token),
    queryFn: () => publicApi<{ preview: LivePreview | null }>(`/portal/${token}/preview`).then((r) => r.preview),
    enabled,
    refetchInterval: (q) => (previewStarting(q.state.data) ? 2_000 : 30_000),
    retry: false,
  });
}

export const portalDownloadUrl = (token: string, number: number) => `${API_BASE}/portal/${token}/releases/${number}/download`;

// --- the team's side ------------------------------------------------------------------------

export type TeamCustomer = {
  id: string;
  name: string;
  email: string;
  company: string | null;
  status: CustomerStatus;
  stage: CustomerStage;
  decline_reason: string | null;
  require_signoff: boolean;
  brief_signed: boolean;
  signed_at: string | null;
  link_active: boolean;
  link_issued_at: string | null;
  last_seen_at: string | null;
  submitted_at: string;
  events: CustomerEvent[];
};

export type CustomerSummary = {
  name: string;
  company: string | null;
  status: CustomerStatus;
  require_signoff: boolean;
  brief_signed: boolean;
};

const customerKey = (w: string, p: string) => ["factory-customer", w, p] as const;

export function useCustomer(workspaceId: string, pageId: string) {
  return useQuery({
    queryKey: customerKey(workspaceId, pageId),
    queryFn: () => api<{ customer: TeamCustomer }>(`/workspaces/${workspaceId}/factories/${pageId}/customer`).then((r) => r.customer),
    refetchInterval: 30_000,
  });
}

export function useCustomerActions(workspaceId: string, pageId: string) {
  const qc = useQueryClient();
  const url = `/workspaces/${workspaceId}/factories/${pageId}/customer`;
  const onSuccess = (r: { customer: TeamCustomer }) => {
    qc.setQueryData(customerKey(workspaceId, pageId), r.customer);
    // The factory shows the customer's status and sign-off too.
    void qc.invalidateQueries({ queryKey: factoryKey(workspaceId, pageId) });
    void qc.invalidateQueries({ queryKey: ["intake-portal", workspaceId] });
  };
  type Answer = { customer: TeamCustomer; path?: string; emailed?: boolean };
  const call = (path: string, method = "POST", json?: unknown) => api<Answer>(`${url}${path}`, { method, json });
  return {
    accept: useMutation({ mutationFn: () => call("/accept"), onSuccess }),
    decline: useMutation({ mutationFn: (reason: string) => call("/decline", "POST", { reason }), onSuccess }),
    close: useMutation({ mutationFn: () => call("/close"), onSuccess }),
    message: useMutation({ mutationFn: (body: string) => call("/messages", "POST", { body }), onSuccess }),
    settings: useMutation({ mutationFn: (requireSignoff: boolean) => call("", "PATCH", { require_signoff: requireSignoff }), onSuccess }),
    newLink: useMutation({ mutationFn: () => call("/link"), onSuccess }),
    revokeLink: useMutation({ mutationFn: () => call("/link", "DELETE"), onSuccess }),
  };
}

export type IntakePortal = {
  enabled: boolean;
  title: string;
  intro: string;
  path: string;
  folder_page_id: string | null;
  /** Email customers about their project's steps (when the server sends email). */
  email_customers: boolean;
  /** Email the team when a customer does something. */
  email_team: boolean;
  /** Where the team's notices go; null: the workspace's owners. */
  team_email: string | null;
};
export type CustomerListItem = Omit<TeamCustomer, "events"> & { page_id: string; title: string };

export function useIntakePortal(workspaceId: string) {
  return useQuery({
    queryKey: ["intake-portal", workspaceId],
    queryFn: () =>
      api<{ portal: IntakePortal | null; can_edit: boolean; email: boolean; projects: CustomerListItem[] }>(
        `/workspaces/${workspaceId}/intake-portal`,
      ),
  });
}

export function useIntakePortalActions(workspaceId: string) {
  const qc = useQueryClient();
  const onSuccess = () => void qc.invalidateQueries({ queryKey: ["intake-portal", workspaceId] });
  return {
    save: useMutation({
      mutationFn: (
        body: Partial<Pick<IntakePortal, "enabled" | "title" | "intro" | "email_customers" | "email_team">> & { team_email?: string },
      ) =>
        api<{ portal: IntakePortal }>(`/workspaces/${workspaceId}/intake-portal`, { method: "PUT", json: body }),
      onSuccess,
    }),
    rotate: useMutation({
      mutationFn: () => api<{ portal: IntakePortal }>(`/workspaces/${workspaceId}/intake-portal/rotate`, { method: "POST" }),
      onSuccess,
    }),
  };
}

/** Ask for new private links by email, for the projects sent in from this address. */
export const requestLostLink = (email: string) =>
  publicApi<{ sent: boolean }>("/portal/lost-link", { method: "POST", json: { email } });

/** A full link to share, from a path the API answered. */
export const absolute = (path: string) => `${window.location.origin}${path}`;

export const STAGE_LABEL: Record<CustomerStage, string> = {
  received: "Received",
  brief: "Brief",
  design: "Design",
  build: "Build",
  review: "Customer review",
  delivered: "Delivered",
  declined: "Declined",
};

/** What a timeline entry says, in a few words. */
export function eventTitle(e: CustomerEvent, viewer: "customer" | "team"): string {
  const who = e.author === "team" ? (e.name ?? "The team") : viewer === "customer" ? "You" : "Customer";
  switch (e.kind) {
    case "submitted":
      return `${who} sent the request in`;
    case "message":
      return who;
    case "answer":
      return `${who} answered a question`;
    case "signoff":
      return `${who} signed off the brief`;
    case "accepted":
      return `${who} took the request on`;
    case "declined":
      return `${who} declined the request`;
    case "release_accepted":
      return `${who} accepted release ${e.release}`;
    case "changes_requested":
      return `${who} asked for changes to release ${e.release}`;
    case "payment_requested":
      return `${who} asked for a payment`;
    case "payment_received":
      return viewer === "customer" ? "You paid" : "Customer paid";
    default:
      return who;
  }
}
