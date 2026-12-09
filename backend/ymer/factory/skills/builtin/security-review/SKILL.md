---
name: security-review
version: 1
description: Check new code for the usual security mistakes before finishing a task.
when: The task handles user input, sign-in, passwords, tokens, sessions, file uploads or paths, database queries, HTML output, or runs commands.
inputs: The current task and the files it changed.
outputs: Fixes for what the checklist finds, a test for each fix, and one line in the finish_task summary naming what was checked.
stop: Every checklist item is checked or does not apply, and run_tests passes.
default: true
---
Before finishing, go through the files you changed with this checklist. Fix what you find
and add a test that would have caught it.

Input and output
- All input from people or other systems is checked: type, length, allowed values.
- Database queries use parameters, never strings built from input.
- HTML output escapes text from users (use the framework's escaping, never raw HTML).
- File paths from input cannot leave the intended folder (no "..", no absolute paths).
- Commands are never built from input; if one must be run, pass arguments as a list.

Access
- Every action that reads or changes someone's data checks who is asking and that they
  may do it, on the server, not only in the interface.
- Ids from the request are looked up within what the person may see, so guessing another
  id finds nothing.

Secrets and sessions
- Passwords are stored only as slow hashes (bcrypt, scrypt or argon2, or the standard
  library's pbkdf2 with many rounds), never in plain text or a fast hash.
- No keys, tokens or passwords in code, tests, logs or error messages. Read them from the
  environment.
- Session and reset tokens come from a secure random source and expire.

Errors
- Error messages to users say what went wrong without internal details (stack traces,
  queries, paths).

In the finish_task summary, add one line: "Security: checked <items>; fixed <what>".
