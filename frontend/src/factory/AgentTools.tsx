/**
 * Which skills and MCP connectors this factory's builds may use. Skills are short
 * playbooks the build agent loads when a task calls for one; connectors are outside tool
 * servers an admin approved (YMER_MCP_SERVERS). Editors pick them per factory; a
 * connector turned off here is refused at once, even in a build that is running.
 */
import { useState } from "react";

import type { Page } from "@/lib/types";

import { useFactoryMutations, type AgentTools, type Factory } from "./api";
import { errorText, quiet, secondary } from "./ui";

export function skillsText(tools: AgentTools): string {
  if (!tools.skills_enabled) return "off on this server";
  const { effective, options } = tools.skills;
  if (!options.length) return "none offered";
  if (!effective.length) return "none";
  return effective.length === options.length ? `all ${options.length}` : effective.join(", ");
}

export function connectorsText(tools: AgentTools): string {
  const { chosen, options } = tools.connectors;
  if (!chosen.length) return "none";
  return chosen.map((id) => options.find((o) => o.id === id)?.label ?? id).join(", ");
}

export function AgentToolsLine({ page, factory: f }: { page: Page; factory: Factory }) {
  const { setAgentTools, checkConnector } = useFactoryMutations(page.workspace_id, page.id);
  const [editing, setEditing] = useState(false);
  const [skills, setSkills] = useState<string[]>([]);
  const [connectors, setConnectors] = useState<string[]>([]);
  const tools = f.agent_tools;
  if (!tools) return null;
  const canChoose = tools.skills.options.length > 0 || tools.connectors.options.length > 0;
  const toggle = (list: string[], value: string, on: boolean) =>
    on ? [...list.filter((v) => v !== value), value] : list.filter((v) => v !== value);
  const defaults = tools.skills.options.filter((s) => s.default).map((s) => s.name);
  const sameAsDefaults = skills.length === defaults.length && defaults.every((d) => skills.includes(d));

  return (
    <div className="-mt-2 mb-4 text-xs text-zinc-500">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <span>
          Skills: <span className="font-medium text-zinc-700 dark:text-zinc-200">{skillsText(tools)}</span>
        </span>
        <span>
          Connectors: <span className="font-medium text-zinc-700 dark:text-zinc-200">{connectorsText(tools)}</span>
        </span>
        {f.can_edit && canChoose && !editing && (
          <button
            className={quiet}
            onClick={() => {
              setSkills(tools.skills.effective);
              setConnectors(tools.connectors.chosen);
              checkConnector.reset();
              setEditing(true);
            }}
          >
            Change agent tools
          </button>
        )}
      </div>
      {editing && (
        <form
          className="mt-2 grid gap-3 rounded-lg border border-zinc-200 p-3 dark:border-zinc-800"
          onSubmit={(e) => {
            e.preventDefault();
            setAgentTools.mutate(
              // Keeping exactly the defaults follows the server, so new default skills arrive.
              // With skills turned off on the server, the stored choice is left as it is.
              tools.skills_enabled
                ? { skills: tools.skills.chosen === null && sameAsDefaults ? null : skills, connectors }
                : { connectors },
              { onSuccess: () => setEditing(false) },
            );
          }}
        >
          {tools.skills_enabled && tools.skills.options.length > 0 && (
            <fieldset className="grid gap-1">
              <legend className="mb-1 font-medium text-zinc-700 dark:text-zinc-200">Skills</legend>
              <p className="text-zinc-400">Playbooks the build agent loads when a task fits. Unused skills cost a line each.</p>
              {tools.skills.options.map((s) => (
                <label key={s.name} className="flex items-start gap-2">
                  <input
                    type="checkbox"
                    className="mt-0.5"
                    checked={skills.includes(s.name)}
                    onChange={(e) => setSkills(toggle(skills, s.name, e.target.checked))}
                  />
                  <span>
                    <span className="font-medium text-zinc-700 dark:text-zinc-200">{s.name}</span>
                    {!s.builtin && <span className="ml-1 rounded bg-zinc-100 px-1 dark:bg-zinc-800">added by admin</span>}
                    <span className="block text-zinc-500">{s.description} <span className="text-zinc-400">Use when: {s.when}</span></span>
                  </span>
                </label>
              ))}
            </fieldset>
          )}
          <fieldset className="grid gap-1">
            <legend className="mb-1 font-medium text-zinc-700 dark:text-zinc-200">Connectors</legend>
            {tools.connectors.options.length === 0 ? (
              <p className="text-zinc-400">This server offers no connectors. An admin adds MCP servers with YMER_MCP_SERVERS.</p>
            ) : (
              <>
                <p className="text-zinc-400">
                  Outside tool servers an admin approved. Builds call them from the server, every call is in the build log, and what they send back is treated as data, not instructions.
                </p>
                {tools.connectors.options.map((c) => (
                  <div key={c.id} className="flex flex-wrap items-center gap-2">
                    <label className="flex items-center gap-2">
                      <input
                        type="checkbox"
                        checked={connectors.includes(c.id)}
                        onChange={(e) => setConnectors(toggle(connectors, c.id, e.target.checked))}
                      />
                      <span className="font-medium text-zinc-700 dark:text-zinc-200">{c.label}</span>
                    </label>
                    <span className="text-zinc-400">
                      {c.host} · {c.tools === "read_only" ? "read-only tools" : `${c.tools.length} approved tool${c.tools.length === 1 ? "" : "s"}`}
                    </span>
                    <button type="button" className={quiet} disabled={checkConnector.isPending} onClick={() => checkConnector.mutate(c.id)}>
                      {checkConnector.isPending && checkConnector.variables === c.id ? "Checking…" : "Test connection"}
                    </button>
                  </div>
                ))}
              </>
            )}
          </fieldset>
          {checkConnector.data && (
            <p role="status" className={checkConnector.data.ok ? "text-emerald-700 dark:text-emerald-400" : "text-rose-600"}>
              {checkConnector.data.label}: {checkConnector.data.message}
              {checkConnector.data.tools.length > 0 && ` (${checkConnector.data.tools.join(", ")})`} · {checkConnector.data.seconds}s
            </p>
          )}
          {checkConnector.isError && <p role="alert" className="text-rose-600">{errorText(checkConnector.error, "The check failed.")}</p>}
          {setAgentTools.isError && <p role="alert" className="text-rose-600">{errorText(setAgentTools.error, "Could not save.")}</p>}
          <div className="flex gap-2">
            <button type="submit" className={secondary} disabled={setAgentTools.isPending}>
              {setAgentTools.isPending ? "Saving…" : "Save"}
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
