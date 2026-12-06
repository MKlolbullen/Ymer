# AI and Factory

Ymer's AI features are optional. The server mediates model requests and applies Ymer's permission checks to content retrieval. AI calls send relevant content to the configured provider and may incur charges.

## Configure AI

An administrator configures the server-side model and embeddings. Users can open **AI settings** beside their account name to select a saved provider/model or save their own provider key. Supported options documented by the project include Anthropic, OpenAI-compatible endpoints, xAI, Gemini and Venice.ai, plus a built-in offline demo model. Exact model IDs must be available to the provider/account.

Manual deployments should configure a stable random `YMER_AI_CREDENTIAL_SECRET` for encrypting saved user keys, shared by the API and Factory worker. The documented fallback derives encryption from `YMER_SECRET_KEY`; changing the encryption secret requires users to re-enter saved keys. `YMER_AI_PROVIDER=off` disables chat for everyone. Embedding settings are separate from chat settings; after changing embedding model, the repository documents `flask --app wsgi ai-reindex` from `backend/`.

For exact variable names and provider-specific details, use the [repository environment example](https://github.com/MKlolbullen/Ymer/blob/main/.env.example) and [development guide](https://github.com/MKlolbullen/Ymer/blob/main/DEVELOPMENT.md).

## AI features

- **Writing assist:** rewrite selected text, fix spelling/grammar, shorten, expand, summarize or change format. Review the result before replacing or inserting it.
- **Generate from notes:** create a mind map or typed database from a page or pasted notes.
- **Semantic search:** find pages and rows related by meaning, not only exact keywords.
- **Workspace Q&A:** ask questions over accessible pages and database rows; answers include citations linking to sources. Follow-up questions preserve conversation context.

AI search and answers only use pages the current user can access. Rewriting requires edit access. A user’s private conversations are not shared with other workspace members.

## Factory workflow

The Factory is an AI-assisted app-building workflow. It converts source material into a reviewed plan, executes tasks in a sandbox, and delivers numbered releases.

1. **Create a Factory page and select sources.** Sources may include documents, requirement databases, mind maps and sketches. The Factory reads sources only with the initiating user's access.
2. **Draft the brief.** The AI creates an editable document with users, features, constraints, out-of-scope items, decisions and source links. It can ask questions; answer them or mark them unnecessary.
3. **Approve the brief.** An editor approves only after required questions are resolved. Approved versions are saved and frozen; reopening them allows changes.
4. **Plan architecture and work.** Choose or accept a supported stack. The Factory creates an architecture document, system map and task database. An editor reviews and approves the plan.
5. **Build.** The agent works through tasks, reads and writes project files, and runs tests in a configured sandbox. Follow its log, inspect files or stop a build. A failed task stops the run; later builds can resume from remaining work.
6. **Run checks and review.** Configured lint, build, tests and smoke checks run on successful builds. A release must have passing checks for the exact files it includes. Failed checks can create fix tasks; auto-fix is configurable.
7. **Approve and deliver.** An editor reviews the file changes and release notes, then approves a frozen numbered release. Download the release ZIP, preview eligible web apps, or push to a supported Git host using a token for that operation.
8. **Iterate.** Create change requests or convert source edits into requests. Planning adds new tasks, leaving completed tasks intact; build and review a new release.

Workspace owners can configure monthly Factory token budgets. The README documents a default of 20 million tokens unless the server sets another default.

## Sandbox and limits

Generated code does not execute inside the Ymer API process. The Factory sandbox may be:

- Local Docker, using images from `make factory-images` and `YMER_FACTORY_SANDBOX=docker`.
- Hosted Modal, using the configured Modal credentials and `YMER_FACTORY_SANDBOX=modal`.
- A demo sandbox in development, which checks placeholder output but does not execute the generated code.

The sandbox runs commands in disposable, resource-limited environments; the Docker configuration is isolated and network-restricted. The release bundle supports the demo or Modal according to the README; local Docker builds require the development setup. Do not treat demo-sandbox checks as evidence that real application code ran.

## Customer portal

The changelog lists the Customer portal as Unreleased. When present in a deployment, a workspace can accept external ideas through an intake link and give each customer a private project page to answer questions, sign off a brief, review/download releases, accept delivery or request changes. Customers do not become workspace members and do not receive access to internal workspace pages, architecture or build logs. Verify availability against the release you installed.
