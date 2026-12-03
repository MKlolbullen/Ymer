# YM-01-04B — Follow-up release verification

PR #55 merged; current main a60ced69 passed all four CI jobs (400 backend tests, 10 live tests deselected) in run 47085720285. Release bump and stale-lock control passed. Locked Python application and build audits reported zero findings in 47085720594. Frontend (16 affected package entries) and two historical potential secrets remain open.

The original #55 errors (unterminated regex and unsupported uv sync flag) were corrected before main's successful CI. Intermediate release run 47082594241 passed 13 applicable jobs; the final PR-head failure records contain no accessible jobs, so final release acceptance must be measured again. The API build in 47082645926 was amd64 only. Current release configuration requests amd64 and arm64 for API PRs; verify actual build invocation and completion for both.

This follow-up moves tomllib imports into manifest/lock commands, preserving Python 3.10 support for version-only commands used by the Ubuntu 22.04 VM installer. Python 3.12+ remains required for lock-aware check/set. Expand release PR path coverage to backend and Factory Dockerfile source changes. The existing version-bump implementation still has a non-atomic multi-file write window; use a clean checkout, serialize releases and do not retry an interrupted bump against a partial tree. Restore the pre-bump manifest set from the intended commit before retrying. A transactional recovery mechanism is a separate follow-up; no unsupported claim of atomicity.

Acceptance: new CI and release run, check both API architectures, wheel and sdist and bundle smoke. No release publishing, dependency updates, secret exemptions or repository governance changes.
