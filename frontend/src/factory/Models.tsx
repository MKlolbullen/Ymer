/**
 * Which AI models this factory plans, builds and reviews with. The server offers its
 * default plus any models an admin listed (YMER_AI_MODELS); editors pick a project default
 * and, where they want, a model per role, and can check that a model calls tools before a
 * build relies on it. Models that cannot call tools can only plan. Keys never reach the
 * browser.
 */
import { useState } from "react";
import { Link } from "react-router";

import type { Page } from "@/lib/types";

import { useFactoryMutations, type AiKey, type AiModelOption, type Factory } from "./api";
import { errorText, quiet, secondary } from "./ui";

const KEYS: { key: AiKey; label: string; hint: string; tools: boolean }[] = [
  { key: "default", label: "Default", hint: "Every role below that has no pick of its own", tools: true },
  { key: "plan", label: "Plans with", hint: "Brief, architecture and change requests", tools: false },
  { key: "build", label: "Builds with", hint: "The agent that writes and tests the code", tools: true },
  { key: "review", label: "Reviews with", hint: "The test evaluator and the release reviewer", tools: true },
];

const FOLLOW: Record<AiKey, string> = {
  default: "Your own model, or the server default",
  plan: "The project default",
  build: "The project default",
  review: "The project default, else the build's model",
};

const BADGES: Record<string, string> = {
  thinking: "reasons",
  prompt_cache: "caches",
  usage: "reports usage",
  parallel_tools: "parallel tools",
};

export function modelText(option: AiModelOption | null | undefined): string {
  if (!option) return "no model";
  const by = option.provider_label && !option.label.includes(option.provider_label) ? ` · ${option.provider_label}` : "";
  return `${option.label}${by}`;
}

/** What a model can do, in a few words, for the picker. */
export function badges(option: AiModelOption): string[] {
  if (option.tools === false) return ["plans only, no tools"];
  const out: string[] = [];
  if (option.api === "responses") out.push("Responses API");
  for (const c of option.capabilities ?? []) if (BADGES[c]) out.push(BADGES[c]);
  out.push(option.price ? `$${option.price.input}/$${option.price.output} per M tokens` : "price unknown");
  return out;
}

const empty = (): Record<AiKey, string> => ({ default: "", plan: "", build: "", review: "" });

export function ModelLine({ page, factory: f }: { page: Page; factory: Factory }) {
  const { setAiModels, checkModel } = useFactoryMutations(page.workspace_id, page.id);
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState<Record<AiKey, string>>(empty);
  const ai = f.ai;
  if (!ai) return null;
  // Also open when a model is already picked: it may have been withdrawn, or someone may
  // want to pin the server default over their own model.
  const choices = ai.options.length > 1 || Object.values(ai.models).some((m) => m);
  const byId = new Map(ai.options.map((o) => [o.id ?? "", o]));
  const review = ai.effective.review;

  return (
    <div className="mb-4 text-xs text-zinc-500">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        {(["plan", "build"] as const).map((role) => (
          <span key={role} className={ai.effective[role]?.missing ? "text-rose-600" : ""}>
            {role === "plan" ? "Plans with" : "Builds with"}:{" "}
            <span className="font-medium text-zinc-700 dark:text-zinc-200">{modelText(ai.effective[role])}</span>
          </span>
        ))}
        {review && !review.same_as_build && (
          <span className={review.missing ? "text-rose-600" : ""}>
            Reviews with: <span className="font-medium text-zinc-700 dark:text-zinc-200">{modelText(review)}</span>
          </span>
        )}
        {f.can_edit && choices && !editing && (
          <button
            className={quiet}
            onClick={() => {
              setDraft({
                default: ai.models.default ?? "",
                plan: ai.models.plan ?? "",
                build: ai.models.build ?? "",
                review: ai.models.review ?? "",
              });
              checkModel.reset();
              setEditing(true);
            }}
          >
            Change models
          </button>
        )}
        <Link to={`/w/${page.workspace_id}/settings`} className="underline">
          Your AI settings
        </Link>
      </div>
      {editing && (
        <form
          className="mt-2 grid gap-2 rounded-lg border border-zinc-200 p-3 dark:border-zinc-800"
          onSubmit={(e) => {
            e.preventDefault();
            setAiModels.mutate(
              {
                default: draft.default || null,
                plan: draft.plan || null,
                build: draft.build || null,
                review: draft.review || null,
              },
              { onSuccess: () => setEditing(false) },
            );
          }}
        >
          {KEYS.map(({ key, label, hint, tools }) => {
            const picked = draft[key] ? byId.get(draft[key]) : undefined;
            return (
              <div key={key} className="flex flex-wrap items-center gap-2">
                <label className="flex flex-wrap items-center gap-2">
                  <span className="w-24">{label}</span>
                  <select
                    aria-label={`${label}: ${hint}`}
                    value={draft[key]}
                    onChange={(e) => {
                      checkModel.reset();
                      setDraft({ ...draft, [key]: e.target.value });
                    }}
                    className="max-w-80 rounded border bg-transparent px-2 py-1"
                  >
                    <option value="">{FOLLOW[key]}</option>
                    {ai.options.map((o) => (
                      <option key={o.id ?? ""} value={o.id ?? ""} disabled={tools && o.tools === false}>
                        {modelText(o)}
                        {o.tools === false ? " (plans only)" : ""}
                      </option>
                    ))}
                  </select>
                </label>
                <span className="text-zinc-400">{hint}</span>
                {picked && (
                  <span className="flex flex-wrap gap-1" aria-label={`What ${picked.label} can do`}>
                    {badges(picked).map((b) => (
                      <span key={b} className="rounded bg-zinc-100 px-1.5 py-0.5 text-zinc-600 dark:bg-zinc-800 dark:text-zinc-300">
                        {b}
                      </span>
                    ))}
                  </span>
                )}
                {draft[key] && tools && (
                  <button
                    type="button"
                    className={quiet}
                    disabled={checkModel.isPending}
                    onClick={() => checkModel.mutate(draft[key])}
                  >
                    {checkModel.isPending && checkModel.variables === draft[key] ? "Checking…" : "Check it can build"}
                  </button>
                )}
              </div>
            );
          })}
          {checkModel.data && (
            <p role="status" className={checkModel.data.ok ? "text-emerald-700 dark:text-emerald-400" : "text-rose-600"}>
              {checkModel.data.model}: {checkModel.data.message} ({checkModel.data.seconds}s)
            </p>
          )}
          {checkModel.isError && <p role="alert" className="text-rose-600">{errorText(checkModel.error, "The check failed.")}</p>}
          {setAiModels.isError && <p role="alert" className="text-rose-600">{errorText(setAiModels.error, "Could not save.")}</p>}
          <p className="text-zinc-400">
            A model picked here is used for everyone working on this factory. Building and reviewing need a model that
            calls tools. Prices come from the server's model list; a model without one shows its cost as unknown.
          </p>
          <div className="flex gap-2">
            <button type="submit" className={secondary} disabled={setAiModels.isPending}>
              {setAiModels.isPending ? "Saving…" : "Save"}
            </button>
            <button type="button" className={quiet} onClick={() => setEditing(false)}>
              Cancel
            </button>
          </div>
        </form>
      )}
    </div>
  );
}
