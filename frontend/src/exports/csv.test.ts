import { expect, test } from "vitest";
import { csvCell, rowsCsv } from "./csv";

test("CSV escapes commas, newlines, quotes and spreadsheet formulas", () => {
  expect(csvCell('a,"b"\nc')).toBe('"a,""b""\nc"');
  expect(csvCell("  =1+1")).toBe('"\'  =1+1"');
  expect(csvCell("normal")).toBe('"normal"');
  expect(csvCell("-12", true)).toBe('"-12"');
});
test("CSV uses readable select labels and preserves visible column order", () => {
  const properties = [
    { id: "s", name: "Status", type: "select" as const, config: { options: [{ id: "a", name: "Done", color: "green" }] }, position: 0 },
    { id: "t", name: "Title", type: "title" as const, config: {}, position: 1 },
  ];
  expect(rowsCsv(properties, [{ id: "r", position: 0, values: { s: "a", t: "Task" }, created_at: "", updated_at: "" }])).toBe('"Status","Title"\r\n"Done","Task"\r\n');
});
