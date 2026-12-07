# Living Specs — LS-01 proposal foundation

[Home](Home.md) · [Factory](Factory.md) · [Roadmap](../engineering/next-product-wave.md)

## Review workflow

Open **Proposals** in a workspace. Draft a new document (Markdown), empty
database, or title change, choosing an editable parent or target. The proposal
remains pending until an editor reviews it. Preview the actual Markdown or
old/new title; optionally edit the title/content and add a review comment.
Accept creates or renames the page; reject changes no page. The queue retains
accepted and rejected records, including reviewer, source run and resulting
page links when visible. Edited acceptance preserves both the original draft and
reviewed payload. The most recent 100 visible records per status are shown.

## API

All paths are relative to /api/workspaces/{workspace_id}/proposals.

| Method | Path | Purpose |
| --- | --- | --- |
| GET | ?status=pending | List visible proposals (pending, accepted, rejected) |
| POST | / | Submit {kind, anchor_page_id, title, content_md} |
| POST | /{id}/accept | Accept with optional comment/title/content_md |
| POST | /{id}/reject | Reject with optional comment |

The kinds are create_page, create_database and rename_page. Null anchor
means workspace root for creation; rename requires a target. Only create_page
accepts Markdown. A client cannot supply a source run or impersonate an agent.

## Factory

YMER_FACTORY_WORKSPACE_PROPOSALS=true enables the propose_document tool for
real build agents. The worker derives its actor and project from the run.
The tool only submits documents within that project, never changes existing
documents. A run can submit up to 20 proposals; repeated call IDs are deduplicated.
The proposal and audit use the normal fenced Factory transaction.

Both the initiating actor and reviewer must still have access at acceptance.
The proposal row is locked during review; a stale rename cannot overwrite a
changed title. Existing live content edits need a collaboration-aware patch
protocol before they can be enabled. Proposal payloads are not offline-cached.
Database backups include the proposal table; workspace-specific import/export
is not implemented yet.

## Next phases

General lineage edges, page-scoped memory and bounded agent context injection,
additional typed tools, and safe Yjs content updates are not implemented here.
Composable blocks and sandboxed release embeds follow those milestones.
