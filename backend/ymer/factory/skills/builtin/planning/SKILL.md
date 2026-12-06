---
name: planning
version: 1
description: Break a large or unclear task into small steps before writing code.
when: The task touches several files or components, its detail is vague, or it is the first task of an empty app.
inputs: The current task, the brief, the architecture and the existing files.
outputs: A short numbered plan in your reply, then the steps done in order, each ending with passing tests.
stop: The plan is written and every step in it is done or reported as blocked.
default: true
---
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
