# Features

Ymer brings a team's documents, structured information and visual thinking into one workspace. The capabilities below describe the current project documentation; some may depend on deployment configuration or be awaiting release acceptance.

## Documents and collaboration

- Rich-text editing with headings, lists, task lists, quotes, code and links.
- Live multi-user editing with cursors, selections and presence.
- Comment threads anchored to text, with replies, resolve/reopen and delete.
- Automatic version snapshots and named versions, with preview and restore.
- File and image uploads to S3-compatible storage, delivered through permission-checked, short-lived URLs.
- Page mentions and backlinks; page trees can be nested and reordered.
- Markdown export and browser print-to-PDF.
- Workspace owners can publish or revoke a read-only text snapshot of a saved document. A snapshot does not expose later edits, child pages, comments or attachments.
- A database row can have its own collaborative notes document.

## Databases and notebooks

Create databases with title, text, number, select, multi-select, date/date range, checkbox, URL, person and file properties. People may be workspace members or names that can link to a member when they join.

Each database supports:

- Table, board and chart views, with view-specific filters and sorts. Boards can be grouped; rows and cards can be reordered.
- Relations between databases and rollups, including filtered and two-relation rollups, counts, sums, averages, medians, min/max, weighted averages and percent checked.
- Formula properties for arithmetic, comparisons, conditional logic, text, rounding and date calculations.
- CSV and relational CSV/JSON imports, including recognized links between tables.
- CSV export of the current rows and visible columns.

Workspace home includes favourites, recent and recently modified pages, quick creation and workspace search. Navigation history follows an account across devices. Live database events refresh related rows, views, relations and rollups, with reconnect refresh and polling fallback.

## Mind maps, drawings and charts

- **Mind maps:** collaborative canvases with keyboard-first node creation and navigation, branch movement, re-parenting, layout, colour, undo and page links.
- **Drawings:** collaborative Excalidraw whiteboards with live pointers; export to PNG or SVG. Drawing text can be searched.
- **Charts:** bar, horizontal bar, line, area, pie and doughnut charts from database views. Group by dates or properties, aggregate numeric data, split into series, stack and show running totals.
- **Chart blocks:** embed a live database chart in a document, with a data table. Readers without database access see an access notice.
- Mind maps, drawings and charts can be exported as PNG; chart views use the filters of their database view.

## Templates, duplication and import

- Starter workspaces include Getting started, Team wiki, Personal notes and Product team, as well as a blank option.
- Built-in page templates include meeting notes, project briefs, weekly plans, decision records, retrospectives, task trackers, reading lists, bug trackers and brainstorms.
- Save a page and its contents as a workspace template; duplicate pages and supported contents, including database rows/views and attached files.
- Import a Notion Markdown & CSV export, Markdown files, CSV files, or a ZIP of a notes folder such as an Obsidian vault. Page hierarchy and recognized links are retained where supported.
- Import results identify content that could not be represented. For example, imported tables may become text blocks.

## Search and AI

- Keyword search covers page titles, document text, mind-map ideas, drawing text and database rows, with typo tolerance and permission filtering.
- Optional semantic search finds related content by meaning.
- AI writing assistance can rewrite selected text or summarize a page.
- Generate a mind map or database from a page or supplied notes.
- Ask questions across pages and database rows; answers include source citations. Conversations are private to the person who asked.
- AI reads use the same permission checks as the rest of Ymer. Rewriting requires edit permission.
- Configure a supported provider/model in AI settings; AI requests send relevant content to that provider and may incur charges.

See [AI and Factory](AI-and-Factory.md) for provider setup, Factory stages and sandbox requirements.

## Factory and customer work

The Factory guides a team from source pages and requirements through a brief, questions, architecture, tasks, an agent-assisted build, checks, review and numbered releases. It supports iterative change requests and delivery as a ZIP or push to a Git provider. Builds use a configured sandbox rather than executing generated code inside the Ymer API process.

The repository changelog lists a Customer portal under **Unreleased**: a public intake form and a private customer project page for sign-off, release review, downloads, change requests and conversation. Check the release notes before assuming it is available in a particular installed release.

## Phone, offline and clients

- Responsive phone layout and installable web app/PWA.
- The production web build caches its app shell. Documents, mind maps and drawings that have been opened can be edited offline and synchronized when connectivity returns.
- Databases, comments, uploads, search and AI require a connection.
- Signing out clears local offline copies and warns about unsynchronized edits. Signing out requires a connection.
- Optional desktop and native phone packages connect to an existing Ymer server.

Offline web-app support requires a production build and HTTPS, or localhost. See [Installation](Installation.md) and [Troubleshooting](Troubleshooting.md).

## Workspace administration and safety

Workspaces support owner, editor, commenter and viewer roles. Page permissions inherit through the page tree and can be adjusted for guests or workspace members. The API scopes queries to workspace permissions; denied page access is not exposed as a permission-bearing response.

Other administrative features include sign-up controls, rate limits, an audit/activity log and configurable AI/Factory services. See [Architecture and Operations](Architecture-and-Operations.md).
