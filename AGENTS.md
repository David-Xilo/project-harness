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
  its own line in every PR body. Marking a PR ready triggers one read-only review from the
  other model (via [cross-review.yml](.github/workflows/cross-review.yml) or the local
  [watch.py](shared/cross-review/watch.py) daemon) and labels it `cross-reviewed` (or
  `cross-review-failed`). When `watch.py` watches the repository, it also runs one
  automated author-model remediation pass in a detached worktree that fixes or answers
  each finding, runs `./scripts/check.sh`, resolves addressed threads (`resolve-threads`),
  and applies `cross-remediated` (or `cross-remediation-failed` on blockers), so author
  streams stop once the ready PR is opened. When `watch.py` is not active on the
  repository, wait for `cross-reviewed`, run `python3 -I scripts/crossreview.py remediate-pr <PR>`
  (or answer findings manually and run `python3 -I scripts/crossreview.py resolve-threads <PR>`),
  and stop for the operator to merge. Only the repository owner removes stop labels
  (`cross-reviewed`, `cross-review-failed`, `cross-remediated`, `cross-remediation-failed`).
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
| Cross-model PR review routing, Stage 2 author remediation, untrusted-comment RCE filtering, scheduler fairness, and template parity | `tests/test_crossreview.py` + `shared/cross-review/setup.sh . --check` (via `./scripts/check.sh`) |
| Valid Claude Code plugin/marketplace manifests | `claude plugin validate` (when `claude` is installed) + `scripts/validate_repo.py` |
| No committed secrets or credentials | `gitleaks` (via `./scripts/check.sh` and CI) |
| Behavioral trigger routing and coding-skill effectiveness | `evals/run.py` (run manually or before releases) |
