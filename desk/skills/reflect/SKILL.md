---
name: reflect
description: "Spawn three parallel review subagents over the active transcript, surface learnings, and route each to a concrete edit on an existing skill. With 'correct', instead find the mistakes agents keep repeating in this repo and make each one impossible (architecture, types, a lint, a test, docs last). Use when the user says reflect, runs /desk:reflect, or /desk:reflect correct. Manual-only: run it only when asked for by name."
disable-model-invocation: true
---

# Reflect

Mine the current conversation for durable learnings, then route them into skill edits.

Invoke when the user says "reflect" or "/desk:reflect". When they ask to stop a mistake agents keep repeating ("/desk:reflect correct"), or the operator corrects the same thing a second time, follow `references/correct.md` instead of the steps below. Skip when the conversation is trivial, off-topic, or already covered by an existing skill the parent followed correctly. One-offs are not learnings.

## 1. Locate the active transcript

Before fanning out, find this conversation's transcript in this project's session log directory only (see `../rigor/references/harness.md`). Do not glob across unrelated projects. When several recent log files exist in the project's folder, grep them for a distinctive phrase from this conversation's opening user prompt and pick the file that holds it. When the harness keeps no readable transcript on disk, write a tight turn-by-turn digest from your current context to `.scratch/reflect/transcript.md` and pass that file to the reviewers.

## 2. Spawn three reviewers in parallel

One turn, three read-only subagents that retain access to the session's MCP tools so they can look up tickets, chat threads, and traces referenced in the transcript (see `../rigor/references/harness.md`). Each prompt template tells the reviewer not to modify files.

Pick each subagent's reasoning level for the job, per the Subagents section of the `desk:rigor` skill. The defaults:

| Lens | Model tier | Effort | Prompt template |
|---|---|---|---|
| Judgment | `strong` | `highest` | `references/judgment-reviewer.md` |
| Tooling | `fast` | `high` | `references/tooling-reviewer.md` |
| Divergent | `strong` | `highest` | `references/divergent-reviewer.md` |

The tooling lens runs on a different model tier so its blind spots differ from the other two.

Pass each template verbatim, substituting the transcript path or digest where marked. Reviewers return findings in their response body.

## 3. Synthesize

Spawn one read-only synthesizer subagent on the `strong` model tier at `highest` effort, keeping access to the session's MCP tools so it can spot-verify citations. Pass `references/synthesizer.md` verbatim, with each reviewer's full output inlined where marked. It returns an Accepted / Rejected / Backlog list.

## 4. Structural enforcement check

Move any Accepted item that a lint rule, script, metadata flag, or runtime check would enforce more reliably to Backlog. See the [encode-lessons-in-structure](../principles/references/encode-lessons-in-structure.md) principle.

## 5. Apply

Present the synthesizer's full Accepted / Rejected / Backlog output and wait for explicit approval before applying any Accepted edit. The user picks the subset and may redirect routings. Skill changes affect every future agent on the project. Do not auto-apply.

File each Backlog item to your team's devex or backlog tracker without waiting. Only the Accepted list waits for approval.

Edit only what the project owns. A skill that ships in a plugin (a `<plugin>:<name>` skill, such as `desk:how`) is not edited in place:

- A lesson that belongs to this project goes in the project's skill folder (reuse its existing skill folder, else `.agents/skills/`, per `../rigor/references/harness.md`) or in its agent instruction file (`AGENTS.md`, or whichever instruction file the project already maintains).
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
