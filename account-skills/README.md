# Account skills

Five skills for any agent harness, one `SKILL.md` each (`analyze-workflow` adds one script).
Each runs from a project's root folder and reads that project's `AGENTS.md` to learn where its
plan, its items waiting on the operator (the person the session works for), its decision
log, its check command and its git rules live. They name no project and keep no files
between runs: the plan rows, git, `.operator/`, and the harness's list of running sessions
are the state.

| Skill | What it does |
|---|---|
| `/kickoff` | Reads the plan, vets the in-scope DAG in one round of questions, spawns ready disjoint units as parallel worktree subagents (falling back to sessions or printed briefs), auto-refills newly unblocked units as background `cross-review` Stage 4 lands PRs, and prunes merged `Plan-row:` rows in a wave-end batch. |
| `/decisions` | Summary table and grouped briefing of pending `.operator/` scripts and commands, open PRs, decisions with trade-offs, and manual steps (with subagent links); `apply` records answers in plans and marks finished scripts `.done.sh`. |
| `/refactor` | Surveys hotspots into plan rows, or refactors one module: pin, subtract, reshape, guard, PR with numbers. |
| `/analyze-workflow` | Measures the three biggest bottlenecks in local Claude Code and Antigravity session transcripts and the skills unused for 90 days, reads the skills and rules behind each, researches how others solve them, and ranks changes; applies only the ones the operator picks, by pull request. `research` skips measuring for an open look at better ways to work. |
| `/handoff` | Writes a compact, copy-pasteable 5-line state handoff from live git state before clearing or resetting a session to avoid marathon compactions. |

Install or update them all, from the root of your checkout:

```sh
cd <your checkout>
./install.sh
```

The script copies each skill into the skill folder of every harness found on this machine
(Claude Code, Antigravity, Codex, Gemini CLI); `--to <harness or folder>` picks one, and
`--link` symlinks instead of copying. It replaces only a skill it installed itself, so
pass `--force` once over copies the old `build.sh` made. Claude Code picks the change up
without a restart; start a new session in the others. The repository's
[README](../README.md#harnesses) has the rest.
