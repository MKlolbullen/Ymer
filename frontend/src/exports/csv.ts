import type { Property, Row } from "@/lib/types";
import { downloadBlob } from "./files";

function display(value: unknown, property: Property): string {
  if (value == null) return "";
  if (Array.isArray(value)) return value.map((v) => display(v, property)).join("; ");
  if (typeof value === "object") {
    const v = value as Record<string, unknown>;
    if ("title" in v) return v.title == null ? "Restricted" : String(v.title);
    if ("display_name" in v) return String(v.display_name ?? "");
    if ("name" in v) return String(v.name ?? "");
    if ("start" in v) return [v.start, v.end].filter(Boolean).join(" – ");
    return JSON.stringify(value);
  }
  if (property.type === "select" || property.type === "multi_select") {
    return property.config.options?.find((o) => o.id === value)?.name ?? String(value);
  }
  return String(value);
}

export function csvCell(value: string, numeric = false): string {
  // Neutralize spreadsheet formula interpretation, including leading whitespace.
  const safe = !numeric && (/^[\s\uFEFF]*[=+\-@]/.test(value) || /^[\t\r\n]/.test(value)) ? "'" + value : value;
  return '"' + safe.replace(/"/g, '""') + '"';
}

export function rowsCsv(properties: Property[], rows: Row[]): string {
  const header = properties.map((p) => csvCell(p.name)).join(",");
  return [header, ...rows.map((r) => properties.map((p) => csvCell(display(r.values[p.id], p), typeof r.values[p.id] === "number")).join(","))].join("\r\n") + "\r\n";
}

export function exportRows(title: string, properties: Property[], rows: Row[]): void {
  downloadBlob(title, "csv", new Blob(["\uFEFF", rowsCsv(properties, rows)], { type: "text/csv;charset=utf-8" }));
}
