---
name: implementation
description: "House rules for writing code that fits the app and keeps the tests green. Use when: The task adds or changes behaviour in the app's code (most tasks)."
---

# implementation

> This playbook comes from Ymer's build agent. Where it names one of Ymer's tools, use your own equivalent: `list_files` and `read_file` read the repository, `write_file` edits a file, `run_tests` runs the project's tests, and `finish_task` with outcome "blocked" means stop and say exactly what is missing.

- **Inputs:** The current task, the stack's layout and the existing files.
- **Outputs:** Whole-file writes that follow the existing style, with a test for every change in behaviour.
- **Stop when:** The change is in, a test covers it, and run_tests passes with the final files.

Follow the code that is already there:
- Match the existing layout, naming, formatting and error handling. Put new code where
  similar code already lives. Do not reorganise files a task did not ask you to touch.
- Use only the language's standard library and the packages the stack provides. The
  sandbox has no network, so nothing can be installed.

Writing:
- write_file replaces the whole file. Read the current file first and send it back
  complete, with your change, so nothing is lost.
- Keep functions small and named for what they do. Prefer plain data and functions over
  frameworks of your own.
- Handle the error cases the task implies (empty input, missing record, wrong type) with a
  clear message, not a crash.
- No secrets, keys or personal data in code, tests or sample data. Read configuration
  from the environment.

Testing:
- Add or extend a test for each change in behaviour, next to the existing tests and in
  the same style. Test what a user of the code sees, not its internals.
- Run run_tests after your last change. When a test fails, read the output, fix the
  cause (not the test, unless the test is wrong), and run again.
- Call finish_task with "done" only after the tests passed with your final files.

<!-- Generated from Ymer's implementation skill, version 1 (sha256:12fff20ab4ef2bad4f2f7ec1a58abd1b4fe227e85ae13b32139163ded3462f74). Do not edit: run `flask factory-skills-package`. -->
