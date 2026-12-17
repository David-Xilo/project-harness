# Working rules

These apply in every project on this machine. A project's own AGENTS.md or CLAUDE.md may
add exceptions.

The operator is the person you work for in the session.

## Steps for the operator

When a step is the operator's to do (sudo, an account, a web console, a file, a decision,
a play session), give every step in order with exact paths and a "Done when" check; never
a summary they have to ask to expand.

- Single trivial commands (such as `gh pr merge 12`), web-console steps, and decisions go
  inline in chat, each command in a fenced `sh` block starting with its `cd`.
- Multi-command shell steps, installs or setup, and anything needing `sudo` go into
  executable scripts instead of pasted command blocks:
  - Commit the script where the project keeps its tools (`scripts/`) only when it is
    reusable across machines and holds no local paths or secrets.
  - Otherwise write it in `.operator/` at the main checkout root (`YYYY-MM-DD-<slug>.sh`
    for user commands, `YYYY-MM-DD-<slug>-sudo.sh` for root commands; never inside a
    worktree, and for a submodule in the superproject's main checkout). Create the folder
    with `mkdir -p .operator && printf '*\n' > .operator/.gitignore` so git ignores it with
    no tracked file changed, and keep dated scripts there as a local audit log (renaming
    finished scripts to `.done.sh` once applied so `/decisions` skips them).
  - Never call `sudo` inside a script. Every `-sudo.sh` file holds only privileged commands
    and guards `[[ "${EUID:-$(id -u)}" -eq 0 ]]`; every other `.sh` file holds only
    unprivileged commands and guards `[[ "${EUID:-$(id -u)}" -ne 0 ]]` so caches and
    checkouts stay user-owned. When a step mixes root and user work, write both files and
    put root prerequisites first so `sudo` prompts once at the start; when a root step
    depends on a long unprivileged build, give two separate commands rather than chaining
    `&& sudo` after the slow step.
  - Start every script with `#!/usr/bin/env bash` and `set -euo pipefail`, make it safe to
    re-run where practical, end it with the "Done when" check, `chmod +x` it, and run
    `bash -n` (plus `shellcheck` when installed) before handing it off.
  - In chat, give a fenced `sh` block starting with `cd` to the main checkout, a `cat`
    line to inspect each script, the run commands (`sudo bash` for `-sudo.sh`, `bash`
    otherwise), and the "Done when" check.
- Settings files go as complete files to copy or paste over, never fragments.

## Git and pull requests

Commit without asking for a preview or approval; follow the repository's `AGENTS.md` for
message style.

- Where a project's rules name task branches, commit only on your own.
- Push your own work without asking. Never force-push, rewrite published history or delete
  remote branches.
- Keep `git` and `gh` commands prefix-matchable: invoke the binary directly with literal
  arguments (no `bash -c`, variable assignments, or chained `cd &&` around network calls),
  separate local prep from network commands, and run multi-repo `git fetch` or `gh pr list`
  sweeps concurrently rather than in a serial loop.
- Carry no `Co-Authored-By:`, `Claude-Session:`, or other attribution trailers in commit
  messages. Leave already-pushed commits alone.
- Before opening or marking a PR ready: run the project's checks, run `no-comments` when
  the diff adds comments, run `blast-radius` when changing shared interfaces or contracts,
  and review the diff (`code-review` or reading `git diff <base>...`).
- In a PR body, list written paths on a `Locks:` line when the repository runs parallel
  lanes, put `Plan-row: <ID>` (or `Plan-row: <plan-file>:<ID>`) on its own line during
  parallel `/kickoff` waves instead of editing the plan file, and include
  `Author-model: <family>` (`claude` or `gemini`, etc.) on its own line when cross-model
  PR review is configured. Apply `hold-merge` to any PR that must wait for the operator
  (such as host preconditions or a wave-end submodule pointer root PR).
- Marking a PR ready triggers the `David-Xilo/cross-review` pipeline: Stage 1 read-only
  cross-model review (`cross-reviewed` / `cross-review-failed`), optional bounded Stage 2
  remediation and Stage 3 unblock, and Stage 4 background auto-merge (on by default for
  watched repos unless opted out; gated by [hub-merge-gate.sh](hub-merge-gate.sh) and
  fail-closed CI / trusted check verification, while always holding protected paths and
  `hold-merge` PRs for the operator). When addressing findings manually in a checkout, run
  `cross-review-resolve <PR>` (installed by the service), adding
  `--ack-off-diff "<summary>"` when off-diff findings were posted — or, where the command
  is not installed, post a PR comment with `Off-diff-ack: <summary>` on its own line — and
  stop for the operator to merge. Never remove stop labels (`cross-reviewed`,
  `cross-review-failed`, `cross-remediated`, `cross-remediation-failed`,
  `cross-unblocked`, `cross-unblock-failed`) yourself.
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

- Done means deleted. For standalone work, remove a finished row or step from the plan in
  the commit that finishes it; for parallel `/kickoff` lanes, leave the plan file
  untouched, tag `Plan-row: <ID>` in the PR body, and let `/kickoff` delete merged rows in
  one wave-end batch so concurrent PRs never conflict on the plan table. Keep no done list
  and move no text to another file: the commit is the record.
- In a file other sessions edit, change only your own row. Locks and progress go in the
  pull request body.
- Write by hand nothing a command can print: a count, a version, a list of routes or
  files.
- Write a research note only when a decision depends on it. The decision takes one line
  in the decision log; working notes stay in the commit message or the pull request.
- When a plan fails its size check (`doc-budget.sh`), cut the plan. Do not raise the
  budget.

## Scratch files

A file a session writes is committed, kept in `.operator/` for the operator to audit and
run, or scratch.

- Commit a script that runs across machines, or whose output a commit, a pull request or a
  plan cites, where the project keeps its tools.
- Keep one-off or machine-local operator scripts in `.operator/` at the main checkout
  root, as above. Do not delete `.operator/` when pushing.
- Everything else goes in `.scratch/<task>/` at the project's root (`<task>` is the plan
  row or the branch): throwaway scripts, logs, clones, fixtures, build caches and
  `TMPDIR`. Use it in place of `/tmp` and the session's scratchpad.
- The root is the main checkout, never a worktree (`git worktree list` names it first),
  and for a module the project that pins it (`git rev-parse
  --show-superproject-working-tree`).
- Create the folder with `mkdir -p .scratch && printf '*\n' > .scratch/.gitignore`: git
  then ignores it in every repository, with no tracked file changed.
- Delete your `.scratch/<task>/` once the task's work is pushed. Nothing in `.scratch/`
  is needed later, so the operator may empty it at any time.

## Context

At a pull request or milestone boundary, or after two context compactions in one session,
prefer `/handoff` and a fresh session instead of riding repeated compactions. When
compacting, keep the list of modified files, the checks run with their results, and every
boundary the operator stated.
