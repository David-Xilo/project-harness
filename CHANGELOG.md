# Changelog

Each release is a milestone or a patch between milestones; its tag notes list what it
brings.

## Unreleased (v1.2.0)

`desk` moves to `1.2.0` (19 skills; `tdd` and unused skills retired), skill load modes
and parallelism caps are tuned from 90-day session telemetry, and cross-model PR review is
added as a reusable setup package.

- Closed the `/kickoff` hub wake-up gap across waves: kept workers fire-and-forget on PR
  open, added harness-native check-in timer mapping to
  `desk/skills/rigor/references/harness.md` (`schedule` + `manage_task` / `CronCreate` +
  `CronList` + `CronDelete`), and taught `/kickoff` to arm and deduplicate one 2–3 minute
  check-in timer whenever queued DAG refill or wave-end cleanup waits on PRs in background
  `cross-review` Stages 1–4 — checking local `cross-review-status --json` before calling
  GitHub, measuring stalls by repo-queue/daemon inactivity rather than per-PR `queued*`
  wait time, refilling newly unblocked units on merge, seeding and periodically `gh`-sweeping
  a passive watch list of escalated/held/stalled/non-auto-merging blockers while the hub
  stays active, classifying every session PR before hand-back, and listing and cancelling
  active timers cleanly when the DAG drains, hands back (with an explicit re-run `/kickoff`
  step when relayed blockers remain), compacts, or stops.
- Removed the default 3-open-PR cap and retired `/kickoff`'s in-session `Hub merge` in
  favor of background `cross-review` Stage-4 auto-merge: `/kickoff` now prefers parallel
  worktree subagents launched in one turn, vets the in-scope DAG once and auto-refills
  newly unblocked disjoint units as PRs land, switches workers to fire-and-forget on ready
  PR open with `Plan-row: <ID>` so concurrent PRs avoid `plan.md` merge conflicts (pruned
  in one wave-end batch, with `hold-merge` on submodule root PRs), and aligns
  `/decisions`, `shared/working-rules.md`, `AGENTS.md`, and `shared/bootstrap-project.sh`.
  `shared/hub-merge-gate.sh` adds `hold-merge` rejection, removes the hardcoded 400-line
  default cap (`--max-lines` now defaults to `0`/unlimited with optional per-repo caps),
  adds `--allow-base-drift` (verifying common ancestry and a conflict-free
  `git merge-tree` against `origin/<base>`), and hardens large-PR checks (always fetching
  paginated REST `pulls/<n>/files` in live mode past the 100-file `gh pr view` cap and to
  catch renames via `previous_filename`, `changedFiles` completeness, fork-PR and
  missing-state rejection, safe integer parsing, and expanded protected paths including
  `.claude-plugin/` and `third-party-skills/sources.tsv`).
- Removed unused `desk:reflect` skill (0 real uses in 90-day review; covered by
  `/analyze-workflow`, native auto-memory, and `encode-lessons-in-structure`), adapted
  `handoff`, `desk:maintain-verification-skill`, `desk:how`, and `desk:why` into existing
  workflows, and completed `plan.md` step `H4`.
- Removed unused `desk:recall` skill (0 real uses in 90-day review; covered by native
  session resume, memory, and `/decisions`).
- Removed unused `desk:figure-it-out` skill (0 real uses in 90-day review; covered by
  `desk:rigor`'s Multi-phase plan playbook paired with `desk:show-me-your-work`).
- Removed unused `desk:arena` skill (0 real uses in 90-day review) and inlined its
  two-runner sketch and judge step directly into `desk:architect`.
- Removed unused `desk:swarm` skill (0 real uses in 90-day review; superseded by native
  harness fan-out and `/kickoff`).
- CI drops the macOS job. The operator's machines run Linux, the job never gated a merge,
  and on 2026-12-08 five of its last sixteen runs were cancelled after 15 minutes with no
  macOS runner. The Linux `mawk` and `gawk` jobs still run `./scripts/check.sh`.
- `/analyze-workflow` is the improvement skill the quarterly and model-switch review runs:
  it measures the three biggest bottlenecks and lists the skills unused for 90 days
  (its `scripts/skill_usage.py`, with a warning when Claude Code keeps less history than
  that), reads the skills and rules behind each, researches how others solve them, ranks
  changes, and applies only the ones the operator picks, by pull request. `research`
  starts at the research step for an open look at better ways to work. It no longer reads
  Codex transcripts.
- CI runs again. Every run since `ci.yml` came back on 2026-12-02 had ended in
  `startup_failure`, because the repository allows only GitHub-owned actions pinned to a
  full commit SHA. `ci.yml` now pins `actions/checkout` and `actions/cache` by SHA, and the
  secret scan builds gitleaks `v8.30.1` with `go install` instead of using
  `gitleaks/gitleaks-action`. The first real runs found that the cross-review Stage-3
  base merge failed on a host with no git identity: `git merge --no-commit` now gets the
  same fallback identity as the commit that completes it, and on macOS a watcher config
  under `/etc` (a link to `/private/etc`) now gets the system work dir as on Linux.
- `README.md` and `AGENTS.md` state the repository's objective: the operator's way of
  working with agents and the skills they run, for their own projects, in Claude Code and
  Antigravity. `AGENTS.md` adds when a skill stays or goes (two tests, 90 days unused,
  review at each model switch and quarterly) and what stays out (anything that runs on
  its own). `plan.md` lists the steps that follow, starting with moving cross-review to
  its own repository.
- Cross-review moved to its own private repository, `David-Xilo/cross-review`, with its
  daemon, Lean spec, setup, branch-protection script and tests; `scripts/crossreview.py`
  and the parity, setup-render and Lean steps in `scripts/check.sh` and CI are gone.
  `bootstrap-project.sh` runs `$CROSS_REVIEW_HOME/setup.sh <repo> --base <branch>` (default:
  the `cross-review` folder beside the harness checkout) when it exists and otherwise says
  it skipped cross-review; its reviewer, runner, prompt, label and `--verify-github`
  options now belong to the service's `setup.sh`. The rules and skills name
  `cross-review-resolve <PR>`, with an `Off-diff-ack: <summary>` PR comment as the
  fallback.
- `install.sh`, `third-party-skills/sync.sh` and the evals support only Claude Code and
  Antigravity. `shared/harnesses.sh` drops `codex`, `gemini` (Gemini CLI) and `agents`
  (`~/.agents/skills`) and now lists each harness on one line; `--to <folder>` still
  installs anywhere. `install.sh --link` no longer copies for Codex, and `evals/run.py`
  drops its `gemini` and `codex` adapters (`claude`, `agy` and `mock` remain).
- Added `shared/cross-review/` (`crossreview.py`, `cross-review.yml.tmpl`, `setup.sh`,
  `README.md`): one command installs automated cross-model PR reviews (one read-only
  review round per ready PR, never re-triggered on push, `cross-reviewed` /
  `cross-review-failed` stop labels, inline diff comments with safe fallback, and
  `resolve-threads` refusing unanswered threads) into any GitHub repository, dogfooded in
  `project-harness` itself and covered by `tests/test_crossreview.py`.
- Extended `shared/cross-review/` (`watch.py`, `crossreview.py`, `state.py`, `hub-merge-gate.sh`,
  `/desk:address-review`, and the Lean 4 `CrossReviewSpec` formal model) with a bounded
  Stage-3 unblock pass (`cross-unblocked` / `cross-unblock-failed`, `potential <= 3`) that
  automatically resolves merge conflicts (`git merge`, never force-pushing), merges required
  behind-base branches cleanly without invoking an LLM (falling back to the author model on
  semantic test failures), and fixes failing trusted GitHub Actions / CodeQL checks on
  non-protected PRs while always escalating protected paths to the operator.
- Retired `desk:tdd` (behavioral test discipline remains under
  `desk:principles/references/test-behavior-not-implementation.md`).
- Load-mode tuning: `desk:architect`, `desk:rigor`, `desk:benchmark-checklist`, and
  `desk:sharpen` auto-load when the agent judges a task warrants them; `desk:sharpen` is
  now composed into `desk:rigor`, `desk:architect`, `desk:figure-it-out`, and the
  Multi-phase plan playbook for broad or ambiguous asks.
- `/kickoff` removes its hardcoded default stream cap (respecting any limit a project's
  `AGENTS.md` declares), pauses new waves when **3 or more open PRs** wait on the operator
  (overridable in `AGENTS.md`), inspects `Locks:` lines in open PR bodies, and requires
  `Author-model: <family>` + no commit attribution trailers (`shared/working-rules.md`,
  `/refactor`, and `desk:rigor` aligned).
- `install.sh` ends by saying that a session reads its skills when it starts, and the README
  says the account skills show up in desktop Code sessions started after the install, not
  in Cowork.
- `kickoff` and `refactor` are no longer manual-only (`disable-model-invocation`): in a
  claude.ai project thread the operator's `/kickoff` arrives as a message, and the agent
  could not load a manual-only skill. Their descriptions still say they run only when asked
  for by name.
- `.claude/skills/` now links every desk and account skill, so a cloud thread in a project
  that includes this repository loads all of them under bare names. `scripts/validate_repo.py`
  fails when a desk or account skill has no link.
- The 13 manual-only desk skills (`address-review`, `arena`, `code-cleanup`,
  `create-verification-skill`, `cross-review`, `figure-it-out`, `interrogate`,
  `maintain-verification-skill`, `recall`, `reflect`, `swarm`, `technical-writing`, `why`)
  drop `disable-model-invocation`, so they run in project threads too; their descriptions
  still say they run only when asked for by name. `scripts/validate_repo.py` fails when a
  desk or account skill sets the key, and the trigger evals count a skill as manual-only
  when its description says so.
- Cloud sessions and claude.ai project threads now get the skills that need only the
  conversation: `.claude/skills/` links `sharpen`, `unslop`, `principles` and `handoff` to
  their folders and holds pinned copies of `grill-me`, `grilling` and
  `writing-for-agents` (MIT, license beside them). `grilling` is back in `sources.tsv`,
  because the pinned `grill-me` only loads it; run `./sync.sh --install` once to restore
  it on machines that pruned it. `scripts/validate_repo.py` fails when a copy falls
  behind its pin or an entry is not a link to a desk or account skill.
- Pruned `diagnosing-bugs`, `prototype`, `handoff`, `security-audit`, `grilling`,
  `wizard`, and global `socratic-tutor` from `third-party-skills/sources.tsv` (zero/near-zero
  uses or redundant with built-in/repo-local skills), keeping `grill-me` and
  `writing-for-agents`, and added `--prune` to `third-party-skills/sync.sh` to uninstall
  removed marker-tagged skills on existing machines.
- Added `/handoff` (`account-skills/handoff/SKILL.md`), `shared/worktree-clean.sh` (read-only
  audit and safe merged-worktree cleanup), Antigravity transcript support in
  `/analyze-workflow`, and 2-compaction handoff and worktree hygiene updates in `/kickoff`,
  `guard-the-context-window`, and `pause-safely`.

## v1.1.0 (2026-12-02)

The desk plugin drops from 31 skills to 23, and only 9 of them load on their own. The
version moves to 1.1.0 so `claude plugin update desk@project-harness` picks the change up.

- Every skill is model- and harness-agnostic: skill prose uses capability tiers (`strong`,
  `independent strong`, `fast`, `cheap`), effort levels, and generic jobs rather than
  vendor model names or harness-specific tools. `desk/skills/rigor/references/harness.md`
  and `shared/harnesses.sh` hold all harness mappings in one adapter layer. Skills no
  longer use `$ARGUMENTS` or `${CLAUDE_SKILL_DIR}`, align scratch files to `.scratch/<task>/`,
  and disclose manual-only invocation in their description for harnesses that ignore
  `disable-model-invocation`.
- `install.sh` replaces `account-skills/build.sh`: it installs the account skills, and
  the desk skills on request, into the skill folders of Claude Code, Antigravity, Codex
  and Gemini CLI, by copy or symlink, stays compatible with macOS Bash 3.2, and replaces
  only what it installed (marked with `.project-harness`).
- `third-party-skills/sync.sh` installs across the same multi-harness folders, rejects
  symlinks in upstream skill folders, keys its clone cache by owner+repo to prevent
  basename collisions, requires 40-char hex SHAs and safe relative paths in `sources.tsv`,
  protects unmanaged skill directories unless `--force` is passed, and closes the
  `--diff` → `--accept` TOCTOU window.
- `shared/doc-budget.sh` strips fenced code blocks before matching with `grep -nE`
  (fixing `gawk` `-v` backslash corruption while preserving line numbers) and fails loudly
  on invalid `--done` regexes.
- `desk/skills/show-me-your-work/scripts/log.sh` serializes header initialization and
  appends with `flock` when available and neutralizes leading-whitespace and `|`
  spreadsheet formula prefixes.
- `shared/hub-merge-gate.sh` provides a deterministic pre-merge security gate wired into
  `/kickoff`'s Hub merge: it rejects drafts, wrong base branches, oversized diffs,
  operator-pending markers, dirty or behind worktrees, and any PR touching protected
  control or check files (`AGENTS.md`, `CLAUDE.md`, `.github/`, build manifests, check
  scripts) before running unattended checks or `gh pr merge`.
- `shared/harness-lint.sh` enforces model- and harness-agnosticism across all skills,
  agents, and scripts outside the adapter layer.
- Added repo-root `AGENTS.md`, `scripts/check.sh`, `scripts/validate_repo.py`,
  `tests/test_scripts.py` (14 unit and adversarial regression tests), `.github/workflows/ci.yml`
  (Ubuntu `mawk`/`gawk`, macOS Bash 3.2, and `gitleaks`), and the stdlib Python
  multi-harness evaluation and red-team suite in `evals/` (`evals/run.py`, 45 trigger
  cases, 4 frozen ablation tasks with bidirectional deterministic oracles, and 10
  deterministic red-team checks).
- `/kickoff` finds each repository's base branch (the branch the git rule names, or a
  long-lived branch ahead of `origin/HEAD`), starts streams via session launcher, parallel
  subagents in isolated worktrees, or printed briefs, and gates low-risk PRs through
  `shared/hub-merge-gate.sh` before running checks and cross-model review.
- `/refactor` disambiguates itself from ad-hoc `/desk:code-cleanup`, reviews its diff
  with the harness's review command or by reading it, and no longer loads on "simplify"
  or "clean up".
- `/analyze-workflow` supports local JSONL session transcripts across harnesses (Claude
  Code, Codex, or another path named by the operator).
- `desk:teach` is now teach mode inside `desk:how` ("teach me this").
- `desk:in-your-own-words` is now the first step of `desk:sharpen`.
- `desk:ketchup` is now `desk:recall this chat`.
- `desk:correct` is now `desk:reflect correct`.
- `desk:adopt` is retired: its one-off migration is done.
- `kickoff`, `refactor` and `workflow-review` leave the plugin. Their source moves to
  `account-skills/`, and the account copies (`/kickoff`, `/refactor`,
  `/workflow-review`) are the ones that load.
- `interrogate`, `rigor`, `code-cleanup`, `why`, `recall`, `technical-writing` and
  `benchmark-checklist` are manual-only (`disable-model-invocation: true`). Skills that
  call a manual-only skill now read its SKILL.md and follow it, because the Skill tool
  refuses it.
- `desk:interrogate` picks the most likely intent and says so, instead of asking, and its
  reviewers flag only gaps that affect correctness or the stated requirements.
- `desk:code-cleanup` simplifies with the built-in `/simplify` instead of the `rigor`
  Refactoring playbook.
- `architect` and `interrogate` set `effort: high`.
- `account-skills/` is the single source for all five account skills: `decisions` and
  `next` join `kickoff`, `refactor` and `workflow-review`. Their frontmatter matches the
  account copies (`name` and `description` only). `/decisions` reads each plan's waiting
  list and Needs columns instead of the deleted operator and sessions files, writes
  `board/rows.json`, and leaves `kick-` rows alone. `/next`
  owns only `ready-` rows and reads only "Ready for Claude" where a plan has it.
  `workflow-review` keeps the account copy's text with the analyzer path in
  `account-skills/`.
- The account skills are rebuilt as four single files: `kickoff`, `decisions`, `refactor`
  and `analyze-workflow` (the old `workflow-review`). `next` is retired; `/kickoff` finds
  what is ready. The shared `projects.py`, the operator-contract and operator-folder
  references, the refactor playbook and stack tools, `hotspots.py`, `cc_review.py`, the
  `.operator/` folder and the upload zips are gone. Each skill runs from a project's root
  and reads its `AGENTS.md` for where the plan, the waiting items, the decisions, the
  check and the git rules live; the plan rows, git and the desktop session list are the
  only state. `/kickoff` starts streams as desktop sessions and stays up as the hub;
  `/analyze-workflow` writes a throwaway parser per run instead of carrying one.
- The account skills are self-contained and name nothing in this repository: each upload
  carries its own scripts and references, built by `account-skills/build.sh`.
- `refactor` and `kickoff` no longer call desk skills: `refactor` carries what it used from
  them in its own `references/playbook.md`, and `kickoff` describes its read-only fan-out
  itself.
- The account skills link nothing outside this machine. The Operator Board, its sync and
  comment relay, and the claude.ai project-thread mode are gone; open items live in
  `operator/waiting.md`, and `/decisions apply` records answers the operator gives in chat.
- `shared/working-rules.md` gains a Docs section: done means deleted, a session edits only
  its own row in a shared file, nothing a command can print is written by hand, and a
  research note needs a decision that depends on it. `shared/doc-budget.sh` fails when a
  plan file is over its size budget or still holds finished rows; a project copies it and
  calls it from its check command.
- `shared/working-rules.md` gains a Scratch files section: a file a session writes is
  committed, or it goes in `.scratch/<task>/` at the project's root. The folder ignores
  itself, so no repository needs a `.gitignore` change, and the operator may empty it at
  any time.
- The skills name no path on this machine. They find projects at or under the folder they
  run from, and keep their files in each project's `.operator/` (created on first use,
  excluded through `.git/info/exclude`); `projects.py` and `cc_review.py` default to the
  current folder.
- `third-party-skills/` pins nine skills from other authors to a reviewed commit each.
  `sync.sh` checks the installed copies against the pins, shows the upstream diff, and
  moves a pin and installs the update on `--accept`. It holds no skill text.

- The account skills and `shared/working-rules.md` name no person and no project: they
  say "the operator" for the person the session works for. `account-skills/build.sh` no
  longer removes the retired `next` and `workflow-review` from `~/.claude/skills/`, where
  the names could belong to someone else's skills.

## v1.0.0 (installed, not tagged)

The repository is now one Claude Code plugin, `desk`, and nothing else. The harness is
gone: the session-reset and workspace mods, the git-guard and typecheck hooks, the git
rules, `/session`, `/new-project`, `/operator-steps`, the ops board, the sp-* and publish
scripts, and the workspace and module templates. v0.2.0 is the last release with them.

- The plugin sits at `desk/`, and the marketplace manifest at the repository root.
- `desk:rigor` and `desk:code-cleanup` join the plugin, without the commit previews,
  sessions and autopilot steps.
- The skills that pointed at a missing `desk:desk` skill now point at `desk:rigor`.
- `desk:adopt` no longer needs `sp-claude-desktop` to run first.
- `automate-me` is dropped.
- `desk:kickoff` reads one project's plan, asks one round of questions, and starts the
  ready work in parallel: project threads through the coordinator, or `claude --bg -w`
  sessions on the desktop, each with a brief in `kickoff/<project>-<date>/` and a
  `kick-*` row on the Operator Board.
- `desk:refactor <project> [<module>]` runs a behaviour-preserving refactor of one module:
  hotspots and change coupling from git history (`scripts/hotspots.py`), per-stack survey
  tools (`references/stack-tools.md`: Go, Python/uv, Rust, TypeScript/Astro, Lean 4),
  pins, subtraction, boundary fixes, hotspot simplification, then guards in the gate with
  a ratchet. With a project alone it surveys every module and writes the top three into
  their plans.

## v0.2.0 (2026-10-14)

- `/autopilot [<step>] [--max N]` in a session: the session-reset mod approves its
  reviewed `git add` and `git commit` previews itself (every finding fixed, or kept with
  its reason), until the commit whose preview says `Step done: <step>`, the session's
  `reached` checkpoint row or N commits (100 by default). A question, any other command or
  a failure stops it for the operator; nothing is pushed. `/autopilot off` ends it, and
  the band shows the count and the target.
- The ops band reads a session's tracks from its ID, Track and Code cells only, so the
  bold labels of its work cell ("**CP3:**") are no longer taken for tracks.
- Every commit is reviewed first: a preview that commits carries a `Review:` line, and
  session-reset holds an approve of one without it. Each step ends with a cleanup of the
  session's own docs, including its tracks' queue cells in the root plan.
- session-reset takes any preview, whatever its title, and the operator's approve lets
  any git or gh write that is not forbidden run in that turn; a commit the preview did
  not show needs its `Review:` line. It restarts the session only after a commit, so a
  checkpoint's switches and tags keep it.
- The ops board shows each session: its state (reached, ready, blocked, idle), next step,
  how much is ready, what blocks it, its checkpoint row and its autopilot, in `opsboard`,
  `--md`, `--tsv` and the `/ops` pane.
- `/balance-sessions` sizes the sessions to the workload: how many to run for the next
  stretch and which on `/autopilot`, with a review of the decisions. Its drift check
  stays as a fallback and names the session that skipped its cleanup.

## v0.1.1 (2026-10-12)

- Developed in the open: this repository is now the development home. `development` is
  the working branch, `main` the latest release, and the plan is public.
- `publish-check [--snapshot] [<repo>]`: the local gates a repository passes before it
  goes public, one line each.
- `gh-harden <owner/repo> [--apply]`: reads, and sets, the GitHub settings of a public
  repository; the rulesets ship in `tooling/publish/rulesets/`.
- `tooling/publish/templates/`: the public files, a gitleaks workflow and Dependabot for
  any repository going public; `tooling/install --hook <repo>…` links the pre-push hook
  into it.
- `/go-public <repo>` plans a public release, in place or as a snapshot: the steps P1–P6
  with their gates, the records and the operator tasks. The `publish` skill works them,
  for a workspace module or a standalone repository.
- The workspace templates, WORKFLOW.md and SETUP.md follow the new publishing model.
  `PUBLISHED_DIR` and the `<repo>-oss` names are gone; an old `PUBLISHED_DIR` line in the
  config is ignored.
- session-reset: a note with an apostrophe in a preview's command block no longer hides
  the commands after it, so their approve runs them.
- Renamed `project-harness` (from `project-template`). `sp-claude-init` writes
  `.claude/project-harness.lock` and moves a root's `project-template.lock` on its next
  run; the `sp-*` commands and the `super-project` folders keep their names.

## v0.1.0 (2026-10-11)

- Document templates for a super project (`workspace/`) and its modules (`module/`).
- `/new-project` and `sp-new`: set up a project from one `project.toml`.
- Git rules: a "Ready to commit" preview, then the operator's approve. The session-reset
  mod enforces them and restarts the session after a commit.
- The workspace mod: a write guard per session, the runtime rule from
  `.claude/workspace.json`, and the ops band.
- The git-guard and typecheck hooks, `/session` and `/operator-steps`, the project skills.
- `opsboard`, `sp-claude-init`, `sp-update`, `sp-config`, the session sweep, `commit-all`
  and `push-all`.
- `tooling/install`, and `leak-check` with its pre-push hook.
