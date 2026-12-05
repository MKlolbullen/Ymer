import { markdownFilename } from "@/editor/markdownExport";

export function downloadBlob(title: string, extension: string, blob: Blob): void {
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = markdownFilename(title).slice(0, -3) + "." + extension;
  document.body.appendChild(a);
  try { a.click(); } finally {
    a.remove();
    window.setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
}

export function saveCanvas(title: string, canvas: HTMLCanvasElement): void {
  canvas.toBlob((blob) => {
    if (blob) downloadBlob(title, "png", blob);
    else window.alert("Could not export this image.");
  }, "image/png");
}

/** Print the live rendered document, not the application shell. Browser print offers PDF. */
export function printDocument(title: string, content: HTMLElement): void {
  const existing = document.getElementById("ymer-print-document");
  if (existing) return;
  const root = document.createElement("article");
  root.id = "ymer-print-document";
  root.hidden = true;
  const heading = document.createElement("h1");
  heading.textContent = title || "Untitled";
  const clone = content.cloneNode(true) as HTMLElement;
  clone.removeAttribute("contenteditable");
  clone.querySelectorAll("button, [role=button], .collaboration-carets__caret, .collaboration-cursor__caret").forEach((el) => el.remove());
  clone.querySelectorAll("[contenteditable]").forEach((el) => el.removeAttribute("contenteditable"));
  // Canvas pixels are not preserved by cloneNode. Replace each with a static image.
  const originalCanvases = Array.from(content.querySelectorAll("canvas"));
  clone.querySelectorAll("canvas").forEach((canvas, i) => {
    try {
      const img = document.createElement("img");
      img.alt = "Chart";
      const source = originalCanvases[i]!;
      const output = document.createElement("canvas");
      output.width = source.width;
      output.height = source.height;
      const ctx = output.getContext("2d");
      if (!ctx) throw new Error("Canvas unavailable");
      ctx.fillStyle = document.documentElement.dataset.palette === "light" ? "#ffffff" : "#18181b";
      ctx.fillRect(0, 0, output.width, output.height);
      ctx.drawImage(source, 0, 0);
      img.src = output.toDataURL("image/png");
      canvas.replaceWith(img);
    } catch { canvas.replaceWith(document.createTextNode("[Chart not available]")); }
  });
  const css = document.createElement("style");
  css.textContent = "@media print { @page { margin: 18mm; } body > :not(#ymer-print-document) { display:none !important; } html,body { height:auto !important; overflow:visible !important; background:white !important; color:black !important; } #ymer-print-document { display:block !important; font:11pt/1.5 system-ui,sans-serif; color:#111; background:white; } #ymer-print-document * { color:inherit !important; box-shadow:none !important; } #ymer-print-document pre,#ymer-print-document code { background:transparent !important; } #ymer-print-document h1,#ymer-print-document h2,#ymer-print-document h3 { break-after:avoid; } #ymer-print-document img { max-width:100%; max-height:220mm; object-fit:contain; } #ymer-print-document pre { white-space:pre-wrap; overflow-wrap:anywhere; } #ymer-print-document li { break-inside:avoid; } }";
  // Keep the style in head: the print rule hides other body children.
  document.head.append(css);
  root.append(heading, clone);
  document.body.append(root);
  const cleanup = () => { root.remove(); css.remove(); window.removeEventListener("afterprint", cleanup); };
  window.addEventListener("afterprint", cleanup, { once: true });
  try { window.print(); } catch { cleanup(); window.alert("Printing is not available on this device."); }
}
