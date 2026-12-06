# Using Ymer

## First session

1. Open the URL for your Ymer server and create an account if registration is enabled. On a private installation, the server owner may have to create your account.
2. Create a workspace or accept an invitation. A workspace contains its members, page tree and shared content.
3. Use the **+** beside Pages to create a document, database, mind map, drawing, folder or Factory page. New workspaces can also start from a starter set.
4. Add teammates from **Members**. Give each person the role they need; owners can manage membership and workspace settings.

## Roles and sharing

The workspace roles are:

| Role | Intended use |
|---|---|
| **Owner** | Manage workspace members/settings and content |
| **Editor** | Create and edit content |
| **Commenter** | Read and comment |
| **Viewer** | Read-only access |

Page grants inherit down the page tree. Page sharing can grant access to specific people, and page permissions can widen or narrow access relative to the workspace role. Share only the pages that collaborators should see.

## Documents

- Click in the editor and use the toolbar or keyboard shortcuts for headings, lists, links and other rich-text blocks.
- Type `@` to link another page. The linked page shows its backlinks.
- Select text to add a comment or use the comments panel to follow a thread. Resolve threads when finished.
- Open version history to preview or restore an automatic snapshot or named version.
- Add files through the page controls. Downloads are permission checked.
- Use the document toolbar to export Markdown or open the browser print dialog for PDF.
- An owner can publish a read-only snapshot for sharing outside the workspace; republish to update the snapshot or revoke it to disable access.

## Databases

Create properties to describe each row, then use the view controls to make table, board or chart views. Add filters and sorts per view. Boards can be grouped by a property; drag rows/cards to reorder.

Relations connect rows in different databases. Rollups aggregate related data, and formula properties calculate from row values. For personal context on a row, open it and add its collaborative notes document.

Import supported CSV/JSON, Notion exports or Markdown folders through the import/template entry points. Review the import summary: unsupported content is reported and may be represented differently. Export a database view as CSV to download its current rows and visible columns.

## Mind maps, drawings and charts

- In mind maps, use Tab to add a child, Enter to add a sibling, F2 or typing to rename, and the arrow keys to navigate. Drag branches to move or re-parent them.
- Drawings are shared Excalidraw canvases. Use shapes, arrows, text and freehand tools; export as PNG or SVG.
- Create a chart view from a database, choose the chart type/grouping/aggregation, and apply filters. In a document, add a chart block and select the source database. Readers still need database access to see its data.

## Find content and organize your home

Press Ctrl/Cmd+K to search accessible page titles, document text, mind-map ideas, drawing text and database rows. If semantic AI search is enabled, related-by-meaning results appear alongside keyword results.

Use favourites to pin pages and reorder them. The home area also shows recent and recently modified pages and quick-create actions.

## AI

AI is optional and depends on server configuration and a configured provider/model. In **AI settings**, choose a provider/model and save your personal key if required. The server may also provide a default model or offline demo model.

- Use the editor's AI action to rewrite selected text or summarize a page; inspect the result before replacing or inserting it.
- Use **Generate** from a page to create a mind map or database from notes.
- Use **Ask AI** for workspace questions. Check the linked citations; conversations are private to the person who asked.

AI requests send relevant content to the selected provider and may incur charges. See [AI and Factory](AI-and-Factory.md) for more.

## Phone and offline use

Use Ymer in a mobile browser or install the web app from the browser's install/add-to-home-screen command. The production web app caches its shell. Pages you've opened as documents, mind maps or drawings can be edited offline; changes synchronize after reconnecting.

Databases, comments, files, search and AI need a network connection. Before signing out, reconnect and wait for pending edits to sync: sign-out clears offline data and requires a connection.

## Customer portal

If available in your installed release, a workspace owner can publish an intake form under **Customer portal**. Customers can submit an idea without becoming workspace members and follow a private project link. They may be able to answer brief questions, sign off the brief, review releases and request changes. Customer links should be treated as private credentials; the repository changelog currently lists this functionality as Unreleased.
