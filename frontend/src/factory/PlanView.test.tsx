import { cleanup, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import type { PlanTask, RunPlan } from "./api";
import { PlanView } from "./PlanView";

const task = (key: number, title: string, level: number, extra: Partial<PlanTask> = {}): PlanTask => ({
  key,
  title,
  component: "",
  level,
  needs: [],
  status: "to do",
  reason: null,
  attempts: 0,
  conflicts: [],
  ...extra,
});

const plan: RunPlan = {
  version: 3,
  digest: "d",
  tasks: [
    task(0, "Set up the skeleton", 0, { status: "done", attempts: 1 }),
    task(1, "Add expenses", 1, { needs: [0], status: "building", attempts: 2 }),
    task(2, "Add budgets", 1, {
      needs: [0],
      status: "conflict",
      reason: "Its changes clash with other tasks' changes in src/app.py. A person needs to resolve it.",
      conflicts: ["src/app.py"],
    }),
    task(3, "End-to-end tests", 2, { needs: [1, 2], status: "waiting", reason: "Needs “Add budgets”." }),
  ],
};

afterEach(cleanup);

describe("plan view", () => {
  it("lays the plan out in steps, with tasks of one step side by side", () => {
    render(<PlanView plan={plan} />);
    expect(screen.getByText(/Task plan \(version 3\) · 1 of 4 done/)).toBeTruthy();
    expect(screen.getByText(/up to 2 tasks can be built at once/)).toBeTruthy();
    const steps = within(screen.getByRole("list", { name: "Task plan" })).getAllByText(/^Step \d$/);
    expect(steps.map((s) => s.textContent)).toEqual(["Step 1", "Step 2", "Step 3"]);
  });

  it("says where each task stands and why it is stuck", () => {
    render(<PlanView plan={plan} />);
    expect(screen.getByLabelText("Add expenses: Building").textContent).toContain("try 2");
    const clash = screen.getByLabelText("Add budgets: Needs a person");
    expect(clash.textContent).toContain("src/app.py");
    const last = screen.getByLabelText("End-to-end tests: Waiting");
    expect(last.textContent).toContain("Needs “Add budgets”.");
    expect(last.textContent).toContain("Needs Add expenses, Add budgets");
  });
});
