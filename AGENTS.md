# project-harness

Model- and harness-agnostic engineering skills, operator workflows, and deterministic
guard scripts for coding agents.

## Operator contract

- **Base branch:** `development`. `main` moves only at tagged releases.
- **Check command:** `./scripts/check.sh`
- **Parallelism & queue caps:** No fixed cap on parallel subagent streams with disjoint
  paths; pause new streams when **3** or more open PRs wait on the operator. List written
  paths on a `Locks:` line in each PR body.
- **Git & PR rules:** Branch from `development`, open pull requests against `development`,
  and write commit subjects as `<area>: <what changed>` in short plain sentences with no
  `Co-Authored-By:` or session attribution trailers. Never force-push, rewrite published
  history, or push directly to `main`.
- **Cross-model PR review:** Include `Author-model: claude` or `Author-model: gemini` on
  its own line in every PR body. Marking a PR ready triggers one read-only checkout review
  from the paired model via the local [watch.py](shared/cross-review/watch.py) daemon
  (running [/desk:cross-review](desk/skills/cross-review/SKILL.md)) and labels it
  `cross-reviewed` (or `cross-review-failed`) only after verifying the review landed on
  GitHub. A `cross-reviewed` label with zero trusted posted reviews fails
  `cross-review/threads` and [hub-merge-gate.sh](shared/hub-merge-gate.sh). When zero
  findings and zero unresolved threads remain, `cross-review/threads` turns `success`
  immediately. When findings or blockers remain, optional bounded automation in
  [watch.py](shared/cross-review/watch.py) runs up to one Stage-2 review-remediation pass
  ([/desk:address-review](desk/skills/address-review/SKILL.md), applying `cross-remediated`
  / `cross-remediation-failed`) when no executable/CI/build/check protected path is modified
  and no finding or conflict targets any protected path (including `AGENTS.md` / `CLAUDE.md`),
  and up to one Stage-3 post-review unblock pass for merge conflicts, required behind-base
  merges (`git merge`, never force-push), and failing trusted CI/CodeQL checks (applying
  `cross-unblocked` / `cross-unblock-failed`) on non-protected PRs, while escalating
  executable protected diffs, protected-path findings/conflicts, protected Stage-3 diffs,
  and markerless binary or delete/modify conflicts directly to the operator without invoking
  an LLM or pushing.
  Alternatively, a manual checkout fixes/answers each finding, runs
  `cross-review-resolve <PR>` (or `python3 -I scripts/crossreview.py resolve-threads <PR>`,
  adding `--ack-off-diff "<summary>"` when off-diff findings were posted — or post a PR
  comment with `Off-diff-ack: <summary>` on its own line when no local script is installed),
  and stops for the operator to merge. Only the repository owner removes stop labels
  (`cross-reviewed`, `cross-review-failed`, `cross-remediated`, `cross-remediation-failed`,
  `cross-unblocked`, `cross-unblock-failed`).
- **Operator scripts:** Put multi-command, setup, or `sudo` steps for the operator in
  gitignored `.operator/YYYY-MM-DD-<slug>.sh` at the main checkout root (splitting root
  commands into `-sudo.sh`); commit reusable project tools in `scripts/` or `shared/`.
- **Scratch files:** Put throwaway scripts, logs, and fixtures in `.scratch/<task>/` at
  the repository root; delete `.scratch/<task>/` once work is pushed.
- **Protected paths (never auto-merge):** `AGENTS.md`, `.github/`, `scripts/check.sh`,
  `scripts/crossreview.py`, `shared/cross-review/`, `shared/hub-merge-gate.sh`,
  `shared/harness-lint.sh`, `third-party-skills/sources.tsv`, and `.claude-plugin/`.

## Rules and what enforces them

| Rule | Enforced by |
|---|---|
| Skills stay model- and harness-agnostic (no vendor model or tool names outside the adapter layer) | `shared/harness-lint.sh` (via `./scripts/check.sh`) |
| Valid portable frontmatter, manual-only disclosure, description budgets, offline links, and doc parity | `scripts/validate_repo.py` (via `./scripts/check.sh`) |
| Shell syntax, portability (`mawk`/`gawk`/macOS Bash 3.2), symlink refusal, formula safety, and hub-merge gate invariants | `tests/test_scripts.py` + `shellcheck` (via `./scripts/check.sh` and `.github/workflows/ci.yml`) |
| Cross-model PR review routing, read-only checkout safety, untrusted-comment filtering, Lean 4 formal protocol invariants, and template parity | `tests/test_crossreview.py` + `tests/test_formal_conformance.py` + `shared/cross-review/setup.sh` check (via `./scripts/check.sh`) |
| Valid Claude Code plugin/marketplace manifests | `claude plugin validate` (when `claude` is installed) + `scripts/validate_repo.py` |
| No committed secrets or credentials | `gitleaks` (via `./scripts/check.sh` and CI) |
| Behavioral trigger routing and coding-skill effectiveness | `evals/run.py` (run manually or before releases) |
