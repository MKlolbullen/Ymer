# Frontend security candidates (YM-01-04A follow-up)

Draft investigation only; do not merge the temporary candidate workflow. Main 70bc327 is green after #59 (run 47099263320), but independent human approval was not recorded. Existing #60/#61 are independent upgrades and are not incorporated here.

The candidate matrix uses npm's resolver, without --force or legacy peer suppression, on the same baseline. Each variant is isolated and reports complete and production-only advisory counts. A candidate is not remediation until its actual generated manifest and lock are reviewed and committed, and the final branch passes CI. No write permission or auto-commit is used.

Candidate pins:
- lodash-es 4.18.1: same major, outside exact 4.17.21 constraints in Chevrotain; test the parser and rendering stack.
- NanoID 3.3.20 scoped to Excalidraw (already present elsewhere in the baseline lock); 5.1.16 scoped to Mermaid conversion (major migration from 4.0.2).
- KaTeX 0.18.2 scoped to Mermaid; crosses pre-1.0 minor boundary, including CSS class changes. Manual math rendering review required.
- Glob 14.0.6 scoped to Workbox, Minimatch 11.0.8 scoped to that Glob; major migrations, Node engine and Workbox API compatibility must be verified. Filelist's Minimatch 5.x is not blindly overridden.
- Combined variant only for interaction testing.

Advisory references: https://github.com/advisories/GHSA-xxjr-mmjv-4gpg, https://github.com/advisories/GHSA-f23m-r3pf-42rh, https://github.com/advisories/GHSA-r5fr-rjxr-66jc, https://github.com/advisories/GHSA-2v37-7h3g-55p8, https://github.com/advisories/GHSA-28wg-ghj8-5hjv, https://github.com/advisories/GHSA-238p-pmpm-9mq7, https://github.com/advisories/GHSA-g3hv-75wg-m249, https://github.com/advisories/GHSA-hqmv-qgp3-jx75, https://github.com/advisories/GHSA-qxr8-q827-836c. Registry audit output, not this preliminary list, determines residual findings; do not infer every advisory applies to every version.

Existing application tests, typecheck, build and dependency functional smoke checks are mandatory. Browser-level drawing import, math styling, collaborative edits and service-worker update/offline behavior still require targeted manual validation before accepting cross-major overrides. No audit ignores or weakening. Historical secret findings remain separate. Remove candidate workflow and temporary helper before merging actual remediation.
