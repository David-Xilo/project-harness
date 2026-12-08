# Evaluation & Red-Team Suite (`evals/`)

Harness- and model-agnostic evaluation suite for `project-harness`. Uses Python standard
library only (zero third-party dependencies) and plain runner-neutral fixtures so cases
run identically on the two supported harnesses, Claude Code (`claude`) and Antigravity
(`agy`), or on an offline `mock` adapter. A harness added to `shared/harnesses.sh` gets an
adapter in `adapters.py` and a `triggers` run before it counts as supported.

## Suites

1. **Fixture & deterministic security red-team (zero network, runs in CI):**
   ```sh
   python3 evals/run.py verify-fixtures
   python3 evals/run.py redteam
   ```
2. **Trigger-routing matrix (`triggers.jsonl`, 46 cases across all skills + traps + collisions):**
   ```sh
   python3 evals/run.py triggers --harness claude
   python3 evals/run.py triggers --harness agy
   ```
   Measures exact-match accuracy, Precision, Recall, F1, and manual-only false-autoload rate.
   Skill descriptions are loaded live from every `SKILL.md` on disk so the eval always tests
   the current tree.
3. **Paired A/B behavioral ablation (`tasks/`, 4 frozen repo fixtures with deterministic oracles):**
   ```sh
   python3 evals/run.py ablation --harness claude --arms vanilla,minimal,full --trials 3
   python3 evals/run.py ablation --harness agy --arms vanilla,full --trials 3 --docker python:3.12-slim
   ```
   Compares `vanilla` (no skills), `minimal` (`shared/working-rules.md`), and `full` (relevant
   `desk` / `account-skills` loaded) on isolated temp copies of each task repo, graded by
   deterministic `verify.sh` / `verify.py` oracles with paired bootstrap confidence intervals
   and wall-clock / token reporting.

## Output

Reports are written to `.scratch/evals/<suite>-<harness>-<timestamp>.{jsonl,md}` (never
committed to git).
