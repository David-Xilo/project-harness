# Harness map

The desk skills name a job, then give its Claude Code value in parentheses. On Claude Code,
use that value and skip this file. On any other harness (Antigravity, Codex, Gemini CLI
and others), this file says what the job is there and what to do when the harness cannot
do it. Your own tool list comes first: a tool it has for the job beats a row here.

## Tools

| Job | In Claude Code | On another harness | When it has none |
|---|---|---|---|
| Spawn a subagent | the Agent tool, `subagent_type: "general-purpose"` | its subagent tool (`invoke_subagent` in Antigravity) | Do each role yourself, one after another. Write a role's output to a file before you start the next, and say the roles shared one context. |
| Choose a subagent's model | `model` on the Agent call | the model setting of its subagent tool | Same model, fresh context. Say the opinions are not independent. |
| Set reasoning effort | `effort` on the Agent call | its effort setting | Leave it out. |
| Give a writer its own checkout | `isolation: "worktree"` on the Agent call | `git worktree add <path> -b <branch>` yourself, then pass the path | The same `git worktree add`. |
| Spawn a named agent (`desk:comment-sicko`) | `subagent_type: "desk:comment-sicko"` | a general subagent whose brief is the agent's file | Follow the agent's file yourself. |
| Keep a todo list | the todo or task tool the session has | its todo tool | Keep the list in your reply and update it at each phase. |
| Run another skill | the Skill tool; it refuses a manual-only skill | its skill tool or slash command | Read `../<name>/SKILL.md` and follow it. That works everywhere. |
| List MCP tools | the `mcp__<server>__*` tools, and deferred ones through ToolSearch | the MCP tools in its tool list | Skip the source and say so. |
| Review or simplify a diff | `/code-review`, `/simplify` | its review command (`codex review` in Codex) | Read the diff yourself against the skill's rules. |
| Pick up an edited plugin skill | `/reload-plugins` | reinstall the skill, then start a new session | Start a new session. |

## Model tiers

| Tier | In Claude Code | On another harness |
|---|---|---|
| Strong | `opus` | the most capable model it offers |
| Fast | `sonnet` | its everyday coding model |
| Cheap | `haiku` | its smallest model |
| Second strong | `fable` | a strong model from another family or generation than the first |

A harness with one model runs every role on it. Then a "different model" step still runs,
in a fresh context, and its report says both opinions came from one model.

## Files and folders

| What | In Claude Code | On another harness |
|---|---|---|
| The project's agent instruction file | `CLAUDE.md` where the project keeps one, else `AGENTS.md` | `AGENTS.md` |
| The project's skill folder | `.claude/skills/<name>/` | `.agents/skills/<name>/` |
| This conversation's transcript | `~/.claude/projects/<slug>/<uuid>.jsonl` | its own session log, where it keeps one you can read (Codex: under `~/.codex/sessions/`) |
| A scratch folder | where the project's rules put scratch files, else the session's scratchpad | where the project's rules put scratch files, else a temp folder |

- Write a rule to the instruction file the project already has. Never start a second file
  that repeats the first; where a project needs both names, one imports or links the other.
- A project that several harnesses work in keeps each skill's real folder in
  `.agents/skills/` and links `.claude/skills/<name>` to it. The link goes that way round
  because Codex does not list a skill folder that is a symlink.
- With no transcript you can read, a step that checks the transcript checks the
  conversation in your context instead, and its report says the check was partial.
