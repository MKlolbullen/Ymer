import { branchColor, type MindNode } from "@/mindmap/model";
import { saveCanvas } from "./files";

/** Render the entire map independently of zoom, selection and viewport. */
export function exportMindMap(title: string, nodes: MindNode[]): void {
  if (!nodes.length) return;
  const valid = nodes.filter((n) => Number.isFinite(n.x) && Number.isFinite(n.y));
  if (!valid.length) return;
  let left = Infinity, top = Infinity, right = -Infinity, bottom = -Infinity;
  for (const n of valid) {
    left = Math.min(left, n.x); top = Math.min(top, n.y);
    right = Math.max(right, n.x); bottom = Math.max(bottom, n.y);
  }
  const minX = left - 40, minY = top - 40;
  const width = right - minX + 260, height = bottom - minY + 110;
  if (!Number.isFinite(width) || !Number.isFinite(height)) return;
  const scale = Math.min(2, 4096 / width, 4096 / height);
  const canvas = document.createElement("canvas");
  canvas.width = Math.ceil(width * scale);
  canvas.height = Math.ceil(height * scale);
  const ctx = canvas.getContext("2d");
  if (!ctx) return;
  ctx.scale(scale, scale);
  ctx.fillStyle = "#ffffff";
  ctx.fillRect(0, 0, width, height);
  ctx.translate(-minX, -minY);
  const byId = new Map(valid.map((n) => [n.id, n]));
  ctx.strokeStyle = "#94a3b8";
  ctx.lineWidth = 2;
  for (const n of valid) {
    const parent = n.parent ? byId.get(n.parent) : undefined;
    if (!parent) continue;
    ctx.beginPath();
    ctx.moveTo(parent.x + 100, parent.y + 30);
    ctx.lineTo(n.x + 100, n.y + 30);
    ctx.stroke();
  }
  ctx.font = "14px system-ui, sans-serif";
  ctx.textBaseline = "middle";
  const colors: Record<string, string> = { red:"#fee2e2", orange:"#ffedd5", yellow:"#fef3c7", green:"#dcfce7", aqua:"#ccfbf1", blue:"#dbeafe", violet:"#ede9fe", magenta:"#fce7f3" };
  for (const n of valid) {
    ctx.fillStyle = colors[n.parent ? branchColor(byId, n.id) ?? "" : "violet"] ?? "#e2e8f0";
    ctx.fillRect(n.x, n.y, 200, 60);
    ctx.strokeStyle = "#64748b";
    ctx.strokeRect(n.x, n.y, 200, 60);
    ctx.fillStyle = "#0f172a";
    // Fit up to two lines. Long labels get an explicit ellipsis.
    const words = (n.label || "Untitled").split(/\s+/);
    const lines: string[] = [];
    let line = "";
    for (const word of words) {
      const next = line ? line + " " + word : word;
      if (line && ctx.measureText(next).width > 178) { lines.push(line); line = word; }
      else line = next;
    }
    if (line) lines.push(line);
    if (lines.length > 2) lines[1] = lines[1]! + "…";
    lines.slice(0, 2).forEach((value, i) => ctx.fillText(value, n.x + 10, n.y + (lines.length === 1 ? 30 : 20 + i * 20), 180));
  }
  saveCanvas(title, canvas);
}
