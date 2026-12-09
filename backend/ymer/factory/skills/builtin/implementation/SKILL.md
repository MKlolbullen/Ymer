---
name: implementation
version: 1
description: House rules for writing code that fits the app and keeps the tests green.
when: The task adds or changes behaviour in the app's code (most tasks).
inputs: The current task, the stack's layout and the existing files.
outputs: Whole-file writes that follow the existing style, with a test for every change in behaviour.
stop: The change is in, a test covers it, and run_tests passes with the final files.
default: true
---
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
