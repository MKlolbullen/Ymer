---
name: handoff
description: "Leave the app easy to pick up: how to run it, what it does, and what is left. Use when: The task is the last one in the list, or it asks for documentation, a README, release notes or run instructions."
---

# handoff

> This playbook comes from Ymer's build agent. Where it names one of Ymer's tools, use your own equivalent: `list_files` and `read_file` read the repository, `write_file` edits a file, `run_tests` runs the project's tests, and `finish_task` with outcome "blocked" means stop and say exactly what is missing.

- **Inputs:** The brief, the task list, the app's files and the stack's test command.
- **Outputs:** An up-to-date README.md and a finish_task summary that says what was built and what is left.
- **Stop when:** README.md matches the code, and the summary names anything not done.

People who did not watch the build will take the app over. Write for them.

README.md (create it, or update the one there):
1. One paragraph: what the app does and for whom, in the brief's words.
2. How to run it and how to run the tests, with the exact commands from the stack.
3. Configuration: every environment variable the code reads, what it is for and an
   example value (never a real secret).
4. The layout: the main folders and what lives in each, a line each.
5. Known limits: anything the brief asked for that is not built, or built simply.

Check every command and name in the README against the files: no invented scripts,
paths or settings.

The finish_task summary: what was built in this task, and in a second sentence anything
left undone or worth a follow-up task.

<!-- Generated from Ymer's handoff skill, version 1 (sha256:ae1da21f69c98f10cb977987810772063c96f5e58814e7a745db63c41728b800). Do not edit: run `flask factory-skills-package`. -->
