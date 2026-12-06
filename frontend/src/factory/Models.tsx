/**
 * Which AI models this factory plans and builds with. The server offers its default plus
 * any models an admin listed (YMER_AI_MODELS); editors pick one per role and can check
 * that a model calls tools before a build relies on it. Keys never reach the browser.
 */
import { useState } from "react";
import { Link } from "react-router";

import type { Page } from "@/lib/types";

import { useFactoryMutations, type AiModelOption, type AiRole, type Factory } from "./api";
import { errorText, quiet, secondary } from "./ui";

const ROLES: { role: AiRole; label: string; hint: string }[] = [
  { role: "plan", label: "Plans with", hint: "Brief, architecture and change requests" },
  { role: "build", label: "Builds with", hint: "The agent that writes and tests the code" },
];

const FOLLOW = "Your own model, or the server default";

export function modelText(option: AiModelOption | null | undefined): string {
  if (!option) return "no model";
  const by = option.provider_label && !option.label.includes(option.provider_label) ? ` · ${option.provider_label}` : "";
  return `${option.label}${by}`;
}

export function ModelLine({ page, factory: f }: { page: Page; factory: Factory }) {
  const { setAiModels, checkModel } = useFactoryMutations(page.workspace_id, page.id);
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState<Record<AiRole, string>>({ plan: "", build: "" });
  const ai = f.ai;
  if (!ai) return null;
  // Also open when a model is already picked: it may have been withdrawn, or someone may
  // want to pin the server default over their own model.
  const choices = ai.options.length > 1 || ai.models.plan !== null || ai.models.build !== null;

  return (
    <div className="mb-4 text-xs text-zinc-500">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        {ROLES.map(({ role, label }) => (
          <span key={role} className={ai.effective[role]?.missing ? "text-rose-600" : ""}>
            {label}: <span className="font-medium text-zinc-700 dark:text-zinc-200">{modelText(ai.effective[role])}</span>
          </span>
        ))}
        {f.can_edit && choices && !editing && (
          <button
            className={quiet}
            onClick={() => {
              setDraft({ plan: ai.models.plan ?? "", build: ai.models.build ?? "" });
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
              { plan: draft.plan || null, build: draft.build || null },
              { onSuccess: () => setEditing(false) },
            );
          }}
        >
          {ROLES.map(({ role, label, hint }) => (
            <div key={role} className="flex flex-wrap items-center gap-2">
              <label className="flex flex-wrap items-center gap-2">
                <span className="w-20">{label}</span>
                <select
                  aria-label={`${label}: ${hint}`}
                  value={draft[role]}
                  onChange={(e) => {
                    checkModel.reset();
                    setDraft({ ...draft, [role]: e.target.value });
                  }}
                  className="max-w-72 rounded border bg-transparent px-2 py-1"
                >
                  <option value="">{FOLLOW}</option>
                  {ai.options.map((o) => (
                    <option key={o.id ?? ""} value={o.id ?? ""}>
                      {modelText(o)}
                    </option>
                  ))}
                </select>
              </label>
              <span className="text-zinc-400">{hint}</span>
              {draft[role] && (
                <button
                  type="button"
                  className={quiet}
                  disabled={checkModel.isPending}
                  onClick={() => checkModel.mutate(draft[role])}
                >
                  {checkModel.isPending && checkModel.variables === draft[role] ? "Checking…" : "Check it can build"}
                </button>
              )}
            </div>
          ))}
          {checkModel.data && (
            <p role="status" className={checkModel.data.ok ? "text-emerald-700 dark:text-emerald-400" : "text-rose-600"}>
              {checkModel.data.model}: {checkModel.data.message} ({checkModel.data.seconds}s)
            </p>
          )}
          {checkModel.isError && <p role="alert" className="text-rose-600">{errorText(checkModel.error, "The check failed.")}</p>}
          {setAiModels.isError && <p role="alert" className="text-rose-600">{errorText(setAiModels.error, "Could not save.")}</p>}
          <p className="text-zinc-400">
            A model picked here is used for everyone working on this factory. Builds need a model that calls tools.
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
