import type { Editor } from "@tiptap/core";
import { NodeSelection } from "@tiptap/pm/state";

import type { StoredFile } from "@/lib/types";

/** The document node for an uploaded file: an image, or a download card for anything else. */
function fileNode(stored: StoredFile) {
  return stored.content_type.startsWith("image/") && stored.content_type !== "image/svg+xml"
    ? { type: "image", attrs: { fileId: stored.id, alt: stored.filename } }
    : { type: "fileAttachment", attrs: { fileId: stored.id, filename: stored.filename, size: stored.size_bytes } };
}

/**
 * Upload files one by one and put each into the document as soon as it is stored.
 *
 * The first goes to `at` (where files were dropped) or to the selection. An inserted
 * file stays selected, and inserting at the selection replaces what is selected, so each
 * further file is placed after the one before it. If the selection has moved on in the
 * meantime (the user clicked elsewhere), the file goes to the new selection.
 */
export async function insertUploads(
  editor: Editor,
  files: File[],
  upload: (file: File) => Promise<StoredFile>,
  at?: number,
  onError: (file: File, error: unknown) => void = () => {},
): Promise<void> {
  let previous: string | null = null;
  let position = at;
  for (const file of files) {
    try {
      const stored = await upload(file);
      const { selection } = editor.state;
      if (previous !== null && selection instanceof NodeSelection && selection.node.attrs.fileId === previous) {
        position = selection.to;
      }
      const chain = editor.chain().focus();
      (position != null ? chain.insertContentAt(position, fileNode(stored)) : chain.insertContent(fileNode(stored))).run();
      previous = stored.id;
      // A drop position is only good for the first file.
      position = undefined;
    } catch (e) {
      onError(file, e);
    }
  }
}
