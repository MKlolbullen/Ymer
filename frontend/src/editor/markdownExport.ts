/** Export the loaded TipTap document without a server round trip or new dependency. */
type Mark = { type: string; attrs?: Record<string, unknown> };
type Node = {
  type?: string;
  text?: string;
  attrs?: Record<string, unknown>;
  marks?: Mark[];
  content?: Node[];
};

const tick = String.fromCharCode(96);
const attr = (node: Node | Mark, key: string) => String(node.attrs?.[key] ?? "");
const children = (node: Node) => node.content ?? [];

function escapeText(text: string): string {
  return text.replace(/[\\*_~<>&[\]#!\-=]/g, "\\$&")
    .replace(new RegExp(tick, "g"), "\\" + tick)
    .replace(/(^|\n)([ \t]*)([-+!>]|[0-9]+[.)])(?=\s|$)/g, (_, start: string, indent: string, marker: string) =>
      start + indent + marker.replace(/[.!+>)\-]/g, "\\$&"));
}

function destination(value: string, image = false): string | null {
  if (!(image ? /^https?:\/\//i : /^(https?:\/\/|mailto:|\/(?!\/)|#)/i).test(value)) return null;
  if (/[\u0000-\u001f\u007f]/.test(value)) return null;
  return "<" + value.replace(/[ <>\\]/g, (c) => encodeURIComponent(c)) + ">";
}

function fenceFor(text: string, minimum: number): string {
  const runs = text.match(new RegExp(tick + "+", "g")) ?? [];
  return tick.repeat(Math.max(minimum, ...runs.map((run) => run.length + 1)));
}

function codeSpan(text: string): string {
  const fence = fenceFor(text, 1);
  const pad = text.startsWith(tick) || text.endsWith(tick) || (text.startsWith(" ") && text.endsWith(" ") && text.trim() !== "") ? " " : "";
  return fence + pad + text + pad + fence;
}

function wrap(text: string, delimiter: string): string {
  if (!text.trim()) return text;
  const leading = text.match(/^\s*/)?.[0] ?? "";
  const trailing = text.match(/\s*$/)?.[0] ?? "";
  return leading + delimiter + text.slice(leading.length, text.length - trailing.length) + delimiter + trailing;
}

// Group adjacent text with the same mark, including text split by another mark.
const markOrder = ["link", "bold", "italic", "strike", "code"];
function inline(nodes: Node[], level = 0): string {
  if (level >= markOrder.length) return nodes.map((node) => {
    switch (node.type) {
      case "text": return escapeText(node.text ?? "");
      case "hardBreak": return "\\\n";
      case "pageMention": return "@" + escapeText(attr(node, "label") || "Page");
      default: return inline(children(node));
    }
  }).join("");
  const type = markOrder[level]!;
  let result = "";
  for (let i = 0; i < nodes.length;) {
    const node = nodes[i]!;
    const mark = node.type === "text" ? node.marks?.find((m) => m.type === type) : undefined;
    if (!mark) {
      let end = i + 1;
      while (end < nodes.length && !(nodes[end]?.type === "text" && nodes[end]?.marks?.some((m) => m.type === type))) end++;
      result += inline(nodes.slice(i, end), level + 1);
      i = end;
      continue;
    }
    let end = i + 1;
    while (end < nodes.length && nodes[end]?.type === "text" && nodes[end]?.marks?.some((m) =>
      m.type === type && (type !== "link" || attr(m, "href") === attr(mark, "href")))) end++;
    const group = nodes.slice(i, end);
    const value = inline(group, level + 1);
    if (type === "code") result += codeSpan(group.map((n) => n.text ?? "").join(""));
    else if (type === "link") {
      const url = destination(attr(mark, "href"));
      result += url && value ? "[" + value + "](" + url + ")" : value;
    } else if (type === "italic") {
      const plain = group.map((n) => n.text ?? "").join("").trim();
      const before = nodes[i - 1]?.text?.slice(-1) ?? "";
      const after = nodes[end]?.text?.slice(0, 1) ?? "";
      const punctuation = /[\p{P}\p{S}]/u;
      const word = /[^\s\p{P}\p{S}]/u;
      if ((punctuation.test(plain[0] ?? "") && word.test(before)) ||
          (punctuation.test(plain.slice(-1)) && word.test(after))) {
        const leading = value.match(/^\s*/)?.[0] ?? "";
        const trailing = value.match(/\s*$/)?.[0] ?? "";
        result += leading + "<em>" + value.slice(leading.length, value.length - trailing.length) + "</em>" + trailing;
      } else result += wrap(value, "*");
    } else result += wrap(value, type === "bold" ? "**" : "~~");
    i = end;
  }
  return result;
}

function list(node: Node): string {
  const start = Number(node.attrs?.start ?? 1);
  return children(node).map((item, index) => {
    const marker = node.type === "orderedList" ? (Number.isSafeInteger(start) && start >= 0 ? start + index : index + 1) + ". "
      : node.type === "taskList" ? (item.attrs?.checked === true ? "- [x] " : "- [ ] ") : "- ";
    const blocks = children(item).map(block);
    // Continuation blocks and nested lists remain children of this list item.
    const [first = "", ...rest] = blocks.join("\n\n").split("\n");
    // Task checkbox syntax is item content, not part of the list marker indentation.
    const indent = " ".repeat(node.type === "taskList" ? 2 : marker.length);
    return marker + first + rest.map((line) => "\n" + (line ? indent + line : "")).join("");
  }).join("\n");
}

function block(node: Node): string {
  switch (node.type) {
    case "doc": return children(node).map(block).join("\n\n");
    case "paragraph": return inline(children(node));
    case "heading": {
      const level = Math.min(6, Math.max(1, Number(node.attrs?.level) || 1));
      return "#".repeat(level) + " " + inline(children(node));
    }
    case "bulletList":
    case "orderedList":
    case "taskList": return list(node);
    case "blockquote": return children(node).map(block).join("\n\n").split("\n").map((line) => line ? "> " + line : ">").join("\n");
    case "codeBlock": {
      const code = children(node).map((n) => n.text ?? "").join("");
      const fence = fenceFor(code, 3);
      const language = attr(node, "language");
      return fence + (/^[\w+.-]+$/.test(language) ? language : "") + "\n" + code + "\n" + fence;
    }
    case "horizontalRule": return "---";
    case "image": {
      const label = escapeText(attr(node, "alt") || "Image");
      const url = !attr(node, "fileId") && destination(attr(node, "src"), true);
      return url ? "![" + label + "](" + url + ")" : "_[Image: " + label + " — file not included]_";
    }
    case "fileAttachment": return "_[Attachment: " + escapeText(attr(node, "filename") || "File") + " — file not included]_";
    case "databaseChart": return "_[Live database chart — data not included]_";
    default: return node.text ? escapeText(node.text) : children(node).map(block).join("\n\n");
  }
}

export function documentMarkdown(title: string, doc: Node): string {
  const heading = "# " + escapeText(title.trim().replace(/\s+/g, " ") || "Untitled");
  const body = block(doc).replace(/^\n+|\n+$/g, "");
  return heading + (body ? "\n\n" + body : "") + "\n";
}

export function markdownFilename(title: string): string {
  const name = title.trim().replace(/[<>:"/\\|?*\u0000-\u001f\u007f]/g, "-")
    .replace(/^[. ]+|[. ]+$/g, "").slice(0, 100).replace(/[. ]+$/g, "");
  const safe = /^(con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\.|$)/i.test(name) ? "_" + name : name;
  return (safe || "Untitled") + ".md";
}

export function downloadMarkdown(title: string, doc: Node): void {
  const blob = new Blob([documentMarkdown(title, doc)], { type: "text/markdown;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = markdownFilename(title);
  document.body.appendChild(link);
  try {
    link.click();
  } finally {
    link.remove();
    // Give the browser time to consume the URL before releasing it.
    window.setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
}
