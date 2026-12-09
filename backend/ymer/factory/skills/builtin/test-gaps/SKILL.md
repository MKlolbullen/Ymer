---
name: test-gaps
version: 1
description: Find behaviour the tests do not cover yet, and cover it.
when: The task asks for tests, coverage or hardening, fixes a bug, or follows a failed check run.
inputs: The current task, the code it concerns and the existing tests.
outputs: New or extended tests for each uncovered case, and fixes for any bug they expose.
stop: Every case on your list has a test, and run_tests passes.
default: true
---
1. Read the code the task concerns and its tests. List, in your reply, the behaviours the
   code has: the normal case, each branch, each error it raises or returns, and the edges
   (empty, one, many, the largest allowed, wrong type, missing).
2. Mark which of them a test already checks. The unmarked ones are the gaps.
3. For a bug fix: first write a test that fails because of the bug, run it and see it
   fail, then fix the code and see it pass.
4. Write one small test per gap, named for the behaviour ("rejects an empty title"), in the
   style of the existing tests. Avoid tests that only repeat the implementation.
5. If a new test fails, decide whether the code or the test is wrong. Fix the code when it
   is the code; say so in the summary.
6. Keep tests fast and independent of the network, the clock and each other.
