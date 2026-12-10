/**
 * A build's task plan as columns: each column is one level of the plan, so the tasks in
 * a column can be built side by side once the columns before it are done. Every card
 * says where its task stands in this build, and why when it is stuck.
 */
import { CircleCheck, Clock, GitMerge, Hourglass, LoaderCircle, OctagonX, Square } from "lucide-react";

import { Icon, type LucideIcon } from "@/components/icons";

import type { PlanTask, PlanTaskStatus, RunPlan } from "./api";

const LOOK: Record<PlanTaskStatus, { label: string; icon: LucideIcon; tone: string }> = {
  done: {
    label: "Done",
    icon: CircleCheck,
    tone: "border-emerald-300 bg-emerald-50 text-emerald-800 dark:border-emerald-800 dark:bg-emerald-950 dark:text-emerald-300",
  },
  building: {
    label: "Building",
    icon: LoaderCircle,
    tone: "border-brand-500 bg-brand-50 text-brand-700 dark:bg-zinc-900 dark:text-brand-500",
  },
  blocked: {
    label: "Blocked",
    icon: OctagonX,
    tone: "border-rose-300 bg-rose-50 text-rose-800 dark:border-rose-900 dark:bg-rose-950 dark:text-rose-300",
  },
  conflict: {
    label: "Needs a person",
    icon: GitMerge,
    tone: "border-amber-300 bg-amber-50 text-amber-800 dark:border-amber-800 dark:bg-amber-950 dark:text-amber-300",
  },
  waiting: {
    label: "Waiting",
    icon: Hourglass,
    tone: "border-zinc-300 text-zinc-600 dark:border-zinc-700 dark:text-zinc-400",
  },
  stopped: {
    label: "Stopped",
    icon: Square,
    tone: "border-zinc-300 text-zinc-600 dark:border-zinc-700 dark:text-zinc-400",
  },
  "to do": {
    label: "To do",
    icon: Clock,
    tone: "border-zinc-200 text-zinc-600 dark:border-zinc-800 dark:text-zinc-400",
  },
};

function TaskCard({ task, names }: { task: PlanTask; names: Map<number, string> }) {
  const look = LOOK[task.status];
  return (
    <li className={`rounded-lg border p-2 text-xs ${look.tone}`} aria-label={`${task.title}: ${look.label}`}>
      <div className="flex items-start gap-1.5">
        <Icon icon={look.icon} size={14} className={`mt-0.5 shrink-0 ${task.status === "building" ? "animate-spin" : ""}`} />
        <div className="min-w-0">
          <p className="font-medium break-words text-zinc-900 dark:text-zinc-100">{task.title}</p>
          <p>
            {look.label}
            {task.attempts > 1 && ` · try ${task.attempts}`}
            {task.component && <span className="text-zinc-500"> · {task.component}</span>}
          </p>
          {task.reason && <p className="mt-1 break-words">{task.reason}</p>}
          {task.conflicts.length > 0 && (
            <p className="mt-1 break-all font-mono">{task.conflicts.join(", ")}</p>
          )}
          {task.needs.length > 0 && (
            <p className="mt-1 text-zinc-500">Needs {task.needs.map((k) => names.get(k)).join(", ")}</p>
          )}
        </div>
      </div>
    </li>
  );
}

export function PlanView({ plan }: { plan: RunPlan }) {
  const names = new Map(plan.tasks.map((t) => [t.key, t.title]));
  const levels = Math.max(0, ...plan.tasks.map((t) => t.level)) + 1;
  const columns = Array.from({ length: levels }, (_, level) => plan.tasks.filter((t) => t.level === level));
  const widest = Math.max(...columns.map((c) => c.length));
  const done = plan.tasks.filter((t) => t.status === "done").length;
  return (
    <details className="mb-3 rounded-lg border p-3" open>
      <summary className="cursor-pointer text-sm font-medium">
        Task plan (version {plan.version}) · {done} of {plan.tasks.length} done
        {widest > 1 && <span className="font-normal text-zinc-500"> · up to {widest} tasks can be built at once</span>}
      </summary>
      <p className="mt-1 mb-2 text-xs text-zinc-500">
        Each column can start once the columns before it are done; tasks in a column are built side by side, each in
        its own copy of the files, and their changes are merged when they finish.
      </p>
      <ol className="flex gap-3 overflow-x-auto pb-1" aria-label="Task plan">
        {columns.map((tasks, level) => (
          <li key={level} className="w-56 shrink-0">
            <p className="mb-1 text-xs font-medium text-zinc-500">Step {level + 1}</p>
            <ul className="space-y-2">
              {tasks.map((task) => (
                <TaskCard key={task.key} task={task} names={names} />
              ))}
            </ul>
          </li>
        ))}
      </ol>
    </details>
  );
}
