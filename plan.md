# Plan

Open steps that follow from the objective in [AGENTS.md](AGENTS.md#objective). Delete a
step in the commit that finishes it.

| ID | Step | Needs |
|---|---|---|
| H1 | **Move cross-review to its own repository**, the private `David-Xilo/cross-review`. It takes `shared/cross-review/` (daemon, state, Lean spec, deploy, setup, branch protection), `tests/test_crossreview.py`, `tests/test_formal_conformance.py`, the `TestEnforceBranchProtection` class from `tests/test_scripts.py`, its own copy of `shared/hub-merge-gate.sh` for the conformance test, and the watcher files in `local/`. Here: delete `scripts/crossreview.py` and the cross-review steps in `scripts/check.sh` and CI; keep `desk:cross-review`, `desk:address-review`, `hub-merge-gate.sh` and its tests in `tests/test_scripts.py`; `bootstrap-project.sh` drops its cross-review half and calls the service's setup when it is installed, and the cross-review cases in `TestBootstrapProject` change with it; `working-rules.md`, `/kickoff`, `/decisions`, `/refactor`, `desk:address-review` and this repository's `AGENTS.md` name the service's commands. Then point the running watcher at the new checkout. | — |
| H2 | **Support only Claude Code and Antigravity.** Drop Codex, Gemini CLI and the generic targets from the default install, the evals adapters and the README table. Keep `--to <folder>` and `shared/harnesses.sh`, so adding a harness back is one line plus an eval run. | — |
| H3 | **Grow `/analyze-workflow` into the improvement skill.** Measure the bottlenecks in session history and list the skills unused for 90 days; read the skills and conventions that touch each bottleneck; research on the web how others handle it; write a ranked report, each change tied to the bottleneck it removes; apply only the changes the operator picks, by pull request. A `research` mode starts at the research step with no bottleneck input, for an open-ended look at better ways to work. | — |
| H4 | **First review under the new rules.** Run the 90-day unused list and decide, for each skill on it, adapt the way of working or remove it. | H3 |
