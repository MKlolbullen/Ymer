import { afterEach, expect, test, vi } from "vitest";
import { printDocument } from "./files";

afterEach(() => {
  window.dispatchEvent(new Event("afterprint"));
  document.documentElement.removeAttribute("data-palette");
  vi.restoreAllMocks();
});

test.each([["light", "#ffffff"], ["dark", "#18181b"]])("prints %s charts on an opaque background", (palette, background) => {
  document.documentElement.dataset.palette = palette;
  const source = document.createElement("canvas");
  source.width = 100;
  source.height = 50;
  const content = document.createElement("div");
  content.append(source);
  const ctx = { fillStyle: "", fillRect: vi.fn(), drawImage: vi.fn() };
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(ctx as unknown as CanvasRenderingContext2D);
  vi.spyOn(HTMLCanvasElement.prototype, "toDataURL").mockReturnValue("data:image/png;base64,test");
  vi.spyOn(window, "print").mockImplementation(() => {});
  printDocument("Title", content);
  expect(ctx.fillStyle).toBe(background);
  expect(ctx.fillRect).toHaveBeenCalledWith(0, 0, 100, 50);
  expect(ctx.drawImage).toHaveBeenCalledWith(source, 0, 0);
  expect(document.querySelector("#ymer-print-document img")?.getAttribute("src")).toBe("data:image/png;base64,test");
  expect(document.head.textContent).toContain("#ymer-print-document pre,#ymer-print-document code { background:transparent !important; }");
});
