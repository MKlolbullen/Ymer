import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import type { SideEffect } from "./api";
import { UnresolvedChanges } from "./Build";

afterEach(cleanup);

describe("unresolved outside changes", () => {
  it("shows build, task, and time without exposing payloads", () => {
    const change: SideEffect = {
      id: "effect",
      run_id: "12345678-1234-1234-1234-123456789abc",
      task_key: 4,
      connector: "github",
      tool: "create_issue",
      status: "pending",
      created_at: "2026-12-11T12:00:00Z",
      finished_at: null,
    };
    render(<UnresolvedChanges changes={[change]} canEdit={false} onResolve={() => undefined} busy={false} />);

    expect(screen.getByText("Build 12345678 · Task #4", { exact: false })).toBeTruthy();
    expect(screen.getByRole("time").getAttribute("dateTime")).toBe(change.created_at);
    expect(screen.getByText(/github: create_issue/)).toBeTruthy();
    expect(screen.queryByText(/result|payload|arguments/i)).toBeNull();
  });
});
