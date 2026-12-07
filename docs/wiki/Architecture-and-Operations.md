# Architecture and Operations

## How Ymer is built

- **Frontend:** React 18, TypeScript and Vite. It includes the editor, databases, canvases, search, Factory UI and a Workbox-based installable web app.
- **API:** Flask 3 is the source of truth for schema writes and authorization.
- **Realtime collaboration:** a Node/Hocuspocus service coordinates Yjs rooms for documents, mind maps and drawings. It asks Flask to authorize and load/save state; it does not access PostgreSQL directly.
- **Data:** PostgreSQL stores structured records, collaboration state, comments, versions, database data, search and AI embeddings. Redis stores rate-limit counters. MinIO or another S3-compatible service stores files.
- **Workers:** the AI indexing worker refreshes embeddings. The Factory worker processes builds and calls the configured sandbox.

The release bundle runs the services with Docker Compose. Development uses Docker for PostgreSQL, Redis and MinIO while the application processes run on the host.

## Accounts and access

- Workspaces contain members with owner, editor, commenter or viewer roles.
- Page-level permissions inherit down the page tree and may widen access for guests or narrow it for members.
- Each query is scoped to the workspace and the user's access. AI retrieval follows those same permissions.
- Browser sessions use httpOnly cookies with CSRF protection. API clients may use bearer tokens.
- Sign-up is open by default unless the operator disables it. Private installations should disable sign-ups and provision named users.

## Security controls

The project documents rate limits for authentication, uploads, Git pushes and the API; an audit log for sign-ins, membership/sharing changes, deletions, uploads and Factory activity; permission-checked file access; and short-lived presigned download URLs.

Factory code runs outside the Ymer process through the selected sandbox backend. Keep the server, Docker daemon, secrets and deployment network under trusted administrative control. A Docker administrator can access server data and secrets.

## Production operations

Before exposing a server publicly:

1. Set `YMER_PUBLIC_URL` to the exact external URL clients use.
2. Use HTTPS and configure the expected proxy/cookie settings.
3. Decide whether registration should remain open.
4. Keep database, object storage and Redis ports private.
5. Configure and test backups, including uploaded files, and store encrypted copies off the server.
6. Run `ymerctl check` and review the production guide's monitoring and alerting setup.

The bundle's `ymerctl backup` archives the database and stored files; `ymerctl restore` checks an archive and takes a safety backup before replacement. The Debian package has a daily backup timer. Keep the matching private configuration and encryption secrets with recovery materials. Test restoration on a separate/disposable instance.

See the [production guide](https://github.com/MKlolbullen/Ymer/blob/main/docs/production.md) and [installation guide](https://github.com/MKlolbullen/Ymer/blob/main/INSTALLATION.MD) before operating a public or important deployment.

## Offline behavior and privacy

The production PWA caches the app shell and recent reads. Yjs copies of opened documents, mind maps and drawings are stored locally and can be edited offline; edits synchronize after reconnecting. Databases, comments, uploads, search and AI need connectivity. Signing out clears the local copies and warns if changes have not synced; sign-out itself needs a connection.
