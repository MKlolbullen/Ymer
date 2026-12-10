/**
 * Portability (roadmap YM-05): the handoff checklist of a release, pushing a release to
 * the customer's repository without overwriting their changes (check first, see the plan,
 * resolve conflicts), and importing a repository back into the factory.
 */
import { CircleAlert, CircleCheck } from "lucide-react";
import { useState } from "react";

import { Icon } from "@/components/icons";
import { formatDateTime, timeAgo } from "@/lib/format";
import type { Page } from "@/lib/types";

import {
  useFactoryMutations,
  useHandoff,
  useImportActions,
  useImports,
  type Factory,
  type FactoryRelease,
  type MergePlan,
} from "./api";
import { errorText, primary, secondary } from "./ui";

const input =
  "w-full rounded-md border border-zinc-300 bg-white px-2.5 py-1.5 text-sm focus:border-brand-500 focus:outline-none dark:border-zinc-700 dark:bg-zinc-900";

const short = (sha: string | null | undefined) => (sha ? sha.slice(0, 7) : "");

export function HandoffChecklist({ page, release }: { page: Page; release: FactoryRelease }) {
  const handoff = useHandoff(page.workspace_id, page.id, release.number);
  if (!handoff.data) return null;
  const { checklist, ready, artifact } = handoff.data;
  return (
    <div className="mt-3 rounded-lg border border-zinc-200 p-3 text-sm dark:border-zinc-800" aria-label="Handoff checklist">
      <p className="mb-2 font-medium">
        Handoff {ready ? "ready" : "needs attention"}
        <span className="ml-2 text-xs font-normal text-zinc-500">
          What the customer gets to run and own the app without Ymer.
        </span>
      </p>
      <ul className="space-y-1">
        {checklist.map((item) => (
          <li key={item.key} className="flex gap-2">
            <Icon
              icon={item.ok ? CircleCheck : CircleAlert}
              className={`mt-0.5 shrink-0 ${item.ok ? "text-emerald-600" : item.key === "lockfiles" ? "text-amber-600" : "text-rose-600"}`}
            />
            <span>
              {item.label}
              {item.detail && <span className="ml-1 text-xs text-zinc-500">{item.detail}</span>}
            </span>
          </li>
        ))}
      </ul>
      {artifact.stored && (
        <p className="mt-2 font-mono text-xs text-zinc-500" title="The release's files in object storage">
          Stored {artifact.digest?.slice(0, 19)}…
        </p>
      )}
    </div>
  );
}

function Paths({ label, paths, tone }: { label: string; paths: string[]; tone: string }) {
  if (!paths.length) return null;
  return (
    <li>
      <span className={`font-medium ${tone}`}>
        {label} ({paths.length}):
      </span>{" "}
      <span className="font-mono text-xs">{paths.slice(0, 12).join(", ")}</span>
      {paths.length > 12 && <span className="text-xs text-zinc-500"> and {paths.length - 12} more</span>}
    </li>
  );
}

/** A push or import plan: what is kept, what changes, migrations, and the conflicts to resolve. */
export function MergePlanView({
  plan,
  sides,
  resolutions,
  onResolve,
}: {
  plan: MergePlan;
  /** [label, key] of the side being merged into, then the incoming one. */
  sides: [[string, string], [string, string]];
  resolutions: Record<string, string>;
  onResolve: (path: string, side: string) => void;
}) {
  return (
    <div className="mt-3 space-y-2 rounded-lg border border-zinc-200 p-3 text-sm dark:border-zinc-800" aria-label="Plan">
      <p>
        {plan.base_release
          ? `Merging against release ${plan.base_release}, the last one delivered here${plan.adapted_from ? " (read from its RELEASE.md)" : ""}.`
          : plan.head_sha
            ? "Ymer has not delivered here before, so files on both sides that differ need a choice."
            : "A new branch: the release is pushed as it is."}
      </p>
      <ul className="space-y-1">
        <Paths label="Kept as people changed them" paths={plan.kept} tone="text-emerald-700 dark:text-emerald-400" />
        <Paths label="Merged line by line" paths={plan.merged} tone="text-emerald-700 dark:text-emerald-400" />
        <Paths label="Added" paths={plan.added} tone="" />
        <Paths label="Updated" paths={plan.changed} tone="" />
        <Paths label="Removed" paths={plan.removed} tone="text-rose-700 dark:text-rose-400" />
        <Paths label="Skipped (binary or too large)" paths={plan.skipped ?? []} tone="text-zinc-500" />
      </ul>
      {plan.migrations.length > 0 && (
        <p className="rounded border border-amber-400 p-2 text-amber-800 dark:text-amber-300">
          New database migrations: <span className="font-mono text-xs">{plan.migrations.join(", ")}</span>. A code
          rollback does not undo them; back up the data before deploying.
        </p>
      )}
      {plan.conflicts.length > 0 && (
        <div>
          <p className="font-medium text-rose-700 dark:text-rose-400">
            {plan.conflicts.length} file(s) changed on both sides. Pick which to keep for each, or merge them by hand
            in the repository and check again.
          </p>
          {plan.conflicts.map((c) => (
            <details key={c.path} className="mt-2 rounded border border-zinc-200 p-2 dark:border-zinc-800" open>
              <summary className="cursor-pointer font-mono text-xs">{c.path}</summary>
              <div className="mt-2 grid gap-2 md:grid-cols-2">
                {sides.map(([label, key]) => (
                  <div key={key}>
                    <label className="flex items-center gap-2 text-xs">
                      <input
                        type="radio"
                        name={`resolve-${c.path}`}
                        checked={resolutions[c.path] === key}
                        onChange={() => onResolve(c.path, key)}
                      />
                      Keep {label}
                    </label>
                    <pre className="mt-1 max-h-48 overflow-auto rounded bg-zinc-50 p-2 text-xs dark:bg-zinc-900">
                      {c[key] ?? "(deleted)"}
                    </pre>
                  </div>
                ))}
              </div>
            </details>
          ))}
        </div>
      )}
    </div>
  );
}

const unresolved = (plan: MergePlan | undefined, resolutions: Record<string, string>) =>
  (plan?.conflicts ?? []).filter((c) => !resolutions[c.path]).length;

export function Push({ page, factory: f, release }: { page: Page; factory: Factory; release: FactoryRelease }) {
  const { push, pushPlan } = useFactoryMutations(page.workspace_id, page.id);
  const [remote, setRemote] = useState(f.delivery.git_remote ?? "");
  const [branch, setBranch] = useState(f.delivery.git_branch ?? "main");
  const [token, setToken] = useState("");
  const [resolutions, setResolutions] = useState<Record<string, string>>({});
  const plan = pushPlan.data?.plan;
  const last = push.data?.push ?? null;
  const target = { number: release.number, remote, branch, token };
  const reset = () => {
    pushPlan.reset();
    setResolutions({});
  };

  return (
    <div className="mt-5">
      <h3 className="mb-1 text-sm font-medium">Push to a git repository</h3>
      <p className="mb-2 text-xs text-zinc-500">
        Check first: Ymer reads the branch and shows how the release lands on it. Changes people made in the repository
        are kept, and Ymer adds one commit on top. It never force-pushes. The token is used for this push only and is
        not saved. Allowed hosts: {f.delivery.git_hosts.join(", ") || "none"}.
      </p>
      {f.can_edit && (
        <form
          onSubmit={(e) => {
            e.preventDefault();
            setResolutions({});
            pushPlan.mutate(target);
          }}
          className="grid gap-2 sm:grid-cols-[minmax(0,2fr)_minmax(0,1fr)]"
        >
          <label className="text-xs">
            <span className="mb-1 block text-zinc-600 dark:text-zinc-400">Repository URL</span>
            <input
              value={remote}
              onChange={(e) => {
                setRemote(e.target.value);
                reset();
              }}
              placeholder="https://github.com/your-team/lunch-vote.git"
              required
              className={input}
            />
          </label>
          <label className="text-xs">
            <span className="mb-1 block text-zinc-600 dark:text-zinc-400">Branch</span>
            <input
              value={branch}
              onChange={(e) => {
                setBranch(e.target.value);
                reset();
              }}
              required
              className={input}
            />
          </label>
          <label className="text-xs sm:col-span-2">
            <span className="mb-1 block text-zinc-600 dark:text-zinc-400">Access token with write access</span>
            <input
              type="password"
              value={token}
              onChange={(e) => setToken(e.target.value)}
              autoComplete="off"
              placeholder="Used once, never stored"
              className={input}
            />
          </label>
          <div className="flex flex-wrap gap-2 sm:col-span-2">
            <button type="submit" disabled={pushPlan.isPending || !remote.trim()} className={secondary}>
              {pushPlan.isPending ? "Checking…" : plan ? "Check again" : "Check the branch"}
            </button>
            {plan && (
              <button
                type="button"
                disabled={push.isPending || unresolved(plan, resolutions) > 0}
                onClick={() =>
                  push.mutate(
                    { ...target, resolutions, expected_head: plan.head_sha },
                    {
                      onSuccess: () => {
                        setToken("");
                        reset();
                      },
                    },
                  )
                }
                className={primary}
              >
                {push.isPending ? "Pushing…" : `Push release ${release.number}`}
              </button>
            )}
          </div>
        </form>
      )}
      {pushPlan.isError && (
        <p role="alert" className="mt-2 text-sm text-rose-600">
          {errorText(pushPlan.error, "The branch could not be read.")}
        </p>
      )}
      {plan && (
        <MergePlanView
          plan={plan}
          sides={[
            ["the repository's", "repo"],
            ["this release's", "ymer"],
          ]}
          resolutions={resolutions}
          onResolve={(path, side) => setResolutions((r) => ({ ...r, [path]: side }))}
        />
      )}
      {push.isError && (
        <p role="alert" className="mt-2 text-sm text-rose-600">
          {errorText(push.error, "The push failed.")}
        </p>
      )}
      {last && last.status !== "failed" && (
        <p className="mt-2 text-sm text-emerald-700 dark:text-emerald-400">
          <Icon icon={CircleCheck} className="mr-1 inline-block align-[-3px]" />
          {last.status === "pushed"
            ? `Pushed to ${last.branch} as ${short(last.commit_sha)}.`
            : `${last.branch} already has this release (${short(last.commit_sha)}).`}
          {last.upgrade?.kept.length ? ` Kept ${last.upgrade.kept.length} change(s) made in the repository.` : ""}
        </p>
      )}
      {release.pushes.length > 0 && (
        <ul className="mt-3 space-y-1 text-xs" aria-label="Pushes">
          {release.pushes.map((p) => (
            <li key={p.id} className="flex flex-wrap gap-x-2 text-zinc-600 dark:text-zinc-400">
              <span className={p.status === "failed" ? "text-rose-600" : "text-emerald-700 dark:text-emerald-400"}>
                {p.status === "pushed" ? "Pushed" : p.status === "unchanged" ? "Up to date" : "Failed"}
              </span>
              <span className="font-mono">
                {p.remote.replace(/^https:\/\//, "")} · {p.branch}
                {p.commit_sha ? ` · ${short(p.commit_sha)}` : ""}
              </span>
              <span title={formatDateTime(p.created_at)}>
                {p.pushed_by?.display_name ?? "Someone"}, {timeAgo(p.created_at)}
              </span>
              {p.error && <span className="basis-full text-rose-600">{p.error}</span>}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

export function ImportRepository({ page, factory: f }: { page: Page; factory: Factory }) {
  const imports = useImports(page.workspace_id, page.id);
  const { plan, run } = useImportActions(page.workspace_id, page.id);
  const [remote, setRemote] = useState(f.delivery.git_remote ?? "");
  const [ref, setRef] = useState(f.delivery.git_branch ?? "main");
  const [token, setToken] = useState("");
  const [resolutions, setResolutions] = useState<Record<string, string>>({});
  const planned = plan.data?.plan;
  const target = { remote, ref, token };
  const reset = () => {
    plan.reset();
    setResolutions({});
  };

  return (
    <div className="mt-5">
      <h3 className="mb-1 text-sm font-medium">Import from a git repository</h3>
      <p className="mb-2 text-xs text-zinc-500">
        Bring changes made in the repository back into the factory, so the next build starts from them. Ymer reads one
        commit (a branch's latest, or the commit you name), records where it came from, and keeps the factory's own
        unreleased changes. Its check scripts and untouched packaging are not taken in.
      </p>
      {f.can_edit && (
        <form
          onSubmit={(e) => {
            e.preventDefault();
            setResolutions({});
            plan.mutate(target);
          }}
          className="grid gap-2 sm:grid-cols-[minmax(0,2fr)_minmax(0,1fr)]"
        >
          <label className="text-xs">
            <span className="mb-1 block text-zinc-600 dark:text-zinc-400">Repository URL</span>
            <input
              value={remote}
              onChange={(e) => {
                setRemote(e.target.value);
                reset();
              }}
              required
              placeholder="https://github.com/your-team/lunch-vote.git"
              className={input}
            />
          </label>
          <label className="text-xs">
            <span className="mb-1 block text-zinc-600 dark:text-zinc-400">Branch or commit</span>
            <input
              value={ref}
              onChange={(e) => {
                setRef(e.target.value);
                reset();
              }}
              required
              className={input}
            />
          </label>
          <label className="text-xs sm:col-span-2">
            <span className="mb-1 block text-zinc-600 dark:text-zinc-400">Access token (for a private repository)</span>
            <input
              type="password"
              value={token}
              onChange={(e) => setToken(e.target.value)}
              autoComplete="off"
              placeholder="Used once, never stored"
              className={input}
            />
          </label>
          <div className="flex flex-wrap gap-2 sm:col-span-2">
            <button type="submit" disabled={plan.isPending || !remote.trim()} className={secondary}>
              {plan.isPending ? "Reading…" : planned ? "Read again" : "Read the repository"}
            </button>
            {planned && (
              <button
                type="button"
                className={primary}
                disabled={run.isPending || unresolved(planned, resolutions) > 0}
                onClick={() =>
                  run.mutate(
                    { ...target, resolutions, expected_sha: planned.commit_sha ?? null },
                    {
                      onSuccess: () => {
                        setToken("");
                        reset();
                      },
                    },
                  )
                }
              >
                {run.isPending ? "Importing…" : `Import ${short(planned.commit_sha)}`}
              </button>
            )}
          </div>
        </form>
      )}
      {(plan.isError || run.isError) && (
        <p role="alert" className="mt-2 text-sm text-rose-600">
          {errorText(plan.error ?? run.error, "The repository could not be imported.")}
        </p>
      )}
      {planned && (
        <MergePlanView
          plan={planned}
          sides={[
            ["the factory's", "factory"],
            ["the repository's", "repo"],
          ]}
          resolutions={resolutions}
          onResolve={(path, side) => setResolutions((r) => ({ ...r, [path]: side }))}
        />
      )}
      {(imports.data?.length ?? 0) > 0 && (
        <ul className="mt-3 space-y-1 text-xs" aria-label="Imports">
          {imports.data!.map((i) => (
            <li key={i.id} className="flex flex-wrap gap-x-2 text-zinc-600 dark:text-zinc-400">
              <span className={i.status === "failed" ? "text-rose-600" : "text-emerald-700 dark:text-emerald-400"}>
                {i.status === "imported" ? "Imported" : i.status === "unchanged" ? "No changes" : "Failed"}
              </span>
              <span className="font-mono" title={i.tree_digest ?? undefined}>
                {i.remote.replace(/^https:\/\//, "")} · {i.ref}
                {i.commit_sha && i.commit_sha !== i.ref ? ` · ${short(i.commit_sha)}` : ""}
              </span>
              {i.base_release && <span>from release {i.base_release}</span>}
              <span title={formatDateTime(i.created_at)}>
                {i.imported_by?.display_name ?? "Someone"}, {timeAgo(i.created_at)}
              </span>
              {i.error && <span className="basis-full text-rose-600">{i.error}</span>}
            </li>
          ))}
        </ul>
      )}
      {!f.can_edit && !imports.data?.length && <p className="text-xs text-zinc-500">No imports yet.</p>}
    </div>
  );
}
