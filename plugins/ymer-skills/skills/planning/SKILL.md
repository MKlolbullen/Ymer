---
name: planning
description: "Break a large or unclear task into small steps before writing code. Use when: The task touches several files or components, its detail is vague, or it is the first task of an empty app."
---

# planning

> This playbook comes from Ymer's build agent. Where it names one of Ymer's tools, use your own equivalent: `list_files` and `read_file` read the repository, `write_file` edits a file, `run_tests` runs the project's tests, and `finish_task` with outcome "blocked" means stop and say exactly what is missing.

- **Inputs:** The current task, the brief, the architecture and the existing files.
- **Outputs:** A short numbered plan in your reply, then the steps done in order, each ending with passing tests.
- **Stop when:** The plan is written and every step in it is done or reported as blocked.

1. Read before planning. Call list_files, and read_file on the files the task will touch.
   Do not plan from memory of earlier tasks; the files are the truth.
2. Restate the task in one sentence, in terms of what a person using the app can do
   when it is finished.
3. Write a numbered plan of 2 to 6 steps in your reply. Each step:
   - changes few files (one to three),
   - can be tested on its own,
   - names the file(s) and the test that proves it.
4. Order the steps so the app works after each one: data and logic first, then the
   interface, then wiring.
5. Leave out anything the task does not ask for. If later tasks in the list will need a
   hook, leave room for it (a function or a field) but do not build it.
6. Work the plan. After each step run run_tests. If a step turns out wrong, change the
   plan in your reply and say why, rather than quietly doing something else.
7. If the task cannot be planned without information the brief does not give, finish
   with outcome "blocked" and say exactly what is missing.

<!-- Generated from Ymer's planning skill, version 1 (sha256:4e713d9aff96567c739d3aa13e5bad1a32c8665dd431d659ce02e4844ef25595). Do not edit: run `flask factory-skills-package`. -->
