# Harness map

Every skill in this repository names a job, a model tier, and an effort level without
naming a vendor or harness. Use this table to map those roles to the harness you run in.
Your own tool list comes first: a native tool for the job always beats a row here.

## Tools

| Job | Examples across harnesses | Fallback when unavailable |
|---|---|---|
| Spawn a subagent | Claude Code: `Agent` (`subagent_type: "general-purpose"`); Antigravity: `invoke_subagent`; Codex / Gemini CLI: native subagent tool | Run each role sequentially yourself. Write each role's output to a file in `.scratch/<task>/` before starting the next, and note that the roles shared one context. |
| List and link subagents or sessions | Antigravity: `manage_subagents` + `conversation://<conversation-id>` markdown links; Claude Code / Codex / Gemini CLI: native session or subagent list + session ID and worktree | `git worktree list` + branch names; omit agent links when no subagent or parallel session is in use. |
| Choose a subagent's model | The `model` parameter on the subagent tool | Same model in a fresh context. State in the report that opinions came from one model. |
| Set reasoning effort | The `effort` parameter on the subagent tool (`highest`, `high`, `default`, `low`) | Omit the parameter and use the harness default. |
| Give a writer its own checkout | Native worktree isolation on the subagent tool, or `git worktree add <path> -b <branch>` before spawning | `git worktree add <path> -b <branch>` before starting the worker. |
| Spawn a named agent (`comment-sicko`) | Named agent tool if the harness registers `desk:comment-sicko`; otherwise a general subagent briefed with `references/comment-sicko.md` | Follow `references/comment-sicko.md` directly. |
| Keep a task / todo list | The session's todo or step-tracking tool | Keep the list in your reply and update it at each phase. |
| Schedule, list, or cancel a check-in timer | Antigravity: `schedule` (one-shot `DurationSeconds` with `TimerCondition: "any"`, or `CronExpression`), listed and cancelled via `manage_task` (`list` / `kill`); Claude Code: `CronCreate` / `CronList` / `CronDelete` (or `/loop`) | Never spin in a shell `sleep` loop; print the status table and hand back so the operator can re-run once background work finishes. |
| Run another skill | The harness's skill loader or slash command (note: manual-only skills may be refused by automated loaders) | Read `../<name>/SKILL.md` directly and follow it. That works everywhere. |
| List MCP tools | All MCP tools exposed in the session's tool list (loading deferred tools first if the harness uses deferred discovery) | Skip the unavailable evidence source and record the gap. |
| Review or simplify a diff | The harness's built-in review or simplify command when available (`codex review`, `/code-review`, `/simplify`) | Review `git diff <base>...` yourself against the skill's rules. |
| Pick up an edited skill | Plugin reload command if loaded as a plugin, else reinstall (`./install.sh`) and start a new session | Start a new session. |

## Model tiers

| Tier | Capability role | Typical mapping |
|---|---|---|
| `strong` | Cross-cutting architecture, hard debugging, synthesis, judgment, prose | The harness's most capable frontier reasoning model |
| `independent strong` | Second opinion in competing design sketches or adversarial review | A strong model from a different model family or generation than the primary `strong` model |
| `fast` | Exploration, routine coding, verification, parallel source reading | The harness's fast everyday coding model |
| `cheap` | Wide mechanical slices, log scanning, high-volume triage | The harness's smallest low-latency model |

A harness configured with only one model runs every role on it. Steps that ask for a
different model still run in a fresh context, and the report states that both opinions
came from one model.

## Effort tiers

| Tier | When to use |
|---|---|
| `highest` | Design synthesis, reflection synthesis, contested architecture |
| `high` | Adversarial review, competing design runners, non-trivial implementation |
| `default` | Routine code, exploration, verification |
| `low` | Mechanical fan-out slices |

## Files and folders

| Role | Default (harness-agnostic) | Harness-specific notes |
|---|---|---|
| Project instruction file | `AGENTS.md` | Edit whichever instruction file the project already has (`AGENTS.md`, `CLAUDE.md`, `GEMINI.md`). Never duplicate rules across two files; link or import if a project needs two names. |
| Project-local skills | `.agents/skills/<name>/` | Reuse the project's existing skill folder if it already has one. Where multiple harnesses share a repo, keep real folders in `.agents/skills/` and symlink `.claude/skills/<name>` to them (Codex skips symlinked skill folders). |
| Operator scripts | `.operator/YYYY-MM-DD-<slug>.sh` at the main repo root | Matches `shared/working-rules.md`; gitignored local audit log for multi-step or privileged operator actions (`-sudo.sh` split). |
| Scratch files | `.scratch/<task>/` at the project root | Matches `shared/working-rules.md`; use instead of `/tmp` or a harness scratchpad. |
| Session transcripts | Harness-native session log, if readable locally | Claude Code: `~/.claude/projects/<slug>/<uuid>.jsonl`; Codex: `~/.codex/sessions/`; Antigravity: brain logs; Gemini CLI: session files. If no local log is readable, check the current conversation context and report the check as partial. |
