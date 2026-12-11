# Ymer skills

Ymer's build playbooks (planning, implementation, architecture, security review, test gaps, handoff) for working on an app Ymer built or on any repository.

These are the same playbooks Ymer's own build agent loads, packaged for Claude Code and
Codex. Each skill says when to use it, what it works from, what it produces and when it
is finished.

- **architecture**: Keep the code to the approved architecture, and record any necessary deviation.
- **handoff**: Leave the app easy to pick up: how to run it, what it does, and what is left.
- **implementation**: House rules for writing code that fits the app and keeps the tests green.
- **planning**: Break a large or unclear task into small steps before writing code.
- **security-review**: Check new code for the usual security mistakes before finishing a task.
- **test-gaps**: Find behaviour the tests do not cover yet, and cover it.

## Install

Claude Code:

```sh
claude plugin marketplace add <path or URL of this repository's plugins folder>
claude plugin install ymer-skills@ymer
```

Codex:

```sh
codex plugin marketplace add <path of this repository's plugins folder>
codex plugin add ymer-skills@ymer
```

The files are generated from `backend/ymer/factory/skills/builtin/` by
`flask factory-skills-package`; change the skills there, not here.
