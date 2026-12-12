import { describe, expect, it } from "vitest";

import type { Page } from "@/lib/types";

import { passRateText, stepRows, verdictText } from "./Checks";
import { connectorsText, skillsText } from "./AgentTools";
import { modelText } from "./Models";
import {
  briefApproved,
  budgetShare,
  canBuild,
  candidateSources,
  endReasonText,
  heartbeatAge,
  mergeEvents,
  newAnswers,
  openChanges,
  platformLabel,
  plannedChanges,
  readyForReview,
  releaseBlocked,
  retryText,
  runActive,
  runProgress,
  stepStates,
  tokens,
  type ChangeRequest,
  type CiRun,
  type Factory,
  type FactoryRun,
  type RunEvent,
} from "./api";

const page = (id: string, title: string, extra: Partial<Page> = {}): Page => ({
  id,
  workspace_id: "w",
  parent_id: null,
  type: "document",
  title,
  position: 0,
  my_role: "editor",
  created_at: "2026-11-25T10:00:00Z",
  updated_at: "2026-11-25T10:00:00Z",
  ...extra,
});

const factory = (extra: Partial<Factory> = {}): Factory => ({
  page_id: "f",
  stage: "brief",
  can_edit: true,
  sources: [],
  questions: [],
  brief: null,
  brief_generated_at: null,
  approved_at: null,
  approved_by: null,
  stack: null,
  stacks: [],
  architecture: null,
  system_map: null,
  tasks: null,
  architecture_generated_at: null,
  plan_approved_at: null,
  plan_approved_by: null,
  build: { latest_run: null, unresolved_changes: [], file_count: 0, sandbox: "fake" },
  delivery: {
    latest_release: null,
    release_count: 0,
    unreleased: null,
    git_remote: null,
    git_branch: null,
    git_hosts: ["github.com"],
  },
  changes: [],
  spec_changes: [],
  budget: {
    limit: 20_000_000,
    used: 0,
    remaining: 20_000_000,
    period_start: "2026-11-01T00:00:00+00:00",
    custom: false,
    default_limit: 20_000_000,
    can_edit: false,
  },
  checks: {
    latest: null,
    recent: [],
    pass_rate: null,
    page_id: null,
    auto_fix: false,
    fix_streak: 0,
    max_auto_fixes: 3,
    gate: true,
    release_blocker: null,
  },
  customer: null,
  ...extra,
});

const change = (number: number, status: ChangeRequest["status"]): ChangeRequest => ({
  id: `c${number}`,
  number,
  title: `Change ${number}`,
  detail: "",
  origin: "review",
  status,
  tasks: [],
  release: null,
  created_by: null,
  created_at: "2026-11-25T10:00:00Z",
});

describe("candidateSources", () => {
  it("leaves out folders, factories, chosen pages and the factory's own pages", () => {
    const pages = [
      page("a", "Spec"),
      page("b", "Folder", { type: "folder" }),
      page("f", "The factory", { type: "factory" }),
      page("brief", "Brief", { parent_id: "f" }),
      page("c", "Chosen"),
      page("d", "Sketch", { type: "drawing" }),
    ];
    const f = factory({ sources: [{ page_id: "c", title: "Chosen", type: "document", visible: true }] });
    expect(candidateSources(pages, f, "").map((p) => p.id)).toEqual(["a", "d"]);
    expect(candidateSources(pages, f, "ske").map((p) => p.id)).toEqual(["d"]);
  });
});

describe("newAnswers", () => {
  it("counts answers given after the brief was written", () => {
    const q = (answered_at: string | null, status: "open" | "answered" = "answered") => ({
      id: answered_at ?? "x",
      question: "?",
      reason: "",
      status,
      answer: status === "answered" ? "yes" : null,
      answered_by: null,
      answered_at,
    });
    const f = factory({
      brief_generated_at: "2026-11-25T10:00:00Z",
      questions: [q("2026-11-25T09:00:00Z"), q("2026-11-25T11:00:00Z"), q(null, "open")],
    });
    expect(newAnswers(f)).toBe(1);
    expect(newAnswers(factory())).toBe(0);
  });
});

describe("stepStates", () => {
  it("marks finished, current and next stages", () => {
    expect(stepStates(factory({ stage: "brief" })).slice(0, 2)).toEqual(["current", "later"]);
    expect(stepStates(factory({ stage: "architecture" })).slice(0, 3)).toEqual(["done", "current", "later"]);
    expect(stepStates(factory({ stage: "planned" })).slice(0, 3)).toEqual(["done", "done", "current"]);
    expect(stepStates(factory({ stage: "built" })).slice(0, 4)).toEqual(["done", "done", "done", "current"]);
    expect(stepStates(factory({ stage: "released" }))).toEqual(["done", "done", "done", "done", "current"]);
    expect(canBuild(factory({ stage: "architecture" }))).toBe(false);
    expect(canBuild(factory({ stage: "built" }))).toBe(true);
    expect(briefApproved(factory({ stage: "brief" }))).toBe(false);
    expect(briefApproved(factory({ stage: "planned" }))).toBe(true);
  });
});

describe("build log", () => {
  const ev = (seq: number): RunEvent => ({ seq, kind: "note", title: `line ${seq}`, detail: null, at: "" });

  it("appends only lines it has not shown", () => {
    const shown = [ev(1), ev(2)];
    expect(mergeEvents(shown, [ev(2), ev(3)]).map((e) => e.seq)).toEqual([1, 2, 3]);
    expect(mergeEvents(shown, [])).toBe(shown);
    expect(mergeEvents([], [ev(1)]).map((e) => e.seq)).toEqual([1]);
  });

  it("knows which builds are still going", () => {
    const run = (status: string) => ({ status }) as Parameters<typeof runActive>[0];
    expect(["queued", "retry_wait", "running", "stopping"].every((s) => runActive(run(s)))).toBe(true);
    expect(["passed", "failed", "stopped"].some((s) => runActive(run(s)))).toBe(false);
    expect(runActive(null)).toBe(false);
  });
});

describe("durable runs", () => {
  const run = (extra: Partial<FactoryRun>) => ({ status: "running", ...extra }) as FactoryRun;
  const now = new Date("2026-12-11T12:00:00Z");

  it("explains why a build ended", () => {
    expect(endReasonText(run({ status: "failed", end_reason: "out_of_time" }))).toBe("Ran out of time");
    expect(endReasonText(run({}))).toBeNull();
  });

  it("counts down to a retry", () => {
    const waiting = run({ status: "retry_wait", attempt: 2, retry_class: "provider", retry_at: "2026-12-11T12:00:30Z" });
    expect(retryText(waiting, now)).toMatch(/^Attempt 2 starts in 30 s: /);
    expect(retryText(run({}), now)).toBeNull();
  });

  it("shows how long ago the worker reported in, only while it runs", () => {
    expect(heartbeatAge(run({ heartbeat_at: "2026-12-11T11:59:50Z" }), now)).toBe(10);
    expect(heartbeatAge(run({ status: "passed", heartbeat_at: "2026-12-11T11:59:50Z" }), now)).toBeNull();
  });
});

describe("review", () => {
  const passed = { status: "passed" } as Factory["build"]["latest_run"];
  const delivery = (unreleased: Factory["delivery"]["unreleased"]) => ({
    ...factory().delivery,
    unreleased,
  });

  it("is ready when a passed build changed files since the last release", () => {
    const changed = { added: ["a.py"], changed: [], removed: [] };
    const none = { added: [], changed: [], removed: [] };
    const f = (run: Factory["build"]["latest_run"], unreleased: Factory["delivery"]["unreleased"]) =>
      factory({ stage: "built", build: { latest_run: run, unresolved_changes: [], file_count: 1, sandbox: "fake" }, delivery: delivery(unreleased) });
    expect(readyForReview(f(passed, changed))).toBe(true);
    expect(readyForReview(f(passed, none))).toBe(false);
    expect(readyForReview(f({ status: "failed" } as Factory["build"]["latest_run"], changed))).toBe(false);
    expect(readyForReview(f(null, changed))).toBe(false);
  });
});

describe("iterating", () => {
  it("separates open from planned change requests", () => {
    const f = factory({ stage: "released", changes: [change(1, "released"), change(2, "open"), change(3, "planned")] });
    expect(openChanges(f).map((c) => c.number)).toEqual([2]);
    expect(plannedChanges(f).map((c) => c.number)).toEqual([3]);
  });

  it("shows token counts short and the budget share capped", () => {
    expect(tokens(950)).toBe("950");
    expect(tokens(12_400)).toBe("12k");
    expect(tokens(1_500_000)).toBe("1.5M");
    expect(tokens(2_000_000)).toBe("2M");
    expect(tokens(20_000_000)).toBe("20M");
    const b = factory().budget;
    expect(budgetShare({ ...b, used: 5_000_000 })).toBe(0.25);
    expect(budgetShare({ ...b, used: 50_000_000 })).toBe(1);
    expect(budgetShare({ ...b, limit: 0, used: 5 })).toBe(0);
  });
});

const ciRun = (extra: Partial<CiRun> = {}): CiRun => ({
  id: "ci1",
  number: 1,
  status: "running",
  trigger: "build",
  run_id: "r1",
  stack: "python-cli",
  sandbox: "fake",
  simulated: true,
  summary: null,
  file_count: 4,
  steps: [],
  change: null,
  fix_run_id: null,
  started_by: null,
  created_at: "2026-11-27T10:00:00Z",
  started_at: "2026-11-27T10:00:01Z",
  finished_at: null,
  ...extra,
});

describe("checks", () => {
  it("shows the steps that ran and the ones still to come", () => {
    const lint = { key: "lint", name: "Lint", command: "sh .ymer-ci/lint.sh", status: "passed" as const };
    const step = { ...lint, exit_code: 0, timed_out: false, seconds: 1.2, output: "ok" };
    const rows = stepRows(ciRun({ steps: [step] }));
    expect(rows.map((r) => [r.key, r.state])).toEqual([
      ["lint", "passed"],
      ["build", "running"],
      ["test", "waiting"],
      ["smoke", "waiting"],
    ]);
    // A finished run shows only what ran.
    expect(stepRows(ciRun({ status: "error", steps: [step] })).map((r) => r.key)).toEqual(["lint"]);
  });

  it("shows the steps after the sandbox ones, and the review roles' verdicts", () => {
    const base = { exit_code: null, timed_out: false, seconds: 2, output: "" };
    const sandboxSteps = (["lint", "build", "test", "smoke"] as const).map((key) => ({
      ...base,
      key,
      name: key,
      command: `sh .ymer-ci/${key}.sh`,
      status: "passed" as const,
    }));
    const role = {
      role: "reviewer" as const,
      session: "s1",
      provider: "anthropic",
      model: "claude-opus-5-5",
      tools: ["list_files", "read_file", "submit_review"],
      builder_runs: ["r1"],
      builder_models: ["claude-opus-5-5"],
      previous_release: null,
    };
    const review = {
      ...base,
      key: "review",
      name: "Review",
      command: "reviewer · claude-opus-5-5",
      status: "failed" as const,
      role,
      verdict: "reject" as const,
      findings: [{ severity: "major" as const, path: "src/a.py", line: 3, message: "Bug" }],
    };
    const evaluation = { ...review, key: "evaluation", name: "Test evaluation", status: "skipped" as const };
    const rows = stepRows(ciRun({ status: "failed", steps: [...sandboxSteps, evaluation, review] }));
    expect(rows.map((r) => [r.key, r.state])).toEqual([
      ["lint", "passed"],
      ["build", "passed"],
      ["test", "passed"],
      ["smoke", "passed"],
      ["evaluation", "skipped"],
      ["review", "failed"],
    ]);
    expect(verdictText(review)).toBe("Rejected by the reviewer (claude-opus-5-5)");
    expect(verdictText({ ...review, verdict: "approve", role: { ...role, role: "evaluator" } })).toBe(
      "Approved by the test evaluator (claude-opus-5-5)",
    );
    expect(verdictText({ ...review, verdict: null })).toBe("No verdict from the reviewer (claude-opus-5-5)");
    expect(verdictText(sandboxSteps[0]!)).toBeNull();
  });

  it("summarises the pass rate over finished runs", () => {
    const recent = [
      { number: 3, status: "passed" as const, created_at: "" },
      { number: 2, status: "failed" as const, created_at: "" },
      { number: 1, status: "error" as const, created_at: "" },
    ];
    const f = factory();
    expect(passRateText(f)).toBeNull();
    expect(passRateText(factory({ checks: { ...f.checks, recent, pass_rate: 0.5 } }))).toBe(
      "50% pass rate (1 of 2 recent runs)",
    );
  });

  it("blocks the release only while the gate is on", () => {
    const f = factory();
    const blocked = { ...f.checks, release_blocker: "Run the checks on this build before releasing it." };
    expect(releaseBlocked(factory({ checks: blocked }))).toBe(true);
    expect(releaseBlocked(factory({ checks: { ...blocked, gate: false } }))).toBe(false);
    expect(releaseBlocked(f)).toBe(false);
  });
});


describe("runProgress", () => {
  it("bounds progress and handles empty plans", () => {
    const run = (tasks_done: number, tasks_total: number) => ({ tasks_done, tasks_total }) as import("./api").FactoryRun;
    expect(runProgress(run(1, 4))).toBe(25);
    expect(runProgress(run(5, 4))).toBe(100);
    expect(runProgress(run(0, 0))).toBe(0);
    expect(runProgress(run(-1, 4))).toBe(0);
  });
});

describe("platformLabel", () => {
  it("names known platforms and keeps the rest", () => {
    expect(["android", "ios", "macos", "web"].map(platformLabel)).toEqual(["Android", "iOS", "macOS", "Web"]);
    expect(platformLabel("haiku-os")).toBe("haiku-os");
  });
});

describe("model choice", () => {
  it("names a model with its provider once", () => {
    expect(modelText({ id: "gpt", label: "gpt-5.5 (OpenAI)", provider: "openai", provider_label: "OpenAI" })).toBe(
      "gpt-5.5 (OpenAI)",
    );
    expect(modelText({ id: "local", label: "Our GPU box", provider: "openai-compatible", provider_label: "OpenAI-compatible" })).toBe(
      "Our GPU box · OpenAI-compatible",
    );
    expect(modelText(null)).toBe("no model");
  });
});

describe("agent tools", () => {
  const skill = (name: string, isDefault = true) => ({ name, version: 1, description: "d", when: "w", default: isDefault, builtin: true });
  const tools = (effective: string[], chosen: string[] = []) => ({
    skills_enabled: true,
    skills: { chosen: null, effective, options: [skill("planning"), skill("handoff")] },
    connectors: { chosen, options: [{ id: "docs", label: "Library docs", host: "mcp.example.com", tools: "read_only" as const }] },
  });
  it("names the skills a build gets", () => {
    expect(skillsText(tools(["planning", "handoff"]))).toBe("all 2");
    expect(skillsText(tools(["planning"]))).toBe("planning");
    expect(skillsText(tools([]))).toBe("none");
    expect(skillsText({ ...tools([]), skills_enabled: false })).toBe("off on this server");
  });
  it("names the connectors by label", () => {
    expect(connectorsText(tools([], ["docs"]))).toBe("Library docs");
    expect(connectorsText(tools([], ["gone"]))).toBe("gone");
    expect(connectorsText(tools([]))).toBe("none");
  });
});
