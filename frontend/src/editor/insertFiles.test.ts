import { Editor } from "@tiptap/core";
import { afterEach, expect, test } from "vitest";

import type { StoredFile } from "@/lib/types";

import { baseExtensions } from "./extensions";
import { insertUploads } from "./insertFiles";

let editor: Editor;
afterEach(() => editor?.destroy());

function open(content: string): Editor {
  editor = new Editor({
    extensions: baseExtensions({ workspaceId: "w", pageId: "p" }, { collaborative: false }),
    content,
  });
  return editor;
}

const file = (name: string) => new File(["x"], name, { type: name.endsWith(".png") ? "image/png" : "text/plain" });

/** An upload that always works: the stored file is named after the picked one. */
async function upload(picked: File): Promise<StoredFile> {
  return { id: "id-" + picked.name, page_id: "p", filename: picked.name, content_type: picked.type, size_bytes: picked.size, created_at: "" };
}

/** The document as a flat list: paragraphs by their text, files by their name. */
function outline(doc: Editor): string[] {
  const out: string[] = [];
  doc.state.doc.forEach((node) => {
    if (node.type.name === "image") out.push("image:" + node.attrs.alt);
    else if (node.type.name === "fileAttachment") out.push("file:" + node.attrs.filename);
    else if (node.textContent) out.push(node.textContent);
  });
  return out;
}

test.each([
  ["an empty document", "", []],
  ["a document with text", "<p>hello</p>", ["hello"]],
])("several files picked at once all land in %s, in order", async (_name, content, before) => {
  open(content).commands.focus("end");
  await insertUploads(editor, [file("a.txt"), file("b.png"), file("c.txt")], upload);
  expect(outline(editor)).toEqual([...before, "file:a.txt", "image:b.png", "file:c.txt"]);
});

test("several files inserted in the middle of a document keep their order", async () => {
  open("<p>hello</p><p>world</p>").commands.setTextSelection(6); // end of "hello"
  await insertUploads(editor, [file("a.txt"), file("b.txt"), file("c.txt")], upload);
  expect(outline(editor)).toEqual(["hello", "file:a.txt", "file:b.txt", "file:c.txt", "world"]);
});

test("several dropped files go to the drop position, in order", async () => {
  open("<p>hello</p><p>world</p>");
  const afterHello = editor.state.doc.firstChild!.nodeSize;
  await insertUploads(editor, [file("a.txt"), file("b.png"), file("c.txt")], upload, afterHello);
  expect(outline(editor)).toEqual(["hello", "file:a.txt", "image:b.png", "file:c.txt", "world"]);
});

test("a failed upload is reported and the other files are still inserted", async () => {
  open("").commands.focus("end");
  const failed: string[] = [];
  await insertUploads(
    editor,
    [file("a.txt"), file("broken.txt"), file("c.txt")],
    (picked) => (picked.name === "broken.txt" ? Promise.reject(new Error("too large")) : upload(picked)),
    undefined,
    (picked, error) => failed.push(`${picked.name}: ${(error as Error).message}`),
  );
  expect(outline(editor)).toEqual(["file:a.txt", "file:c.txt"]);
  expect(failed).toEqual(["broken.txt: too large"]);
});

test("a file that finishes after the cursor moved goes to the cursor", async () => {
  open("<p>hello</p><p>world</p>").commands.setTextSelection(6);
  await insertUploads(editor, [file("a.txt"), file("b.txt")], async (picked) => {
    // While b uploads, the user clicks at the end of the document.
    if (picked.name === "b.txt") editor.commands.focus("end");
    return upload(picked);
  });
  expect(outline(editor)).toEqual(["hello", "file:a.txt", "world", "file:b.txt"]);
});
