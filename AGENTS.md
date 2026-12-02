# project-harness

Model- and harness-agnostic engineering skills, operator workflows, and deterministic
guard scripts for coding agents.

## Operator contract

- **Base branch:** `development`. `main` moves only at tagged releases.
- **Check command:** `./scripts/check.sh`
- **Git rules:** Branch from `development`, open pull requests against `development`, and
  write commit subjects as `<area>: <what changed>` in short plain sentences. Never
  force-push, rewrite published history, or push directly to `main`.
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
| Shell syntax, portability (`mawk`/`gawk`/macOS Bash 3.2), symlink refusal, formula safety, and hub-merge gate invariants | `tests/test_scripts.py` + `shellcheck` (via `./scripts/check.sh` and `.github/workflows/ci.yml`) |
| Valid Claude Code plugin/marketplace manifests | `claude plugin validate` (when `claude` is installed) + `scripts/validate_repo.py` |
| No committed secrets or credentials | `gitleaks` (via `./scripts/check.sh` and CI) |
| Behavioral trigger routing and coding-skill effectiveness | `evals/run.py` (run manually or before releases) |
