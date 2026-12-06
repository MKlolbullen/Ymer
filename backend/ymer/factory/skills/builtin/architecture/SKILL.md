---
name: architecture
version: 1
description: Keep the code to the approved architecture, and record any necessary deviation.
when: The task adds a new component, module, data store or interface between parts, or the code you find does not match the architecture.
inputs: The approved architecture, the task's component, and the existing files.
outputs: Code placed in the component the architecture names, and a note in the finish_task summary for any deviation.
stop: The new code lives where the architecture says, and any deviation is explained in the summary.
default: true
---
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
