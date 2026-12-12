/** The Factory's API: brief (F1), architecture (F2), build (F3), delivery (F4) and iterating (F5). */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";

import { api } from "@/lib/api";
import { keys as baseKeys } from "@/lib/queries";
import type { Page, PageType, Person } from "@/lib/types";
import type { CustomerSummary } from "@/portal/api";

export type FactoryStage = "sources" | "brief" | "approved" | "architecture" | "planned" | "built" | "released";

/** The run state contract (backend ymer/factory/states.py). retry_wait: a retry waiting out its backoff. */
export type RunStatus = "queued" | "retry_wait" | "running" | "stopping" | "passed" | "failed" | "stopped";

/** Why a build ended. */
export type EndReason =
  | "passed"
  | "stopped"
  | "blocked"
  | "out_of_steps"
  | "out_of_tokens"
  | "out_of_time"
  | "lost_worker"
  | "provider"
  | "sandbox"
  | "reconcile"
  | "error";

/** Why a retry was started by itself. */
export type RetryClass = "lost_worker" | "provider" | "sandbox";

export type FactoryRun = {
  id: string;
  status: RunStatus;
  started_by: Person | null;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  steps: number;
  tokens: number;
  tasks_done: number;
  tasks_total: number;
  summary: string | null;
  error: string | null;
  sandbox: string | null;
  model: string | null;
  /** Which provider ran the model (anthropic, openai, xai, gemini, venice, fake). */
  provider?: string | null;
  /** Skills and connectors the build was given, and what it used. Missing on older servers. */
  agent?: RunAgent;
  attempt?: number;
  retry_of?: string | null;
  heartbeat_at?: string | null;
  /** Durability fields; missing on older servers. */
  end_reason?: EndReason | null;
  retry_class?: RetryClass | null;
  retry_at?: string | null;
  checkpoint?: { tasks: number[]; files: string; event_seq: number | null; at: string } | null;
  limits?: { max_seconds: number | null; max_tokens: number; max_steps: number };
  last_event?: number;
  /** What its model calls used and cost, from the usage ledger. Missing on older servers. */
  usage?: UsageSummary;
};

/** Model calls from the usage ledger. ``cost_usd`` counts priced calls only: it is null
 * when none had a price, and ``cost_complete`` is false when some had none. */
export type UsageSummary = {
  calls: number;
  input_tokens: number;
  output_tokens: number;
  cache_read_tokens: number;
  cache_write_tokens: number;
  tokens: number;
  cost_usd: number | null;
  unpriced_calls: number;
  cost_complete: boolean;
  estimated_calls: number;
  reserved_open: number;
};

export type ModelUsage = UsageSummary & {
  provider: string;
  model: string;
  catalog_id: string | null;
  versions: string[];
  price_sources: string[];
  roles: string[];
};

/** An outside change (a connector tool that writes) a build asked for. */
export type SideEffect = {
  id: string;
  run_id: string | null;
  task_key: number | null;
  connector: string;
  tool: string;
  status: "pending" | "done" | "failed" | "confirmed" | "not_done";
  created_at: string | null;
  finished_at: string | null;
};

export type RunAgent = {
  skills: { name: string; version: number | null }[];
  connectors: string[];
  skills_used: string[];
  connector_calls: number;
};

/** Where one task of a build's frozen plan stands in that build. */
export type PlanTaskStatus = "done" | "building" | "blocked" | "conflict" | "waiting" | "stopped" | "to do";

export type PlanTask = {
  key: number;
  title: string;
  component: string;
  /** Depth in the plan: tasks of one level can be built side by side. */
  level: number;
  /** Keys of the tasks it needs first. */
  needs: number[];
  status: PlanTaskStatus;
  reason: string | null;
  attempts: number;
  conflicts: string[];
};

export type RunPlan = { version: number; digest: string; tasks: PlanTask[] };

export type RunEvent = {
  seq: number;
  kind: "start" | "task" | "note" | "file" | "tests" | "command" | "done" | "blocked" | "finish" | string;
  title: string;
  detail: string | null;
  at: string;
  /** The plan task and attempt the line is about (missing on older servers). */
  task_key?: number | null;
  attempt_id?: string | null;
};

export type FactoryFile = { path: string; size: number; updated_at: string };

export type Changes = { added: string[]; changed: string[]; removed: string[] };

export type FactoryPush = {
  id: string;
  remote: string;
  branch: string;
  status: "pushed" | "unchanged" | "failed";
  commit_sha: string | null;
  error: string | null;
  pushed_by: Person | null;
  created_at: string;
  /** How the push met the branch: the release it upgraded from and the human changes kept. */
  upgrade?: { base_release: number | null; kept: string[]; resolved: Record<string, string> } | null;
};

/** One file changed on both sides, with each side's text to compare. */
export type MergeConflict = {
  path: string;
  kind: "edited" | "deleted";
  base: string | null;
  /** Push: "repo" (the branch) and "ymer" (the release). Import: "factory" and "repo". */
  [side: string]: string | null;
};

/** How a release would land on a branch (push), or a repository on the factory (import). */
export type MergePlan = {
  base_release: number | null;
  head_sha: string | null;
  kept: string[];
  added: string[];
  changed: string[];
  removed: string[];
  merged: string[];
  conflicts: MergeConflict[];
  resolved: Record<string, string>;
  migrations: string[];
  adapted_from: string | null;
  blocked: boolean;
  /** Import plans only. */
  skipped?: string[];
  commit_sha?: string;
};

export type HandoffItem = { key: string; label: string; ok: boolean; detail: string };

export type Handoff = {
  checklist: HandoffItem[];
  ready: boolean;
  manifest: Record<string, unknown> | null;
  artifact: { stored: boolean; digest: string | null; size: number | null };
};

export type FactoryImport = {
  id: string;
  remote: string;
  ref: string;
  commit_sha: string | null;
  tree_digest: string | null;
  status: "imported" | "unchanged" | "failed";
  base_release: number | null;
  details: { kept?: string[]; added?: string[]; changed?: string[]; removed?: string[]; skipped?: string[] };
  error: string | null;
  imported_by: Person | null;
  created_at: string;
};

export type GitTarget = { remote: string; branch: string; token: string; resolutions?: Record<string, string> };
export type ImportTarget = { remote: string; ref: string; token: string; resolutions?: Record<string, string> };

export type FactoryRelease = {
  id: string;
  number: number;
  run_id: string | null;
  stack: string;
  notes: string | null;
  file_count: number;
  size: number;
  changes: Changes;
  approved_by: Person | null;
  created_at: string;
  preview: boolean;
  /** "static": its files open in a frame. "live": its container runs at the factory's preview address. */
  preview_kind: "static" | "live" | null;
  /** Can it be deployed to a server (a static web app or a server app)? */
  deployable?: boolean;
  pushes: FactoryPush[];
  /** Change requests built and shipped in this release. */
  requests: { number: number; title: string }[];
};

export type ChangeStatus = "open" | "planned" | "built" | "released" | "dismissed";

export type ChangeRequest = {
  id: string;
  number: number;
  title: string;
  detail: string;
  origin: "review" | "spec" | "ci" | "customer";
  status: ChangeStatus;
  /** Titles of the tasks planning added for it. */
  tasks: string[];
  release: number | null;
  created_by: Person | null;
  created_at: string;
};

/** A source page edited since the factory last took it in. */
export type SpecChange = { page_id: string; title: string; seen_at: string | null };

export type FactoryBudget = {
  /** Tokens per month; 0 means no limit. */
  limit: number;
  used: number;
  remaining: number | null;
  period_start: string;
  custom: boolean;
  default_limit: number;
  can_edit: boolean;
  /** Held by model calls that are out right now. Missing on older servers. */
  reserved?: number;
  usage?: UsageSummary & { period_start: string; models: ModelUsage[] };
};

export type Delivery = {
  latest_release: FactoryRelease | null;
  release_count: number;
  unreleased: Changes | null;
  git_remote: string | null;
  git_branch: string | null;
  git_hosts: string[];
};

export type CiStatus = "queued" | "running" | "passed" | "failed" | "error";

export type ReviewFinding = {
  severity: "blocker" | "major" | "minor" | "note";
  path: string;
  line?: number;
  message: string;
};

/** Who played a review role, and whose work it judged (``ymer/factory/review.py``). */
export type ReviewRole = {
  role: "evaluator" | "reviewer";
  session: string;
  provider: string | null;
  model: string | null;
  tools: string[];
  builder_runs: string[];
  builder_models: string[];
  previous_release: number | null;
};

export type CiStep = {
  key: "lint" | "build" | "test" | "smoke" | "design" | "container" | "evaluation" | "review" | string;
  name: string;
  command: string;
  status: "passed" | "failed" | "error" | "skipped";
  /** Review steps only: the role's record, verdict and findings. */
  role?: ReviewRole | null;
  verdict?: "approve" | "reject" | null;
  findings?: ReviewFinding[];
  tokens?: number;
  exit_code: number | null;
  timed_out: boolean;
  seconds: number | null;
  /** Present on a single run and on the latest run in the factory. */
  output?: string | null;
};

export type CiRun = {
  id: string;
  number: number;
  status: CiStatus;
  trigger: "build" | "manual" | "mcp";
  run_id: string | null;
  stack: string;
  sandbox: string | null;
  simulated: boolean;
  summary: string | null;
  file_count: number;
  steps: CiStep[];
  /** The fix request a failure opened. */
  change: { number: number; title: string; status: ChangeStatus } | null;
  fix_run_id: string | null;
  started_by: Person | null;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
};

export type Checks = {
  latest: CiRun | null;
  recent: { number: number; status: CiStatus; created_at: string }[];
  /** Share of the recent finished runs that passed, 0..1. */
  pass_rate: number | null;
  /** The "Checks" history database under the factory. */
  page_id: string | null;
  auto_fix: boolean;
  fix_streak: number;
  max_auto_fixes: number;
  gate: boolean;
  /** Why the current files cannot be released yet (null: the checks passed on them). */
  release_blocker: string | null;
  /** Whether a test evaluator and an independent reviewer must approve each release. */
  review?: boolean;
};

export const checksActive = (c: Checks | null | undefined) =>
  !!c?.latest && (c.latest.status === "queued" || c.latest.status === "running");

/** The release button waits for the checks when the server gates releases on them. */
export const releaseBlocked = (f: Factory) => f.checks.gate && !!f.checks.release_blocker;

export type Stack = {
  key: string;
  name: string;
  summary: string;
  good_for: string;
  languages: string;
  test_command: string;
  delivers: string;
  /** From the stack pack; missing on servers older than stack packs. */
  version?: number;
  kind?: string;
  platforms?: string[];
  status?: "supported" | "experimental";
};

export type FactorySource =
  | { page_id: string; title: string; type: PageType; visible: true }
  | { page_id: null; title: null; type: null; visible: false };

export type FactoryQuestion = {
  id: string;
  question: string;
  reason: string;
  status: "open" | "answered" | "dismissed";
  answer: string | null;
  answered_by: Person | null;
  answered_at: string | null;
};

export type Factory = {
  page_id: string;
  stage: FactoryStage;
  can_edit: boolean;
  sources: FactorySource[];
  questions: FactoryQuestion[];
  brief: Page | null;
  brief_generated_at: string | null;
  approved_at: string | null;
  approved_by: Person | null;
  stack: string | null;
  stacks: Stack[];
  architecture: Page | null;
  system_map: Page | null;
  tasks: (Page & { count: number }) | null;
  architecture_generated_at: string | null;
  plan_approved_at: string | null;
  plan_approved_by: Person | null;
  build: {
    latest_run: FactoryRun | null;
    unresolved_changes: SideEffect[];
    file_count: number;
    sandbox: string | null;
  };
  delivery: Delivery;
  changes: ChangeRequest[];
  spec_changes: SpecChange[];
  budget: FactoryBudget;
  checks: Checks;
  /** Set when the factory came in through the customer portal. */
  customer: CustomerSummary | null;
  /** Missing on servers from before model choice. */
  ai?: FactoryAi;
  /** Skills and MCP connectors for builds. Missing on servers from before the agent runtime. */
  agent_tools?: AgentTools;
};

/** A playbook the build agent can load (ymer.factory.skills). */
export type SkillOption = {
  name: string;
  version: number;
  description: string;
  when: string;
  default: boolean;
  builtin: boolean;
};

/** An MCP server an admin approved for builds. No URL path or header is ever sent. */
export type ConnectorOption = {
  id: string;
  label: string;
  host: string;
  /** Tool names builds may call, or "read_only" for the tools the server marks read-only. */
  tools: string[] | "read_only";
};

export type AgentTools = {
  skills_enabled: boolean;
  /** chosen null: the server's default skills. */
  skills: { chosen: string[] | null; effective: string[]; options: SkillOption[] };
  connectors: { chosen: string[]; options: ConnectorOption[] };
};

export type ConnectorCheck = {
  id: string;
  label: string;
  ok: boolean;
  message: string;
  tools: string[];
  hidden: number;
  seconds: number;
};

/** A model this server offers factories (no key or URL is ever sent). */
export type AiModelOption = {
  /** null for the person's own model from their AI settings. */
  id: string | null;
  label: string;
  provider: string;
  provider_label?: string;
  model?: string;
  /** The factory picked a model the server no longer offers. */
  missing?: boolean;
  /** False for a model that cannot call tools: it can plan, not build or review. */
  tools?: boolean;
  /** What its driver can do: tools, parallel_tools, streaming, prompt_cache, thinking, usage. */
  capabilities?: string[];
  /** "responses" for OpenAI's Responses API (the Codex models); absent for chat. */
  api?: string;
  /** US dollars per million tokens and where the figures came from; null when unknown. */
  price?: { input: number; output: number; cache_read: number; cache_write: number; source: string } | null;
  /** The review roles follow the build model (no pick of their own). */
  same_as_build?: boolean;
};

/** The factory-wide default, then the roles that can each override it. */
export type AiKey = "default" | "plan" | "build" | "review";
export type AiRole = "plan" | "build" | "review";

export type FactoryAi = {
  /** Catalog ids per key; null follows the project default, else the person's model
   * or the server default. Older servers send plan and build only. */
  models: Partial<Record<AiKey, string | null>>;
  options: AiModelOption[];
  /** The model each role would use now, for the person looking. */
  effective: Partial<Record<AiRole, AiModelOption | null>>;
};

export type ModelCheck = {
  ok: boolean;
  message: string;
  tokens: number;
  seconds: number;
  provider: string;
  model: string;
};

/** Brief approved, so the architecture step is open (or already done). */
export const briefApproved = (f: Factory) =>
  f.stage === "approved" ||
  f.stage === "architecture" ||
  f.stage === "planned" ||
  f.stage === "built" ||
  f.stage === "released";

/** The plan is approved, so builds can start. */
export const canBuild = (f: Factory) => f.stage === "planned" || f.stage === "built" || f.stage === "released";

/** Files changed since the last release (or since nothing was released). */
export const changeCount = (c: Changes | null | undefined) =>
  c ? c.added.length + c.changed.length + c.removed.length : 0;

/** A passed build with changes not yet released: ready for review. */
export function readyForReview(f: Factory): boolean {
  const run = f.build.latest_run;
  return !!run && run.status === "passed" && changeCount(f.delivery.unreleased) > 0;
}

/** The app exists or is planned, so changes can be requested and planned. */
export const canIterate = canBuild;

export const openChanges = (f: Factory) => f.changes.filter((c) => c.status === "open");

/** Tasks still to build: planned change requests waiting for a passed build. */
export const plannedChanges = (f: Factory) => f.changes.filter((c) => c.status === "planned");

/** Share of the month's budget used, 0..1 (0 when there is no limit). */
export const budgetShare = (b: FactoryBudget) => (b.limit > 0 ? Math.min(1, b.used / b.limit) : 0);

/** "$0.42", or "cost unknown" when no call had a price; "at least" when some had none. */
export function costText(u: Pick<UsageSummary, "cost_usd" | "cost_complete" | "calls">): string {
  if (u.calls === 0) return "$0";
  if (u.cost_usd === null) return "cost unknown";
  const money = u.cost_usd > 0 && u.cost_usd < 0.01 ? "under $0.01" : `$${u.cost_usd.toFixed(2)}`;
  return u.cost_complete ? money : `at least ${money} (some models have no price)`;
}

/** A tooltip on what the calls used: input, cached, output, and what was estimated. */
export function usageTitle(u: UsageSummary): string {
  const parts = [
    `${u.calls} model call${u.calls === 1 ? "" : "s"}`,
    `${u.input_tokens.toLocaleString()} input`,
    `${u.cache_read_tokens.toLocaleString()} cached`,
    `${u.output_tokens.toLocaleString()} output tokens`,
  ];
  if (u.estimated_calls) parts.push(`${u.estimated_calls} without usage from the provider (estimated by size)`);
  if (u.unpriced_calls) parts.push(`${u.unpriced_calls} on a model with no price`);
  return parts.join(", ");
}

/** "1.2M", "850k", "900": short token counts for the budget line. */
export function tokens(n: number): string {
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(n >= 10_000_000 ? 0 : 1).replace(/\.0$/, "")}M`;
  if (n >= 1_000) return `${Math.round(n / 1_000)}k`;
  return String(n);
}

export const runActive = (run: FactoryRun | null | undefined) =>
  !!run &&
  (run.status === "queued" || run.status === "retry_wait" || run.status === "running" || run.status === "stopping");

const END_REASONS: Record<EndReason, string> = {
  passed: "Passed",
  stopped: "Stopped by a person",
  blocked: "A task could not be finished",
  out_of_steps: "Ran out of steps",
  out_of_tokens: "Ran out of tokens",
  out_of_time: "Ran out of time",
  lost_worker: "Its worker stopped responding",
  provider: "The AI provider failed",
  sandbox: "The sandbox failed",
  reconcile: "An outside change needs checking",
  error: "Something went wrong",
};

const RETRY_REASONS: Record<RetryClass, string> = {
  lost_worker: "the last attempt's worker stopped responding",
  provider: "the AI provider was busy or unreachable",
  sandbox: "the sandbox failed",
};

/** Plain words for why a build ended (null while it runs, or on older servers). */
export function endReasonText(run: FactoryRun | null | undefined): string | null {
  return run?.end_reason ? END_REASONS[run.end_reason] ?? run.end_reason : null;
}

/** "Trying again at 14:05 because ..." for a retry waiting out its backoff. */
export function retryText(run: FactoryRun | null | undefined, now: Date = new Date()): string | null {
  if (!run || run.status !== "retry_wait") return null;
  const why = run.retry_class ? RETRY_REASONS[run.retry_class] : "the last attempt ended early";
  if (!run.retry_at) return `Waiting to try again: ${why}.`;
  const at = new Date(run.retry_at);
  const seconds = Math.max(0, Math.round((at.getTime() - now.getTime()) / 1000));
  const when = seconds < 60 ? `in ${seconds} s` : `at ${at.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}`;
  return `Attempt ${run.attempt ?? 2} starts ${when}: ${why}.`;
}

/** Seconds since the worker last reported in (null when not running or unknown). */
export function heartbeatAge(run: FactoryRun | null | undefined, now: Date = new Date()): number | null {
  if (!run?.heartbeat_at || (run.status !== "running" && run.status !== "stopping")) return null;
  return Math.max(0, Math.round((now.getTime() - new Date(run.heartbeat_at).getTime()) / 1000));
}

const POLL_MS = 1500;

const base = (w: string, p: string) => `/workspaces/${w}/factories/${p}`;
export const factoryKey = (w: string, p: string) => ["factory", w, p] as const;

export function useFactory(workspaceId: string, pageId: string) {
  return useQuery({
    queryKey: factoryKey(workspaceId, pageId),
    queryFn: () => api<{ factory: Factory }>(base(workspaceId, pageId)).then((r) => r.factory),
    // Checks run after a build in the background: follow them until they finish.
    refetchInterval: (q) => (checksActive(q.state.data?.checks) || runActive(q.state.data?.build.latest_run) ? POLL_MS : 15_000),
  });
}

/** Every change answers with the whole factory, which replaces the cached copy. */
export function useFactoryMutations(workspaceId: string, pageId: string) {
  const qc = useQueryClient();
  const url = base(workspaceId, pageId);
  const settle = (factory: Factory) => qc.setQueryData(factoryKey(workspaceId, pageId), factory);
  const opts = { onSuccess: (r: { factory: Factory }) => settle(r.factory) };

  return {
    setSources: useMutation({
      mutationFn: (pageIds: string[]) =>
        api<{ factory: Factory }>(`${url}/sources`, {
          method: "PUT",
          json: { page_ids: pageIds },
        }),
      ...opts,
    }),
    writeBrief: useMutation({
      mutationFn: () =>
        api<{ factory: Factory; demo: boolean }>(`${url}/brief`, {
          method: "POST",
        }),
      onSuccess: (r: { factory: Factory }) => {
        settle(r.factory);
        // The brief is a new page under the factory; an earlier one was renamed.
        void qc.invalidateQueries({ queryKey: baseKeys.pages(workspaceId) });
      },
    }),
    answer: useMutation({
      mutationFn: ({ id, ...body }: { id: string; answer?: string; status?: "open" | "dismissed" }) =>
        api<{ factory: Factory }>(`${url}/questions/${id}`, {
          method: "PATCH",
          json: body,
        }),
      ...opts,
    }),
    designArchitecture: useMutation({
      mutationFn: (stack: string | null) =>
        api<{ factory: Factory; demo: boolean }>(`${url}/architecture`, {
          method: "POST",
          json: { stack },
        }),
      onSuccess: (r: { factory: Factory }) => {
        settle(r.factory);
        void qc.invalidateQueries({ queryKey: baseKeys.pages(workspaceId) });
      },
    }),
    approvePlan: useMutation({
      mutationFn: () => api<{ factory: Factory }>(`${url}/approve-plan`, { method: "POST" }),
      ...opts,
    }),
    approve: useMutation({
      mutationFn: () => api<{ factory: Factory }>(`${url}/approve`, { method: "POST" }),
      ...opts,
    }),
    reopen: useMutation({
      mutationFn: () => api<{ factory: Factory }>(`${url}/reopen`, { method: "POST" }),
      ...opts,
    }),
    startRun: useMutation({
      mutationFn: () => api<{ run: FactoryRun }>(`${url}/runs`, { method: "POST" }),
      onSuccess: () =>
        void qc.invalidateQueries({
          queryKey: factoryKey(workspaceId, pageId),
        }),
    }),
    release: useMutation({
      mutationFn: (notes: string) =>
        api<{ release: FactoryRelease; factory: Factory }>(`${url}/releases`, { method: "POST", json: { notes } }),
      onSuccess: (r: { factory: Factory }) => {
        settle(r.factory);
        void qc.invalidateQueries({ queryKey: ["factory-releases", workspaceId, pageId] });
      },
    }),
    pushPlan: useMutation({
      mutationFn: ({ number, ...body }: GitTarget & { number: number }) =>
        api<{ plan: MergePlan & { release: number } }>(`${url}/releases/${number}/push/plan`, {
          method: "POST",
          json: body,
        }),
    }),
    push: useMutation({
      mutationFn: ({ number, ...body }: GitTarget & { number: number; expected_head?: string | null }) =>
        api<{ push: FactoryPush; release: FactoryRelease }>(`${url}/releases/${number}/push`, {
          method: "POST",
          json: body,
        }),
      onSettled: () => {
        void qc.invalidateQueries({ queryKey: factoryKey(workspaceId, pageId) });
        void qc.invalidateQueries({ queryKey: ["factory-releases", workspaceId, pageId] });
      },
    }),
    addChange: useMutation({
      mutationFn: (body: { title: string; detail: string }) =>
        api<{ factory: Factory }>(`${url}/changes`, { method: "POST", json: body }),
      ...opts,
    }),
    updateChange: useMutation({
      mutationFn: ({ id, ...body }: { id: string; title?: string; detail?: string; status?: "open" | "dismissed" }) =>
        api<{ factory: Factory }>(`${url}/changes/${id}`, { method: "PATCH", json: body }),
      ...opts,
    }),
    changesFromSpec: useMutation({
      mutationFn: () =>
        api<{ factory: Factory; created: number; demo: boolean }>(`${url}/changes/from-spec`, { method: "POST" }),
      ...opts,
    }),
    planChanges: useMutation({
      mutationFn: () =>
        api<{ factory: Factory; planned: number; demo: boolean }>(`${url}/changes/plan`, { method: "POST" }),
      onSuccess: (r: { factory: Factory; planned: number }) => {
        settle(r.factory);
        // New rows in the Tasks database.
        void qc.invalidateQueries({ queryKey: ["rows", workspaceId] });
      },
    }),
    setBudget: useMutation({
      mutationFn: (monthlyTokens: number | null) =>
        api<{ budget: FactoryBudget }>(`/workspaces/${workspaceId}/factory-budget`, {
          method: "PUT",
          json: { monthly_tokens: monthlyTokens },
        }),
      onSuccess: () => void qc.invalidateQueries({ queryKey: factoryKey(workspaceId, pageId) }),
    }),
    runChecks: useMutation({
      mutationFn: () => api<{ run: CiRun }>(`${url}/checks`, { method: "POST" }),
      onSuccess: () => void qc.invalidateQueries({ queryKey: factoryKey(workspaceId, pageId) }),
    }),
    setAiModels: useMutation({
      mutationFn: (models: Partial<Record<AiKey, string | null>>) =>
        api<{ factory: Factory }>(`${url}/ai-models`, { method: "PUT", json: models }),
      ...opts,
    }),
    setAgentTools: useMutation({
      mutationFn: (tools: { skills?: string[] | null; connectors: string[] }) =>
        api<{ factory: Factory }>(`${url}/agent-tools`, { method: "PUT", json: tools }),
      ...opts,
    }),
    checkConnector: useMutation({
      mutationFn: (connectorId: string) =>
        api<ConnectorCheck>(`/ai/connectors/${encodeURIComponent(connectorId)}/check`, { method: "POST" }),
    }),
    checkModel: useMutation({
      mutationFn: (modelId: string) =>
        api<ModelCheck>(`/ai/models/${encodeURIComponent(modelId)}/check`, { method: "POST" }),
    }),
    setAutoFix: useMutation({
      mutationFn: (autoFix: boolean) =>
        api<{ factory: Factory }>(`${url}/checks/settings`, { method: "PUT", json: { auto_fix: autoFix } }),
      ...opts,
    }),
    stopRun: useMutation({
      mutationFn: (runId: string) =>
        api<{ run: FactoryRun }>(`${url}/runs/${runId}/stop`, {
          method: "POST",
        }),
      onSuccess: () =>
        void qc.invalidateQueries({
          queryKey: factoryKey(workspaceId, pageId),
        }),
    }),
    resolveSideEffect: useMutation({
      mutationFn: ({ id, made }: { id: string; made: boolean }) =>
        api<{ side_effect: SideEffect }>(`${url}/side-effects/${id}`, { method: "POST", json: { made } }),
      onSuccess: () => {
        void qc.invalidateQueries({
          queryKey: factoryKey(workspaceId, pageId),
        });
      },
    }),
  };
}

/** Add newly fetched log lines, skipping any already shown. */
export function runProgress(run: FactoryRun): number {
  return run.tasks_total > 0 ? Math.max(0, Math.min(100, Math.round(100 * run.tasks_done / run.tasks_total))) : 0;
}

export function mergeEvents(previous: RunEvent[], next: RunEvent[]): RunEvent[] {
  const last = previous.at(-1)?.seq ?? 0;
  const fresh = next.filter((e) => e.seq > last);
  return fresh.length ? [...previous, ...fresh] : previous;
}

/**
 * Follow one build: its status and its log. While the build is active the log is
 * fetched every 1.5 s, asking only for lines after the last one shown. When it ends,
 * the factory (stage, file count) and the Tasks database are refreshed.
 */
export function useFactoryRuns(workspaceId: string, pageId: string) {
  return useQuery({
    queryKey: ["factory-runs", workspaceId, pageId],
    queryFn: () => api<{ runs: FactoryRun[] }>(`${base(workspaceId, pageId)}/runs`).then((r) => r.runs),
    refetchInterval: 5_000,
  });
}

export function useRunLog(workspaceId: string, pageId: string, runId: string | null) {
  const qc = useQueryClient();
  const [run, setRun] = useState<FactoryRun | null>(null);
  const [events, setEvents] = useState<RunEvent[]>([]);
  const [plan, setPlan] = useState<RunPlan | null>(null);
  const [unresolved, setUnresolved] = useState<SideEffect[]>([]);
  const lastSeq = useRef(0);
  const [disconnected, setDisconnected] = useState(false);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    setRun(null);
    setEvents([]);
    setPlan(null);
    setUnresolved([]);
    setDisconnected(false);
    lastSeq.current = 0;
    if (!runId) return;
    let stopped = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const poll = async () => {
      try {
        const r = await api<{
          run: FactoryRun;
          events: RunEvent[];
          plan?: RunPlan | null;
          has_more?: boolean;
          unresolved_changes?: SideEffect[];
        }>(`${base(workspaceId, pageId)}/runs/${runId}?after=${lastSeq.current}`);
        if (stopped) return;
        setDisconnected(false);
        setRun(r.run);
        setPlan(r.plan ?? null);
        setUnresolved(r.unresolved_changes ?? []);
        const latest = r.events.at(-1);
        if (latest) {
          lastSeq.current = latest.seq;
          setEvents((prev) => mergeEvents(prev, r.events));
        }
        if (runActive(r.run) || r.events.length) {
          // Lines missed while disconnected come back in order, a page at a time.
          timer = setTimeout(poll, r.has_more || !runActive(r.run) ? 0 : POLL_MS);
        } else {
          void qc.invalidateQueries({
            queryKey: factoryKey(workspaceId, pageId),
          });
          void qc.invalidateQueries({
            queryKey: ["factory-files", workspaceId, pageId],
          });
          void qc.invalidateQueries({ queryKey: ["rows", workspaceId] });
        }
      } catch {
        if (!stopped) {
          setDisconnected(true);
          timer = setTimeout(poll, POLL_MS * 2);
        }
      }
    };
    void poll();
    return () => {
      stopped = true;
      if (timer) clearTimeout(timer);
    };
  }, [workspaceId, pageId, runId, qc, attempt]);

  const mine = run?.id === runId;
  return {
    run: mine ? run : null,
    events: mine ? events : [],
    plan: mine ? plan : null,
    unresolved: mine ? unresolved : [],
    disconnected,
    retry: () => setAttempt((n) => n + 1),
  };
}

export function useFactoryFiles(workspaceId: string, pageId: string, enabled: boolean, version: string) {
  return useQuery({
    queryKey: ["factory-files", workspaceId, pageId, version],
    queryFn: () => api<{ files: FactoryFile[] }>(`${base(workspaceId, pageId)}/files`).then((r) => r.files),
    enabled,
  });
}

export function useFactoryFile(workspaceId: string, pageId: string, path: string | null, version: string) {
  return useQuery({
    queryKey: ["factory-files", workspaceId, pageId, version, path],
    queryFn: () =>
      api<{ content: string }>(`${base(workspaceId, pageId)}/files/content?path=${encodeURIComponent(path!)}`).then(
        (r) => r.content,
      ),
    enabled: !!path,
  });
}

/** Answers given after the brief was written: the brief does not include them yet. */
export function newAnswers(factory: Factory): number {
  if (!factory.brief_generated_at) return 0;
  const written = new Date(factory.brief_generated_at).getTime();
  return factory.questions.filter(
    (q) => q.status === "answered" && q.answered_at && new Date(q.answered_at).getTime() > written,
  ).length;
}

/** Pages that can be a source: not folders or factories, and not the factory's own brief. */
export function candidateSources(pages: Page[], factory: Factory, query: string): Page[] {
  const chosen = new Set(factory.sources.map((s) => s.page_id));
  const q = query.trim().toLowerCase();
  return pages
    .filter(
      (p) =>
        p.type !== "folder" &&
        p.type !== "factory" &&
        p.id !== factory.brief?.id &&
        p.parent_id !== factory.page_id &&
        !chosen.has(p.id) &&
        (!q || p.title.toLowerCase().includes(q)),
    )
    .slice(0, 50);
}

export type StepState = "done" | "current" | "next" | "later";

/** Brief, Architecture, Build, Review, Deliver: which are done, current or coming next. */
export function stepStates(f: Factory): StepState[] {
  const done =
    f.stage === "released" ? 4 : f.stage === "built" ? 3 : f.stage === "planned" ? 2 : briefApproved(f) ? 1 : 0;
  return [0, 1, 2, 3, 4].map((i) => (i < done ? "done" : i === done ? "current" : "later"));
}

export function useReleases(workspaceId: string, pageId: string, enabled: boolean) {
  return useQuery({
    queryKey: ["factory-releases", workspaceId, pageId],
    queryFn: () =>
      api<{ releases: FactoryRelease[] }>(`${base(workspaceId, pageId)}/releases`).then((r) => r.releases),
    enabled,
  });
}

export type LivePreviewStatus = "queued" | "building" | "starting" | "running" | "failed" | "stopped";

/** A release of a server app running in its own container, at the factory's preview address. */
export type LivePreview = {
  id: string;
  release_number: number | null;
  status: LivePreviewStatus;
  host?: string | null;
  simulated: boolean;
  error: string | null;
  /** The image build or start-up output, when it failed. */
  log: string | null;
  /** Only while it runs: the address with a token that lets this viewer in. */
  url: string | null;
  created_at: string;
  ready_at: string | null;
  expires_at: string | null;
  stopped_at: string | null;
  stop_reason: string | null;
};

export type PreviewAnswer =
  | { kind: "static"; url: string; expires_in: number }
  | { kind: "live"; preview: LivePreview };

export const previewStarting = (p: LivePreview | null | undefined) =>
  !!p && (p.status === "queued" || p.status === "building" || p.status === "starting");

export function previewLink(workspaceId: string, pageId: string, number: number) {
  return api<PreviewAnswer>(`${base(workspaceId, pageId)}/releases/${number}/preview`, {
    method: "POST",
  });
}

const livePreviewKey = (workspaceId: string, pageId: string) => ["factory-live-preview", workspaceId, pageId];

/** The factory's live preview, polled every 2 s while it starts. */
export function useLivePreview(workspaceId: string, pageId: string, enabled: boolean) {
  return useQuery({
    queryKey: livePreviewKey(workspaceId, pageId),
    queryFn: () => api<{ preview: LivePreview | null }>(`${base(workspaceId, pageId)}/preview`).then((r) => r.preview),
    enabled,
    refetchInterval: (q) => (previewStarting(q.state.data) ? 2_000 : 30_000),
  });
}

export function useLivePreviewActions(workspaceId: string, pageId: string) {
  const qc = useQueryClient();
  const set = (p: LivePreview | null) => qc.setQueryData(livePreviewKey(workspaceId, pageId), p);
  return {
    start: useMutation({
      mutationFn: (number: number) => previewLink(workspaceId, pageId, number),
      onSuccess: (r) => {
        if (r.kind === "live") set(r.preview);
      },
    }),
    stop: useMutation({
      mutationFn: () =>
        api<{ preview: LivePreview | null }>(`${base(workspaceId, pageId)}/preview`, { method: "DELETE" }).then((r) => r.preview),
      onSuccess: set,
    }),
  };
}

export const releaseDownloadPath = (workspaceId: string, pageId: string, number: number) =>
  `${base(workspaceId, pageId)}/releases/${number}/download`;

const PLATFORMS: Record<string, string> = {
  web: "Web",
  android: "Android",
  ios: "iOS",
  linux: "Linux",
  macos: "macOS",
  windows: "Windows",
  server: "Server",
};

/** "ios" -> "iOS"; names the list does not know keep their spelling. */
export const platformLabel = (platform: string) => PLATFORMS[platform] ?? platform;

// --- one-step deploy -------------------------------------------------------------------

export type DeployStatus = "queued" | "deploying" | "live" | "failed" | "replaced" | "stopped";

export type Deployment = {
  id: string;
  release_number: number | null;
  kind: "hosted" | "ssh";
  status: DeployStatus;
  url: string | null;
  static: boolean;
  simulated: boolean;
  error: string | null;
  log: string | null;
  by_customer: boolean;
  created_at: string;
  live_at: string | null;
  stopped_at: string | null;
  stop_reason: string | null;
};

export type DeployTarget = {
  kind: "hosted" | "ssh";
  auto_on_accept: boolean;
  /** Why it cannot deploy now, or null. */
  problem: string | null;
  url: string | null;
  name?: string | null;
  host?: string | null;
  port?: number;
  user?: string | null;
  public_port?: number;
  public_url?: string | null;
  /** The server's host key, pinned on the first deploy. */
  host_key?: string | null;
  has_key?: boolean;
  /** Add this line to the server user's ~/.ssh/authorized_keys. */
  public_key?: string | null;
};

export type DeployState = {
  target: DeployTarget | null;
  reconciliation_required: boolean;
  live: Deployment | null;
  deploying: Deployment | null;
  history: Deployment[];
  hosted: { available: boolean; suffix: string | null; scheme: string | null; suggested_name: string };
};

export type DeployTargetInput = {
  kind: "hosted" | "ssh";
  name?: string;
  host?: string;
  port?: number;
  user?: string;
  private_key?: string;
  new_key?: boolean;
  public_port?: number;
  public_url?: string;
  auto_on_accept: boolean;
  forget_host_key?: boolean;
};

export type DeployCheck = { ok: boolean; message: string; host_key?: string; host_key_matches?: boolean };

const deployKey = (workspaceId: string, pageId: string) => ["factory-deploy", workspaceId, pageId];

/** The factory's deploy target and deployments, polled every 3 s while one is going on. */
export function useDeploy(workspaceId: string, pageId: string, enabled = true) {
  return useQuery({
    queryKey: deployKey(workspaceId, pageId),
    queryFn: () => api<DeployState>(`${base(workspaceId, pageId)}/deploy`),
    enabled,
    refetchInterval: (q) => (q.state.data?.deploying ? 3_000 : 60_000),
  });
}

export function useDeployActions(workspaceId: string, pageId: string) {
  const qc = useQueryClient();
  const set = (s: DeployState) => qc.setQueryData(deployKey(workspaceId, pageId), s);
  // A take-down can be refused because the page is behind (a deploy someone else
  // started is running), so the state is read again. The error does not wait for
  // that: when the API cannot be reached, the read is tried again for seconds.
  const refresh = () => {
    void qc.invalidateQueries({ queryKey: deployKey(workspaceId, pageId) });
  };
  return {
    saveTarget: useMutation({
      mutationFn: (body: DeployTargetInput) =>
        api<DeployState>(`${base(workspaceId, pageId)}/deploy/target`, { method: "PUT", json: body }),
      onSuccess: set,
    }),
    check: useMutation({
      mutationFn: () => api<DeployCheck>(`${base(workspaceId, pageId)}/deploy/check`, { method: "POST" }),
    }),
    deploy: useMutation({
      mutationFn: (number: number) =>
        api<DeployState>(`${base(workspaceId, pageId)}/releases/${number}/deploy`, { method: "POST" }),
      onSuccess: set,
    }),
    takeDown: useMutation({
      mutationFn: (confirmReconcile?: boolean) => api<DeployState>(`${base(workspaceId, pageId)}/deploy${confirmReconcile ? "?confirm_reconcile=true" : ""}`, { method: "DELETE" }),
      onSuccess: set,
      onError: refresh,
    }),
    /** The SSH server is gone: close the deployments without contacting it (owners). */
    abandon: useMutation({
      mutationFn: () =>
        api<DeployState>(
          `${base(workspaceId, pageId)}/deploy?confirm_reconcile=true&abandon_remote=true`,
          { method: "DELETE" },
        ),
      onSuccess: set,
      onError: refresh,
    }),
  };
}

// --- portability: handoff checklist and repository imports (roadmap YM-05) ---

export function useHandoff(workspaceId: string, pageId: string, number: number) {
  return useQuery({
    queryKey: ["factory-handoff", workspaceId, pageId, number],
    queryFn: () => api<Handoff>(`${base(workspaceId, pageId)}/releases/${number}/handoff`),
  });
}

export function useImports(workspaceId: string, pageId: string) {
  return useQuery({
    queryKey: ["factory-imports", workspaceId, pageId],
    queryFn: () => api<{ imports: FactoryImport[] }>(`${base(workspaceId, pageId)}/imports`).then((r) => r.imports),
  });
}

export function useImportActions(workspaceId: string, pageId: string) {
  const qc = useQueryClient();
  const url = `${base(workspaceId, pageId)}/imports`;
  return {
    plan: useMutation({
      mutationFn: (body: ImportTarget) => api<{ plan: MergePlan }>(`${url}/plan`, { method: "POST", json: body }),
    }),
    run: useMutation({
      mutationFn: (body: ImportTarget & { expected_sha?: string | null }) =>
        api<{ imported: FactoryImport; plan: MergePlan }>(url, { method: "POST", json: body }),
      onSettled: () => {
        void qc.invalidateQueries({ queryKey: ["factory-imports", workspaceId, pageId] });
        void qc.invalidateQueries({ queryKey: factoryKey(workspaceId, pageId) });
      },
    }),
  };
}
