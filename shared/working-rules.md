# Working rules

These apply in every project on this machine. A project's own AGENTS.md or CLAUDE.md may
add exceptions.

The operator is the person you work for in the session.

## Steps for the operator

When a step is the operator's to do (sudo, an account, a web console, a file, a decision,
a play session), give every step in order with the exact commands and paths, ready to
paste, and a 'done when' check; never a summary they have to ask to expand.

- Put each command in a fenced `sh` block that starts with the `cd` it runs from.
- End with a "Done when" check.
- Settings files go to them as complete files to paste over, never fragments.

## Git and pull requests

Commit without asking for a preview or approval; follow the repository's `AGENTS.md` for
message style.

- Where a project's rules name task branches, commit only on your own.
- Push your own work without asking. Never force-push, rewrite published history or delete
  remote branches.
- Carry no `Co-Authored-By:`, `Claude-Session:`, or other attribution trailers in commit
  messages. Leave already-pushed commits alone.
- Before opening or marking a PR ready: run the project's checks, run `no-comments` when
  the diff adds comments, run `blast-radius` when changing shared interfaces or contracts,
  and review the diff (`code-review` or reading `git diff <base>...`).
- In a PR body, list the paths written on a `Locks:` line when the repository runs
  parallel lanes, and include `Author-model: <family>` (`claude` or `gemini`, etc.) on a
  line of its own when the repository runs cross-model PR review.
- When cross-model review posts findings, answer every finding in one round (fix or reply
  saying why not), resolve each addressed review thread on GitHub
  (`python3 -I scripts/crossreview.py resolve-threads <PR>`), then stop for the operator
  to review and merge. Never remove stop labels yourself.
- Project files may add exceptions; for example, a project may land work by pull request.

## Questions and defaults

- When a choice does not change the goal or an output the operator will notice, pick the
  sensible default, say which in one line, and keep going.
- When answers would change the result, ask every such question at once, each with your
  recommended answer.
- A choice that cannot be undone is the operator's.
- "Remind me" or "note this" means say it in chat.

## Checks and evidence

- Before calling work done, run the project's check command and show the command and its
  output.
- When reviewing, flag only gaps that affect correctness or the stated requirements.

## Docs

These are the default. Where a project's AGENTS.md says how its plan, research or history
files are kept, follow that.

- Done means deleted. Remove a finished row or step from the plan in the commit that
  finishes it. Keep no done list and move no text to another file: the commit is the
  record.
- In a file other sessions edit, change only your own row. Locks and progress go in the
  pull request body.
- Write by hand nothing a command can print: a count, a version, a list of routes or
  files.
- Write a research note only when a decision depends on it. The decision takes one line
  in the decision log; working notes stay in the commit message or the pull request.
- When a plan fails its size check (`doc-budget.sh`), cut the plan. Do not raise the
  budget.

## Scratch files

A file a session writes is committed or it is scratch.

- Commit a script that runs more than once, or whose output a commit, a pull request or
  a plan cites, where the project keeps its tools.
- Everything else goes in `.scratch/<task>/` at the project's root (`<task>` is the plan
  row or the branch): throwaway scripts, logs, clones, fixtures, build caches and
  `TMPDIR`. Use it in place of `/tmp` and the session's scratchpad.
- The root is the main checkout, never a worktree (`git worktree list` names it first),
  and for a module the project that pins it (`git rev-parse
  --show-superproject-working-tree`).
- Create the folder with `mkdir -p .scratch && echo '*' > .scratch/.gitignore`: git then
  ignores it in every repository, with no tracked file changed.
- Delete your `.scratch/<task>/` once the task's work is pushed. Nothing in `.scratch/`
  is needed later, so the operator may empty it at any time.

## Context

When compacting, keep the list of modified files, the checks run with their results, and
every boundary the operator stated.
