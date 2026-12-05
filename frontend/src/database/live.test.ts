import { QueryClient } from "@tanstack/react-query";
import { expect, test, vi } from "vitest";
import { invalidateWorkspaceDatabases, isDatabaseNotice } from "./live";

test("database event accepts only the fixed server notification", () => {
  expect(isDatabaseNotice('{"type":"database-changed"}')).toBe(true);
  expect(isDatabaseNotice('{"type":"database-changed","data":1}')).toBe(false);
  expect(isDatabaseNotice("comments-changed")).toBe(false);
});

test("invalidation covers derived data and never crosses workspace scope", () => {
  const qc = new QueryClient();
  const invalidate = vi.spyOn(qc, "invalidateQueries");
  invalidateWorkspaceDatabases(qc, "workspace-a");
  expect(invalidate.mock.calls.map(([filter]) => filter?.queryKey)).toEqual([
    ["rows", "workspace-a"],
    ["row", "workspace-a"],
    ["database", "workspace-a"],
    ["row-body", "workspace-a"],
    ["pages", "workspace-a"],
    ["dashboard", "workspace-a"],
  ]);
});
