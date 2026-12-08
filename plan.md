# Plan

Open steps that follow from the objective in [AGENTS.md](AGENTS.md#objective). Delete a
step in the commit that finishes it.

| ID | Step | Needs |
|---|---|---|
| H2 | **Support only Claude Code and Antigravity.** Drop Codex, Gemini CLI and the generic targets from the default install, the evals adapters and the README table. Keep `--to <folder>` and `shared/harnesses.sh`, so adding a harness back is one line plus an eval run. | — |
| H3 | **Grow `/analyze-workflow` into the improvement skill.** Measure the bottlenecks in session history and list the skills unused for 90 days; read the skills and conventions that touch each bottleneck; research on the web how others handle it; write a ranked report, each change tied to the bottleneck it removes; apply only the changes the operator picks, by pull request. A `research` mode starts at the research step with no bottleneck input, for an open-ended look at better ways to work. | — |
| H4 | **First review under the new rules.** Run the 90-day unused list and decide, for each skill on it, adapt the way of working or remove it. | H3 |
