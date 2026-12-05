import { expect, test } from "vitest";
import { documentMarkdown, markdownFilename } from "./markdownExport";

const text = (value: string, marks: { type: string; attrs?: Record<string, unknown> }[] = []) => ({ type: "text", text: value, marks });
const paragraph = (...content: ReturnType<typeof text>[]) => ({ type: "paragraph", content });
const tick = String.fromCharCode(96);

test("exports title, headings, and adjacent rich-text marks from the live document", () => {
  expect(documentMarkdown("Project", { type: "doc", content: [
    { type: "heading", attrs: { level: 2 }, content: [text("Plan")] },
    paragraph(text("Strong", [{ type: "bold" }]), text(" and italic", [{ type: "bold" }, { type: "italic" }]), text(" end.")),
    paragraph(text("docs", [{ type: "link", attrs: { href: "https://example.com/a(b)" } }])),
  ] })).toBe("# Project\n\n## Plan\n\n**Strong *and italic*** end.\n\n[docs](<https://example.com/a(b)>)\n");
});

test("groups overlapping marks without crossing link or inline-node boundaries", () => {
  const bold = { type: "bold" };
  const italic = { type: "italic" };
  const link = (href: string) => ({ type: "link", attrs: { href } });
  expect(documentMarkdown("Marks", { type: "doc", content: [
    paragraph(
      text("one", [bold, italic]), text(" two", [bold]), text(" three ", [bold, italic]),
      text("linked", [bold, link("https://example.com")]), text(" text", [bold, italic, link("https://example.com")]),
      text(" "), text("other", [bold, link("https://other.example")]), text(" end", [bold]),
    ),
    { type: "paragraph", content: [text("before", [bold]), { type: "hardBreak" }, text("after", [bold])] },
  ] })).toBe("# Marks\n\n***one* two *three*** [**linked *text***](<https://example.com>) [**other**](<https://other.example>) **end**\n\n**before**\\\n**after**\n");
});

test("preserves numbered and nested task lists, blockquotes, hard breaks and code fences", () => {
  expect(documentMarkdown("Notes", { type: "doc", content: [
    { type: "orderedList", attrs: { start: 3 }, content: [
      { type: "listItem", content: [paragraph(text("First")), { type: "taskList", content: [
        { type: "taskItem", attrs: { checked: true }, content: [paragraph(text("Done"))] },
      ] }] },
      { type: "listItem", content: [paragraph(text("Second"))] },
    ] },
    { type: "blockquote", content: [{ type: "paragraph", content: [text("one"), { type: "hardBreak" }, text("two")] }] },
    { type: "codeBlock", attrs: { language: "js" }, content: [text(tick.repeat(3) + "\ncode")] },
    paragraph(text("a" + tick + "b", [{ type: "code" }])),
  ] })).toBe("# Notes\n\n3. First\n\n   - [x] Done\n4. Second\n\n> one\\\n> two\n\n" + tick.repeat(4) + "js\n" + tick.repeat(3) + "\ncode\n" + tick.repeat(4) + "\n\n" + tick.repeat(2) + "a" + tick + "b" + tick.repeat(2) + "\n");
});

test("escapes literal syntax and preserves consecutive breaks and partial-word emphasis", () => {
  const italic = [{ type: "italic" }];
  const link = [{ type: "link", attrs: { href: "https://example.com" } }];
  expect(documentMarkdown("Literal", { type: "doc", content: [
    paragraph(text("---")),
    { type: "paragraph", content: [text("line"), { type: "hardBreak" }, { type: "hardBreak" }, text("===")] },
    paragraph(text("See!"), text("docs", link)),
    paragraph(text("foo"), text("bar", italic), text("baz")),
    paragraph(text("foo"), text("!bar!", italic), text("baz")),
  ] })).toBe("# Literal\n\n\\-\\-\\-\n\nline\\\n\\\n\\=\\=\\=\n\nSee\\![docs](<https://example.com>)\n\nfoo*bar*baz\n\nfoo<em>\\!bar\\!</em>baz\n");
});

test("custom blocks are explicit and no private attachment URLs are fabricated", () => {
  expect(documentMarkdown("", { type: "doc", content: [
    { type: "paragraph", content: [{ type: "pageMention", attrs: { label: "Other", id: "private-id" } }] },
    { type: "image", attrs: { fileId: "private-file", alt: "Screenshot" } },
    { type: "image", attrs: { src: "https://example.com/image.png", alt: "Public" } },
    { type: "fileAttachment", attrs: { fileId: "private-file", filename: "spec.pdf" } },
    { type: "databaseChart", attrs: { databaseId: "private-db" } },
    paragraph(text("literal *text*"), text(" bad", [{ type: "link", attrs: { href: "javascript:alert(1)" } }])),
  ] })).toBe("# Untitled\n\n@Other\n\n_[Image: Screenshot — file not included]_\n\n![Public](<https://example.com/image.png>)\n\n_[Attachment: spec.pdf — file not included]_\n\n_[Live database chart — data not included]_\n\nliteral \\*text\\* bad\n");
});

test("empty documents and portable filenames", () => {
  expect(documentMarkdown(" ", { type: "doc", content: [paragraph()] })).toBe("# Untitled\n");
  expect(markdownFilename("  ../a:b?  ")).toBe("-a-b-.md");
  expect(markdownFilename("CON")).toBe("_CON.md");
  expect(markdownFilename("...")).toBe("Untitled.md");
});
