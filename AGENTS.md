# project-harness

The operator's way of working with coding agents, written once so every agent in every
project follows it, and the skills (prompts for the agent) the operator runs in their
projects.

## Objective

- **What it holds.** Skills of three kinds, plus the scripts those skills run:
  - *Conventions* set the way of working: document structure, the pull request
    workflow, and how work starts and comes back to the operator
    (`shared/working-rules.md`, `/kickoff`, `/decisions`).
  - *Commands* are prompts the operator runs often or every once in a while
    (`/refactor`, `desk:code-cleanup`, `desk:blast-radius`).
  - *Learning* skills help the operator study code and ideas (`desk:how` and its teach
    mode, `desk:why`).
- **Who it is for.** The operator's own projects. The repository is public and others may
  use it, but nothing is added only for other users.
- **What stays out.** Anything that runs on its own, keeps state or is deployed (a
  daemon, a service, a hosted workflow) lives in its own repository with its own release
  and install. Scripts an agent or a skill runs stay: the merge gate, the doc budget, the
  worktree cleaner, the project bootstrap, the installer, the lint and the evals. A script
  both repositories need is copied into both.
- **When a skill earns its place.** It holds something the operator would otherwise
  retype, and it changes what the agent does compared with the plain model. A skill that
  loads on its own must show use in session history and pass the trigger evals; a
  manual-only skill is judged at the review.
- **Unused skills.** A skill unused for 90 days gets one decision: change the way of
  working so a convention or another skill calls it, or remove it. A skill that was wired
  in and is still unused at the next review is removed.
- **Review.** When the operator switches main model, and otherwise once a quarter,
  `/analyze-workflow` lists the bottlenecks and the skills unused for 90 days. A model
  switch also reruns the evals ablation, since a newer model may already do what a skill
  asks for.
- **Supported harnesses.** Claude Code and Antigravity, the ones the operator works in,
  under the same 90-day rule. Adding one is a line in `shared/harnesses.sh` plus an eval
  run. Skill text stays harness-neutral, but working in any harness is not a goal.
- **When the harness changes.** Only when the operator's workflow changes, or when the
  operator sets out to improve it (tune skills, close gaps). It keeps no roadmap beyond the
  steps in `plan.md` that come from those two.

## Operator contract

- **Base branch:** `development`. `main` moves only at tagged releases.
- **Check command:** `./scripts/check.sh`
- **Plan:** `plan.md`, open steps only. Delete a step in the commit that finishes it for
  standalone work; parallel `/kickoff` lanes leave `plan.md` untouched, tag
  `Plan-row: <ID>` in the PR body, and prune merged rows in one wave-end batch.
- **Parallelism:** No fixed cap on parallel subagent streams with disjoint paths or on
  open PRs. List written paths on a `Locks:` line (and `Plan-row: <ID>` for parallel plan
  lanes) in each PR body.
- **Git & PR rules:** Branch from `development`, open pull requests against `development`,
  and write commit subjects as `<area>: <what changed>` in short plain sentences with no
  `Co-Authored-By:` or session attribution trailers. Never force-push, rewrite published
  history, or push directly to `main`.
- **Cross-model PR review:** Include `Author-model: claude` or `Author-model: gemini` on
  its own line in every PR body. Marking a PR ready triggers one read-only checkout review
  from the paired model via the local watcher of the `David-Xilo/cross-review` service
  (running [/desk:cross-review](desk/skills/cross-review/SKILL.md)) and labels it
  `cross-reviewed` (or `cross-review-failed`) only after verifying the review landed on
  GitHub. A `cross-reviewed` label with zero trusted posted reviews fails
  `cross-review/threads` and [hub-merge-gate.sh](shared/hub-merge-gate.sh). When zero
  findings and zero unresolved threads remain, `cross-review/threads` turns `success`
  immediately. When findings or blockers remain, optional bounded automation in the
  watcher runs up to one Stage-2 review-remediation pass
  ([/desk:address-review](desk/skills/address-review/SKILL.md), applying `cross-remediated`
  / `cross-remediation-failed`) when no executable/CI/build/check protected path is modified
  and no finding or conflict targets any protected path (including `AGENTS.md` / `CLAUDE.md`),
  and up to one Stage-3 post-review unblock pass for merge conflicts, required behind-base
  merges (`git merge`, never force-push), and failing trusted CI/CodeQL checks (applying
  `cross-unblocked` / `cross-unblock-failed`) on non-protected PRs, while escalating
  executable protected diffs, protected-path findings/conflicts, protected Stage-3 diffs,
  and markerless binary or delete/modify conflicts directly to the operator without invoking
  an LLM or pushing. Stage 4 background auto-merge (on by default for watched repos unless
  opted out) drains clean non-protected PRs sequentially per repo through
  [hub-merge-gate.sh](shared/hub-merge-gate.sh) (unlimited default diff size, optional
  per-repo `--max-lines`, rejecting `hold-merge` and protected paths) plus fail-closed CI /
  trusted check verification on the combined base tree, using repeatable zero-LLM clean
  base updates kept separate from the 1-shot LLM `cross-unblocked` budget.
  Alternatively, a manual checkout fixes/answers each finding, runs
  `cross-review-resolve <PR>` (installed by the service), adding `--ack-off-diff "<summary>"`
  when off-diff findings were posted — or posts a PR comment with `Off-diff-ack: <summary>`
  on its own line when the command is not installed — and stops for the operator to merge.
  Only the repository owner removes stop labels (`cross-reviewed`, `cross-review-failed`,
  `cross-remediated`, `cross-remediation-failed`, `cross-unblocked`, `cross-unblock-failed`).
- **Operator scripts:** Put multi-command, setup, or `sudo` steps for the operator in
  gitignored `.operator/YYYY-MM-DD-<slug>.sh` at the main checkout root (splitting root
  commands into `-sudo.sh`); commit reusable project tools in `scripts/` or `shared/`.
- **Scratch files:** Put throwaway scripts, logs, and fixtures in `.scratch/<task>/` at
  the repository root; delete `.scratch/<task>/` once work is pushed.
- **Protected paths (never auto-merge):** `AGENTS.md`, `.github/`, `scripts/check.sh`,
  `shared/hub-merge-gate.sh`, `shared/harness-lint.sh`, `third-party-skills/sources.tsv`,
  and `.claude-plugin/`.

## Rules and what enforces them

| Rule | Enforced by |
|---|---|
| Skills stay model- and harness-agnostic (no vendor model or tool names outside the adapter layer) | `shared/harness-lint.sh` (via `./scripts/check.sh`) |
| Valid portable frontmatter, manual-only disclosure, description budgets, offline links, and doc parity | `scripts/validate_repo.py` (via `./scripts/check.sh`) |
| Shell syntax, portability (`mawk`/`gawk`), symlink refusal, formula safety, and hub-merge gate invariants | `tests/test_scripts.py` + `shellcheck` (via `./scripts/check.sh` and `.github/workflows/ci.yml`) |
| Valid Claude Code plugin/marketplace manifests | `claude plugin validate` (when `claude` is installed) + `scripts/validate_repo.py` |
| No committed secrets or credentials | `gitleaks` (via `./scripts/check.sh` and CI) |
| Behavioral trigger routing and coding-skill effectiveness | `evals/run.py` (run manually or before releases) |
