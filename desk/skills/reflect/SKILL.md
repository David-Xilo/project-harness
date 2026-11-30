---
name: reflect
description: "Spawn three parallel review subagents over the active transcript, surface learnings, and route each to a concrete edit on an existing skill. With 'correct', instead find the mistakes agents keep repeating in this repo and make each one impossible (architecture, types, a lint, a test, docs last). Use when the user says reflect, runs /desk:reflect, or /desk:reflect correct. Manual-only: run it only when asked for by name."
disable-model-invocation: true
---

# Reflect

Mine the current conversation for durable learnings, then route them into skill edits.

Invoke when the user says "reflect" or "/desk:reflect". When they ask to stop a mistake agents keep repeating ("/desk:reflect correct"), or the operator corrects the same thing a second time, follow `references/correct.md` instead of the steps below. Skip when the conversation is trivial, off-topic, or already covered by an existing skill the parent followed correctly. One-offs are not learnings.

## 1. Locate the active transcript

Before fanning out, find this conversation's transcript. In Claude Code it is in `~/.claude/projects/<slug>/`. The slug is the project path with every character other than a letter or digit changed to `-`, so `/home/you/my_proj` is `-home-you-my-proj`. Do not glob across `~/.claude/projects/*/`. That crosses project boundaries and reads private chats from unrelated projects. On another harness, find its session log for this conversation (`../rigor/references/harness.md`); when it keeps none you can read, write this conversation's turns from your own context to a file and give the reviewers that.

```bash
ls -t ~/.claude/projects/<slug>/*.jsonl ~/.claude/projects/<slug>/*/subagents/*.jsonl 2>/dev/null | head -10
```

That covers the session (`<session>.jsonl`) and subagent (`<session>/subagents/<agent>.jsonl`) layouts. The newest `.jsonl` directly in the folder is usually the current session, but another session in the same folder can be newer. Grep the candidates for a distinctive phrase from the conversation's opening user prompt and take the file that holds it. If none matches, pass a tight digest of the session instead.

## 2. Spawn three reviewers in parallel

One message, three subagents (in Claude Code three Agent tool calls with `subagent_type: "general-purpose"`). Reviewers need MCP access to look up the tickets, chat threads, and observability traces the transcript references, so spawn a kind of subagent that keeps the session's MCP servers, as `general-purpose` does. Each prompt template tells the reviewer not to modify files.

Pick each subagent's reasoning level for the job, per the Subagents section of the `desk:rigor` skill. The defaults:

| Lens | Model | Effort | Prompt template |
|---|---|---|---|
| Judgment | strong | highest | `references/judgment-reviewer.md` |
| Tooling | fast | high | `references/tooling-reviewer.md` |
| Divergent | strong | highest | `references/divergent-reviewer.md` |

In Claude Code, strong is `model: "opus"` with `effort: "xhigh"` and fast is `model: "sonnet"` with `effort: "high"`. The tooling lens runs on a different model so its blind spots differ from the other two. On another harness, `../rigor/references/harness.md` maps these tools and model tiers.

Pass each template verbatim, substituting the transcript path or digest where marked. Reviewers return findings in the Agent response body.

## 3. Synthesize

One subagent on the strong model at the highest effort (in Claude Code one Agent call, `subagent_type: "general-purpose"`, `model: "opus"`, `effort: "xhigh"`). It spot-verifies citations through MCP, so it keeps the session's MCP servers. Pass `references/synthesizer.md` verbatim, with each reviewer's full output inlined where marked. It returns an Accepted / Rejected / Backlog list.

## 4. Structural enforcement check

Move any Accepted item that a lint rule, script, metadata flag, or runtime check would enforce more reliably to Backlog. See the [encode-lessons-in-structure](../principles/references/encode-lessons-in-structure.md) principle.

## 5. Apply

Present the synthesizer's full Accepted / Rejected / Backlog output and wait for explicit approval before applying any Accepted edit. The user picks the subset and may redirect routings. Skill changes affect every future agent on the project. Do not auto-apply.

File each Backlog item to your team's devex or backlog tracker without waiting. Only the Accepted list waits for approval.

Edit only what the project owns. A skill that ships in a plugin (a `<plugin>:<name>` skill, such as `desk:how`) is not edited in place:

- A lesson that belongs to this project goes in the project's skill folder (a new or existing project skill; `.claude/skills/` in Claude Code, `.agents/skills/` on another harness) or in its agent instruction file (`AGENTS.md`, or `CLAUDE.md` in a project that keeps its rules there).
- A lesson that would change the desk plugin for every project (a desk skill's text, its agents, its manifest) is a `desk change:` row. Report it to the user as a suggested change. Do not edit the plugin.

Follow each approved row's Routing exactly:

- Trivial existing-skill edit (a one-line bullet, a tightened sentence, a stale fact corrected): the parent does it directly.
- Substantive existing-skill edit (a new section, a new pattern table, more than ~10 lines): draft it in the shape of the skill's siblings, load the skill in a fresh session, and run it once on real material. Iterate until it does what the row asked.
- `tune description: <skill path>` (the skill exists but didn't trigger when it should have): rewrite the description so its trigger words come first, then check in a fresh session that it fires on the prompt that missed it.
- `new skill: <kebab-name>`: draft it as `<kebab-name>/SKILL.md` in the project's skill folder, in the shape of the skills around it, and run it once on real material. Do not invent the shape ad hoc.

If your environment ships a SKILL.md validator, run it on every touched skill before declaring done.

## 6. Summarize for the user

Short list, no preamble:

- Edits applied: `<skill path>`. What changed, one line each.
- New skills created: `<skill path>`. One line each (rare).
- Backlog filed to the devex tracker: `<issue title>` (`<tags>`). One line each.
- Suggested desk changes: `<desk skill or file>`. The change and why, one line each.
- Dropped: one line per rejected finding + reason from the synthesizer.

Adapted from pstack ([license](../LICENSE-pstack)).
