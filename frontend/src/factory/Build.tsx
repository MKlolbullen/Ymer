/**
 * Stage F3: build the approved plan. Start (or continue) a build, follow its log while
 * the agent works task by task, stop it, and browse the files it wrote.
 */
import {
  BookOpen,
  CircleCheck,
  Copy,
  Download,
  Dot,
  FilePen,
  Flag,
  FlaskConical,
  GitMerge,
  ListTodo,
  MessageSquare,
  OctagonX,
  Play,
  Plug,
  RotateCcw,
  ShieldCheck,
  Terminal,
} from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { useSearchParams } from "react-router";

import { Icon, type LucideIcon } from "@/components/icons";
import { LineagePanel } from "@/lineage/LineagePanel";
import { useOnline } from "@/offline/connectivity";
import { formatDateTime, timeAgo } from "@/lib/format";
import type { Page } from "@/lib/types";

import { BudgetLine } from "./Changes";
import {
  costText,
  usageTitle,
  canBuild,
  endReasonText,
  heartbeatAge,
  plannedChanges,
  retryText,
  runActive,
  runProgress,
  useFactoryRuns,
  useFactoryFile,
  useFactoryFiles,
  useFactoryMutations,
  useRunLog,
  type Factory,
  type FactoryRun,
  type RunEvent,
  type SideEffect,
} from "./api";
import { PlanView } from "./PlanView";
import { errorText, primary, secondary, Section } from "./ui";

const STATUS: Record<FactoryRun["status"], { label: string; tone: string }> = {
  queued: {
    label: "Waiting to start",
    tone: "border-zinc-300 text-zinc-600 dark:border-zinc-700 dark:text-zinc-300",
  },
  retry_wait: {
    label: "Waiting to try again",
    tone: "border-amber-400 text-amber-700 dark:text-amber-300",
  },
  running: {
    label: "Building",
    tone: "border-brand-500 text-brand-700 dark:text-brand-500",
  },
  stopping: {
    label: "Stopping after this step",
    tone: "border-amber-400 text-amber-700 dark:text-amber-300",
  },
  passed: {
    label: "Passed",
    tone: "border-emerald-500 text-emerald-700 dark:text-emerald-400",
  },
  failed: {
    label: "Failed",
    tone: "border-rose-400 text-rose-700 dark:text-rose-400",
  },
  stopped: {
    label: "Stopped",
    tone: "border-zinc-300 text-zinc-600 dark:border-zinc-700 dark:text-zinc-300",
  },
};

const EVENT_ICON: Record<string, LucideIcon> = {
  start: Play,
  task: ListTodo,
  note: MessageSquare,
  file: FilePen,
  tests: FlaskConical,
  command: Terminal,
  checks: ShieldCheck,
  done: CircleCheck,
  blocked: OctagonX,
  conflict: GitMerge,
  skill: BookOpen,
  connector: Plug,
  retry: RotateCcw,
  finish: Flag,
};

const EventIcon = ({ kind }: { kind: string }) => <Icon icon={EVENT_ICON[kind] ?? Dot} size={14} className="mr-1.5 inline-block align-[-2px]" />;

function eventTone(e: RunEvent) {
  if (e.kind === "tests")
    return e.title.includes("passed") ? "text-emerald-700 dark:text-emerald-400" : "text-rose-700 dark:text-rose-400";
  if (e.kind === "blocked") return "text-rose-700 dark:text-rose-400";
  if (e.kind === "conflict") return "text-amber-700 dark:text-amber-300";
  if (e.kind === "task" || e.kind === "done") return "font-medium";
  if (e.kind === "note") return "text-zinc-500";
  return "";
}

function saveText(name: string, content: string): void {
  const url = URL.createObjectURL(new Blob([content], { type: "application/octet-stream" }));
  const link = document.createElement("a");
  link.href = url;
  link.download = name.split("/").at(-1) || "file.txt";
  document.body.append(link);
  try { link.click(); } finally { link.remove(); window.setTimeout(() => URL.revokeObjectURL(url), 1000); }
}

function RunLog({ events, active }: { events: RunEvent[]; active: boolean }) {
  const [query, setQuery] = useState("");
  const filtered = events.filter((event) => `${event.kind} ${event.title} ${event.detail ?? ""}`.toLowerCase().includes(query.toLowerCase()));
  const box = useRef<HTMLOListElement>(null);
  const pinned = useRef(true);
  useEffect(() => {
    const el = box.current;
    if (el && pinned.current) el.scrollTop = el.scrollHeight;
  }, [events.length]);
  return (
    <>
    <div className="mb-2 flex flex-wrap items-center gap-2">
      <input aria-label="Search build log" placeholder="Filter log…" value={query} onChange={(e) => setQuery(e.target.value)} className="min-w-0 flex-1 rounded border bg-transparent px-2 py-1 text-xs" />
      <button type="button" disabled={!events.length} className={secondary} onClick={() => saveText("build-log.txt", events.map((e) => `[${e.at}] ${e.kind}: ${e.title}\n${e.detail ?? ""}`).join("\n"))}><Icon icon={Download} className="mr-1 inline-block" /> Log</button>
    </div>
    <ol
      ref={box}
      onScroll={(e) => {
        const el = e.currentTarget;
        pinned.current = el.scrollHeight - el.scrollTop - el.clientHeight < 40;
      }}
      aria-label="Build log"
      aria-live="polite"
      className="max-h-96 overflow-y-auto rounded-lg border border-zinc-200 bg-zinc-50 p-2 font-mono text-xs dark:border-zinc-800 dark:bg-zinc-900"
    >
      {filtered.map((e) => (
        <li
          key={e.seq}
          className={`py-0.5 ${e.kind === "task" ? "mt-2 border-t border-zinc-200 pt-2 first:mt-0 first:border-0 first:pt-0.5 dark:border-zinc-800" : ""}`}
        >
          {e.detail &&
          (e.kind === "tests" ||
            e.kind === "command" ||
            e.kind === "blocked" ||
            e.kind === "finish" ||
            e.kind === "connector" ||
            e.kind === "start") ? (
            <details>
              <summary className={`cursor-pointer ${eventTone(e)}`}>
                <EventIcon kind={e.kind} />
                {e.title}
              </summary>
              <pre className="mt-1 ml-5 whitespace-pre-wrap break-words text-zinc-600 dark:text-zinc-400">
                {e.detail}
              </pre>
            </details>
          ) : (
            <span className={eventTone(e)}>
              <EventIcon kind={e.kind} />
              {e.title}
            </span>
          )}
        </li>
      ))}
      {active && <li className="py-0.5 text-zinc-400">…</li>}
      {!filtered.length && !active && <li className="py-0.5 text-zinc-400">{events.length ? "No matching events." : "No log yet."}</li>}
    </ol>
    </>
  );
}

function Files({ page, version }: { page: Page; version: string }) {
  const files = useFactoryFiles(page.workspace_id, page.id, true, version);
  const [path, setPath] = useState<string | null>(null);
  const [query, setQuery] = useState("");
  const [copyStatus, setCopyStatus] = useState("");
  const filtered = (files.data ?? []).filter((file) => file.path.toLowerCase().includes(query.toLowerCase()));
  const shown = filtered.some((file) => file.path === path) ? path : filtered[0]?.path ?? null;
  const content = useFactoryFile(page.workspace_id, page.id, shown, version);
  if (files.isError) return <p role="alert" className="text-sm text-rose-600">Could not load files. <button className="underline" onClick={() => void files.refetch()}>Retry</button></p>;
  if (files.isLoading) return <p className="text-xs text-zinc-500">Loading files…</p>;
  if (!files.data?.length) return <p className="text-xs text-zinc-500">No generated files yet.</p>;
  return (
    <div className="mt-4">
      <h3 className="mb-2 text-sm font-medium">
        Files <span className="font-normal text-zinc-500">({files.data.length})</span>
      </h3>
      <div className="mb-2 flex flex-wrap items-center gap-2">
        <input aria-label="Search generated files" placeholder="Filter files…" value={query} onChange={(e) => { setQuery(e.target.value); setCopyStatus(""); }} className="min-w-0 flex-1 rounded border bg-transparent px-2 py-1 text-xs" />
        <button type="button" className={secondary} disabled={content.data === undefined || content.isError || !shown} onClick={() => { if (shown && content.data !== undefined) saveText(shown, content.data); }}><Icon icon={Download} className="mr-1 inline-block" /> File</button>
        <button type="button" className={secondary} disabled={content.data === undefined || content.isError} onClick={() => { if (!navigator.clipboard) { setCopyStatus("Clipboard unavailable"); return; } if (content.data !== undefined) void navigator.clipboard.writeText(content.data).then(() => setCopyStatus("Copied"), () => setCopyStatus("Copy failed")); }}><Icon icon={Copy} className="mr-1 inline-block" /> Copy</button>
        <span role="status" className="text-xs text-zinc-500">{copyStatus}</span>
      </div>
      <p className="mb-2 text-xs text-zinc-500">Current working files, not a historical snapshot. Download a release ZIP for an immutable version.</p>
      <div className="grid overflow-hidden rounded-lg border border-zinc-200 sm:grid-cols-[minmax(0,14rem)_minmax(0,1fr)] dark:border-zinc-800">
        <ul
          className="max-h-96 overflow-y-auto border-b border-zinc-200 py-1 text-xs sm:border-r sm:border-b-0 dark:border-zinc-800"
          aria-label="Files"
        >
          {filtered.map((f) => (
            <li key={f.path}>
              <button
                onClick={() => { setPath(f.path); setCopyStatus(""); }}
                aria-current={f.path === shown ? "true" : undefined}
                className={`block w-full truncate px-3 py-1 text-left font-mono ${
                  f.path === shown
                    ? "bg-brand-50 text-brand-700 dark:bg-zinc-800 dark:text-brand-500"
                    : "hover:bg-zinc-50 dark:hover:bg-zinc-900"
                }`}
                title={f.path}
              >
                {f.path}
              </button>
            </li>
          ))}
        </ul>
        <pre className="max-h-96 min-h-40 overflow-auto bg-white p-3 font-mono text-xs leading-relaxed dark:bg-zinc-950">
          {content.isError ? "Could not load file. Select it again or retry below." : content.isLoading ? "Loading…" : (content.data ?? "No matching files.")}
        </pre>
      </div>
      {content.isError && <button className={secondary} onClick={() => void content.refetch()}>Retry file</button>}
    </div>
  );
}

/** Re-render every few seconds, so ages and countdowns stay current. */
function useNow(active: boolean, ms = 5000): Date {
  const [now, setNow] = useState(() => new Date());
  useEffect(() => {
    if (!active) return;
    const timer = window.setInterval(() => setNow(new Date()), ms);
    return () => window.clearInterval(timer);
  }, [active, ms]);
  return now;
}

function RunCard({ run }: { run: FactoryRun }) {
  const status = STATUS[run.status] ?? STATUS.queued;
  const when = run.finished_at ?? run.started_at ?? run.created_at;
  const now = useNow(runActive(run));
  const beat = heartbeatAge(run, now);
  const ended = run.status === "failed" ? endReasonText(run) : null;
  const waiting = retryText(run, now);
  return (
    <div className="mb-3">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-sm">
        <span className={`rounded-full border px-2.5 py-0.5 text-xs font-medium ${status.tone}`}>{status.label}</span>
        <span>
          {run.tasks_done} of {run.tasks_total} tasks done
        </span>
        <span className="text-zinc-500">
          {run.steps} steps · {run.tokens.toLocaleString()} tokens
          {run.limits && ` of ${run.limits.max_tokens.toLocaleString()}`}
          {run.usage && run.usage.calls > 0 && (
            <span title={usageTitle(run.usage)}> · {costText(run.usage)}</span>
          )}
        </span>
        {(run.attempt ?? 1) > 1 && <span className="text-zinc-500">Attempt {run.attempt}</span>}
        <span className="text-zinc-500" title={formatDateTime(when)}>
          {run.started_by?.display_name ?? "Someone"} · {timeAgo(when)}
        </span>
        {beat !== null && (
          <span
            className={beat > 120 ? "text-amber-700 dark:text-amber-300" : "text-zinc-500"}
            title="When the worker running this build last reported in"
          >
            Worker seen {beat < 5 ? "just now" : `${beat} s ago`}
          </span>
        )}
      </div>
      {waiting && <p role="status" className="mt-1 text-xs text-amber-700 dark:text-amber-300">{waiting}</p>}
      {ended && <p className="mt-1 text-xs text-zinc-500">Why it ended: {ended}</p>}
    </div>
  );
}

/** Outside changes an attempt sent without hearing back: a person checks, then the build can go on. */
export function UnresolvedChanges({
  changes,
  canEdit,
  onResolve,
  busy,
}: {
  changes: SideEffect[];
  canEdit: boolean;
  onResolve: (id: string, made: boolean) => void;
  busy: boolean;
}) {
  if (!changes.length) return null;
  return (
    <div role="alert" className="mb-3 rounded-lg border border-amber-300 bg-amber-50 p-3 text-sm text-amber-900 dark:border-amber-800 dark:bg-amber-950 dark:text-amber-200">
      <p className="mb-2 font-medium">Check {changes.length === 1 ? "this outside change" : "these outside changes"} before building again</p>
      <p className="mb-2 text-xs">
        A connector change has an uncertain outcome. Even an error can follow a partial write.
        Check the service before deciding. Confirmed changes are not replayed within the same retry chain;
        a new build is a separate operation.
      </p>
      <ul className="space-y-1">
        {changes.map((c) => (
          <li key={c.id} className="flex flex-wrap items-center gap-2">
            <span className="font-mono text-xs">{c.connector}: {c.tool}</span>
            <span className="text-xs text-zinc-600 dark:text-zinc-400">
              Build {c.run_id ? c.run_id.slice(0, 8) : "unknown"} · {c.task_key === null ? "Task unknown" : `Task #${c.task_key}`}
              {c.created_at && (
                <> · <time dateTime={c.created_at} title={formatDateTime(c.created_at)}>{timeAgo(c.created_at)}</time></>
              )}
            </span>
            {canEdit && (
              <>
                <button type="button" className={secondary} disabled={busy} onClick={() => onResolve(c.id, true)}>It was made</button>
                <button type="button" className={secondary} disabled={busy} onClick={() => onResolve(c.id, false)}>It was not made</button>
              </>
            )}
          </li>
        ))}
      </ul>
    </div>
  );
}

export function Build({ page, factory: f }: { page: Page; factory: Factory }) {
  const { startRun, stopRun, resolveSideEffect } = useFactoryMutations(page.workspace_id, page.id);
  const [confirmStop, setConfirmStop] = useState(false);
  const online = useOnline();
  const latest = f.build.latest_run;
  const history = useFactoryRuns(page.workspace_id, page.id);
  const [params, setParams] = useSearchParams();
  const selectedRun = params.get("run");
  const setSelectedRun = (id: string | null) => setParams((old) => { const next = new URLSearchParams(old); if (id) next.set("run", id); else next.delete("run"); return next; }, { replace: true });
  const runId = selectedRun ?? latest?.id ?? null;
  const { run: live, events, plan, disconnected, retry } = useRunLog(page.workspace_id, page.id, runId);
  const run = latest?.id === live?.id ? live ?? latest : latest;
  const inspected = live ?? (runId === latest?.id ? latest : history.data?.find((item) => item.id === runId));
  const active = runActive(run);
  const open = canBuild(f);
  const sandbox = f.build.sandbox;
  const remaining = f.tasks ? f.tasks.count - (run?.tasks_done ?? 0) : 0;
  const changes = plannedChanges(f);

  return (
    <Section
      n={5}
      title="Build"
      hint={
        open
          ? "AI agents work through the tasks in the order their dependencies allow, building independent tasks side by side. For each one an agent writes the code and its tests in its own copy of the files, runs the tests in an isolated sandbox, and the task is marked Done once its changes are merged and the tests pass."
          : "Opens once the plan is approved."
      }
    >
      {open && (
        <>
          {sandbox === null && <p className="mb-3 text-sm text-zinc-500">Builds are turned off on this server.</p>}
          {sandbox === "fake" && (
            <p className="mb-3 text-xs text-amber-700 dark:text-amber-300">
              Demo sandbox: this server runs no code, so tests are only checked for syntax and counted. Set up Docker or
              a hosted Modal sandbox to run them for real.
            </p>
          )}

          {f.can_edit && sandbox && (
            <div className="mb-4 flex flex-wrap items-center gap-3">
              {active && confirmStop ? (
                <span role="group" aria-label="Confirm stopping the build" className="flex flex-wrap items-center gap-2 text-sm">
                  <span>
                    {run?.status === "stopping"
                      ? "Force it to stop? Use this only if the build no longer answers."
                      : run?.status === "running"
                        ? "Stop the build? The running command is cancelled and unfinished tasks go back to To do."
                        : "Stop the build before it starts?"}
                  </span>
                  <button
                    type="button"
                    className={primary}
                    disabled={!online || stopRun.isPending}
                    onClick={() => { if (run) stopRun.mutate(run.id); setConfirmStop(false); }}
                  >
                    Yes, stop it
                  </button>
                  <button type="button" className={secondary} onClick={() => setConfirmStop(false)}>Keep building</button>
                </span>
              ) : active ? (
                <button
                  onClick={() => setConfirmStop(true)}
                  disabled={!online || stopRun.isPending}
                  className={secondary}
                >
                  {run?.status === "stopping" ? "Stopping… (press again to force)" : "Stop the build"}
                </button>
              ) : (
                <button
                  onClick={() => startRun.mutate()}
                  disabled={!online || startRun.isPending}
                  className={run && !changes.length ? secondary : primary}
                >
                  {startRun.isPending
                    ? "Starting…"
                    : !run
                      ? "Start the build"
                      : changes.length
                        ? `Build ${changes.length === 1 ? "the change" : `${changes.length} changes`}`
                        : run.status === "passed"
                          ? "Build again"
                          : run.status === "failed" ? "Retry remaining tasks" : "Continue the build"}
                </button>
              )}
              {!active && changes.length > 0 && (
                <span className="text-xs text-zinc-500">
                  Only the new tasks for {changes.map((c) => `#${c.number}`).join(", ")} are built; Done tasks and their
                  files are kept.
                </span>
              )}
              {!active && !changes.length && run && run.status !== "passed" && remaining > 0 && (
                <span className="text-xs text-zinc-500">
                  Tasks already marked Done are kept; the build picks up from the next one.
                </span>
              )}
            </div>
          )}
          <BudgetLine page={page} factory={f} />
          {(startRun.isError || stopRun.isError) && (
            <p role="alert" className="mb-3 text-sm text-rose-600">
              {errorText(startRun.error ?? stopRun.error, "That did not work.")}
            </p>
          )}

          {run && (
            <>
              <RunCard run={run} />
              <progress aria-label="Build task progress" value={runProgress(run)} max={100} className="mb-2 h-2 w-full accent-brand-600" />
              {run.model && <p className="mb-2 text-xs text-zinc-500">Model: {run.model}{run.provider && run.provider !== "fake" ? ` (${run.provider})` : ""} · Sandbox: {run.sandbox ?? "unknown"}</p>}
              {run.status === "passed" && run.summary && (
                <p className="mb-3 rounded-lg border border-emerald-300 bg-emerald-50 p-3 text-sm text-emerald-800 dark:border-emerald-800 dark:bg-emerald-950 dark:text-emerald-300">
                  <Icon icon={CircleCheck} className="mr-1 inline-block align-[-3px]" />{run.summary} Review it below and approve it as a release.
                </p>
              )}
              <UnresolvedChanges
                changes={f.build.unresolved_changes ?? []}
                canEdit={f.can_edit}
                busy={resolveSideEffect.isPending}
                onResolve={(id, made) => resolveSideEffect.mutate({ id, made })}
              />
              {run.error && (
                <p
                  role="alert"
                  className="mb-3 rounded-lg border border-rose-300 bg-rose-50 p-3 text-sm text-rose-800 dark:border-rose-900 dark:bg-rose-950 dark:text-rose-300"
                >
                  {run.error}
                </p>
              )}
              <div className="mb-2 flex flex-wrap items-center gap-2">
                <label className="text-xs">Inspect build <select value={selectedRun ?? ""} onChange={(e) => setSelectedRun(e.target.value || null)} className="ml-1 max-w-60 rounded border bg-transparent px-2 py-1">
                  <option value="">Latest run</option>
                  {selectedRun && !history.data?.some((item) => item.id === selectedRun) && <option value={selectedRun}>Selected run {selectedRun.slice(0, 8)}</option>}
                  {(history.data ?? []).map((item) => <option key={item.id} value={item.id}>{formatDateTime(item.created_at)} · {item.status}</option>)}
                </select></label>
                {history.isError && <button className="text-xs underline" onClick={() => void history.refetch()}>Retry history</button>}
              </div>
              {inspected && inspected.id !== latest?.id && <RunCard run={inspected} />}
              {plan && plan.tasks.length > 0 && <PlanView plan={plan} />}
              {disconnected && <p role="status" className="mb-2 text-xs text-amber-700 dark:text-amber-300">Log connection interrupted. Retrying automatically. <button className="underline" onClick={retry}>Retry now</button></p>}
              <RunLog key={runId} events={events} active={runActive(inspected)} />
              {inspected && <LineagePanel key={inspected.id} workspaceId={page.workspace_id} kind="run" id={inspected.id} />}
            </>
          )}
          <Files page={page} version={`${run?.id ?? "none"}-${run?.status ?? ""}-${f.build.file_count}`} />
        </>
      )}
    </Section>
  );
}
