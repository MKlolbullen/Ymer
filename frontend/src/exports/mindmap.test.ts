import { expect, test, vi } from "vitest";
import type { MindNode } from "@/mindmap/model";
import { exportMindMap } from "./mindmap";

test("exports branch colors for descendants and all stored palette keys", () => {
  const fills: string[] = [];
  const ctx = {
    fillStyle: "", strokeStyle: "", lineWidth: 0, font: "", textBaseline: "",
    scale: vi.fn(), translate: vi.fn(), beginPath: vi.fn(), moveTo: vi.fn(), lineTo: vi.fn(), stroke: vi.fn(),
    fillRect: vi.fn(function (this: { fillStyle: string }) { fills.push(this.fillStyle); }),
    strokeRect: vi.fn(), measureText: vi.fn(() => ({ width: 10 })), fillText: vi.fn(),
  };
  const getContext = vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(ctx as unknown as CanvasRenderingContext2D);
  const toBlob = vi.spyOn(HTMLCanvasElement.prototype, "toBlob").mockImplementation(() => {});
  const node = (id: string, parent: string | null, color: string | null): MindNode =>
    ({ id, parent, color, label: id, x: 0, y: 0, pageId: null });
  try {
    exportMindMap("Map", [
      node("root", null, null), node("a", "root", "aqua"), node("a-child", "a", null),
      node("y", "root", "yellow"), node("y-child", "y", null),
      node("m", "root", "magenta"), node("m-child", "m", null),
    ]);
    expect(fills).toEqual(["#ffffff", "#ede9fe", "#ccfbf1", "#ccfbf1", "#fef3c7", "#fef3c7", "#fce7f3", "#fce7f3"]);
  } finally { getContext.mockRestore(); toBlob.mockRestore(); }
});
