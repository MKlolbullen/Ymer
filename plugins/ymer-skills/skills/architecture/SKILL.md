---
name: architecture
description: "Keep the code to the approved architecture, and record any necessary deviation. Use when: The task adds a new component, module, data store or interface between parts, or the code you find does not match the architecture."
---

# architecture

> This playbook comes from Ymer's build agent. Where it names one of Ymer's tools, use your own equivalent: `list_files` and `read_file` read the repository, `write_file` edits a file, `run_tests` runs the project's tests, and `finish_task` with outcome "blocked" means stop and say exactly what is missing.

- **Inputs:** The approved architecture, the task's component, and the existing files.
- **Outputs:** Code placed in the component the architecture names, and a note in the finish_task summary for any deviation.
- **Stop when:** The new code lives where the architecture says, and any deviation is explained in the summary.

The architecture was approved by people. Treat it as the plan you build to.

1. Find the task's component in the architecture. Put the code in the module, folder or
   layer the architecture gives it. Keep the boundaries it draws: for example, interface
   code does not talk to the data store directly if the architecture puts an API between.
2. Use the names the architecture uses for components, entities and fields, so people can
   follow the code from the document.
3. Data shapes and interfaces between components are contracts. When you add one, write it
   down in code once (a type, a schema, a function signature) and use it from both sides.
4. If the architecture cannot work as written (it names something the stack cannot do, or
   two parts contradict), choose the smallest change that works, build it, and say in the
   finish_task summary what you changed and why. Never silently redesign.
5. If following the architecture would mean building something the task did not ask for,
   build only the task.

<!-- Generated from Ymer's architecture skill, version 1 (sha256:8ea1b16b4bdba520e9c2b57040356afa4250fdfbfee89f8086a65f2388c87a8e). Do not edit: run `flask factory-skills-package`. -->
