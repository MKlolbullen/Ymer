import { expect, test } from "vitest";

import { dashboardKey, moveFavourite } from "./api";

test("dashboard keys are account and workspace scoped", () => {
  expect(dashboardKey("w", "a")).not.toEqual(dashboardKey("w", "b"));
  expect(dashboardKey("w", "a")).not.toEqual(dashboardKey("x", "a"));
});

test("favourite ordering is stable and bounded", () => {
  const ids = ["a", "b", "c"];
  expect(moveFavourite(ids, "b", -1)).toEqual(["b", "a", "c"]);
  expect(moveFavourite(ids, "b", 1)).toEqual(["a", "c", "b"]);
  expect(moveFavourite(ids, "a", -1)).toEqual(ids);
  expect(moveFavourite(ids, "c", 1)).toEqual(ids);
  expect(moveFavourite(ids, "missing", 1)).toEqual(ids);
  expect(ids).toEqual(["a", "b", "c"]);
});
