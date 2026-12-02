# Bug fix

**You own this task. Plan, review, verify.** Hand the search and the fix to subagents and
stay in the lead.

Be scientific. Every line that ships traces to runtime evidence. A belt-and-braces change
that "might help" is a hypothesis, not a fix, and it doesn't ship. When the evidence
refutes a hypothesis, revert what it motivated. The smallest change the evidence
justifies ships, nothing more.

1. Reproduce it yourself on the surface where it happens: the project's verification
   skill, the CLI, the app, the service. Ask the user to reproduce only with a stated
   reason the surface can't be reached, and only after driving it as far as it goes. If
   it won't reproduce, build the trigger, tighten the conditions, or instrument until it
   fires.
2. Binary-search the cause. List the candidate hypotheses, then rule them out until one
   survives. Seed them with `desk:how` over the subsystem and `desk:why` for its regression
   history. Each pass, take the split that cuts the most of what remains, get runtime
   evidence, eliminate. When the program's state is unclear, add logging and read it as
   the code runs; don't guess. Drive a long hunt with `/loop`. Confirm the surviving
   mechanism with runtime evidence before step 3.
3. Plan the fix. If it crosses a function boundary, `desk:architect` first. Hand the change to
   a subagent (the fast model, or the strong one for a subtle fix) with a precise scope.
4. Verify on the same surface: the original repro now passes. "Inconclusive" or the wrong
   surface is not a pass: say so. Unit tests show branch behaviour, not that the bug is
   gone.
5. Order the commits so the repro check proves the bug before the fix lands. Keep a
   permanent regression test only when a cheap behavioral test earns its place under the
   `test-behavior-not-implementation` principle (`sequence-verifiable-units`); avoid
   piling up brittle or redundant tests.
6. `code-review` on the diff, then the PR.

**Reply:** what was broken, the cause, the fix, how you verified it, with the failing and
then passing repro output pasted as is.
