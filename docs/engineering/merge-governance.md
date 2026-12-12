# YM-01-03 — Merge governance

Status (checked 2026-12-11 with `gh api repos/MKlolbullen/Ymer/rulesets`): **active**. Ruleset 28756098 "Ymer main — engineering gate" protects `refs/heads/main`: pull request required with **0** approvals (not the 1 proposed below), review threads resolved, stale approvals dismissed, strict required checks Backend, Frontend, Collab and Native relay, no deletion or force push, no bypass actors. Ruleset 28226075 named below no longer exists. Release tags `refs/tags/v*` are covered by 28756058 "Immutable Ymer release tags" (no update or deletion, no bypass actors) and 28871054 "rules" (no deletion or force push). The rest of this page is the original proposal and activation plan, kept as a record; the acceptance matrix has not been recorded.

## Baseline (2026-12-03)

- PR #39 is open, clean and mergeable at db401005f2a89b71cfc440486893b20184027be5. CI run 47066570535 passed all four jobs and the strict database negative control. CodeRabbit completed successfully. Human approval not recorded. Sourcery's environment-file finding was rebutted with the actual file deletion and head-tree evidence.
- Existing ruleset 28226075 is active, deletion-only, with empty include/exclude lists. Preserve it until effective coverage is verified. Legacy branch protection reported disabled.
- MKlolbullen has admin permission. The second maintainer's identity and effective permission have not been verified. A personal repository's owner and collaborator do not have equivalent administrative ownership; both must at minimum be able to push feature branches, review and merge eligible PRs. Consider an organization-owned repository with two owners separately if equal administrative control is required.

## Desired policy

See [main-governance.json](../../.github/rulesets/main-governance.json), a staged REST request body (disabled by default). Protect only refs/heads/main. Require PRs, one independent approval, dismissal of stale approvals and resolved review conversations. Prevent branch deletion and force pushes. Require successful Backend, Frontend, Collab and Native relay checks from CI, with branch up to date. No permanent bypass actors, no mandatory third-party review checks, no CODEOWNERS restriction or merge queue. Leave require_last_push_approval off to avoid two-person review deadlocks after reviewer pushes; stale approvals still require re-review. Agents use feature branches and PRs, not direct writes to main.

## Activation order (human administrator)

1. Review PR #39; securely back up local/deployed .env files before merge and restore them as ignored files if necessary. Obtain the other maintainer's approval and resolve the outstanding review conversation. Merge #39 normally and verify its main push CI is green.
2. Confirm both maintainers have accepted access and can push feature branches, approve each other's PRs and merge eligible PRs. Verify who can administer rulesets and recover access. Do not assume equal admin rights on a personal repository. If either account lacks access, stop.
3. Review this PR and merge it. Export/snapshot existing rulesets using the GitHub settings UI or authenticated gh CLI. Inspect effective main rules, including inherited rules, before changing anything.
4. In Settings > Rules > Rulesets, create a NEW branch ruleset targeting main, initially Disabled. Configure the JSON policy, keeping the old ruleset intact. Alternatively, with a locally authenticated administrator gh CLI, from the repository root:

   ```sh
   gh api repos/MKlolbullen/Ymer/rulesets --paginate
   gh api repos/MKlolbullen/Ymer/rules/branches/main
   gh api --method POST repos/MKlolbullen/Ymer/rulesets --input .github/rulesets/main-governance.json
   ```

   The POST is not idempotent: check for an existing rule by name first. Record the returned ID. Do not run twice. No credentials in files or shell arguments.
5. In the new ruleset editor, select each required check from recent successful GitHub Actions checks. Verify exact contexts against the UI or Checks API (job display names alone are not proof of context identity). Bind each to GitHub Actions as expected source; the staged JSON intentionally omits integration IDs because they have not been verified. Never activate with guessed check names or sources. Confirm main is the only matched branch.
6. Activate the new ruleset only after both maintainers are available and the four checks exist. Do not enable bypasses just to make a PR pass. If GitHub supports Evaluate mode for the account, optionally use it before activation; otherwise Disabled is the staging mode.
7. Exercise acceptance tests on disposable PRs, without merging failing code. Record evidence and the effective ruleset ID in the ticket.

## Acceptance matrix

- Both maintainers can create and push a feature branch.
- An ordinary PR triggers all four CI jobs. With no approval, merge is blocked; author cannot self-approve.
- A deliberately failing test blocks merge even with an approval; revert the test on the feature branch.
- A subsequent push dismisses the old approval; new approval from the other maintainer is required.
- An unresolved review conversation blocks merge; resolve after addressing it.
- A green, up-to-date, independently approved documentation PR merges normally. Repeat with roles reversed.
- Confirm a stale PR must update and rerun checks. Do not attempt destructive force-push/delete tests on real main; inspect effective rules or reproduce on a temporary branch with equivalent policy.
- Confirm main direct updates require PRs and no broad bypass actors exist. Check effective policy via Settings or gh api repos/MKlolbullen/Ymer/rules/branches/main.

## Recovery

If a check name changes, a workflow is broken or a maintainer loses access, stop merging and diagnose. Prefer restoring the check or access through a normal reviewed PR. If governance prevents recovery, an authorized administrator can temporarily disable ONLY the newly created ruleset in Settings, after recording its configuration, reason, time and the other maintainer's agreement when reachable. Keep the existing ruleset unchanged. Restore enforcement immediately after recovery and rerun acceptance. Do not delete the rule, permanently exempt an owner or bot, or share account tokens. Ensure the second maintainer knows who can perform recovery before activation.

Official API reference: https://docs.github.com/en/rest/repos/rules
