---
name: swarm
description: "Fan out N parallel workers, drain them, and return one report. Use for /desk:swarm, 'swarm this', or parallel coverage, races, gauntlets, and exploration. Manual-only: run it only when asked for by name."
disable-model-invocation: true
---

# Swarm

## Start

Open a todo list with one entry per phase before launching anything. Use the session's todo tool if it has one. Otherwise keep the list in your reply and update it at each phase.

1. Frame
2. Fan out
3. Aggregate
4. Report

## Phase A: Frame

1. State the done predicate and the artifact or report the swarm must return.
2. Choose the shape. Partition into slices, race N workers on identical briefs, or mix both. For a race or mixed shape, declare `first pass`, `rank all`, or `best-of` before spawning.
3. Pick the worker model. Default to the fast model at high effort (`model: "sonnet"` with `effort: "high"` in Claude Code). For a model race, name each arm's model up front. Pick each subagent's reasoning level for the job, per the Subagents section of the `desk:rigor` skill.
4. Give each worker its own writable output when it writes. When workers verify or measure commits, each brief names the exact SHAs. A measurement brief also names the method (sample count, what one sample is, order). The worker records both in its result.

## Phase B: Fan out

Spawn all N workers in one message, each a subagent in its own git worktree on the step 3 model. In Claude Code that is the Agent tool with `subagent_type: "general-purpose"` and `isolation: "worktree"`; on another harness, make each worktree with `git worktree add` first and pass its path (`../rigor/references/harness.md` maps these tools and model tiers). Let a worker share the main checkout only when it needs something a fresh worktree lacks, such as uncommitted files there.

When a worker must start from a branch other than the current one, tell it to check out that branch first.

Every brief stands alone. Include the goal, scope, exact slice or race arm, how to verify, and what to report. Reports use `PASS`, `ISSUES`, or `BLOCKED` with evidence. A worker that can prove a defect reports `ISSUES` and lists every issue it can prove, not only the first.

If a worker drops out, proceed with N-1 and note it.

## Phase C: Aggregate

Read the terminal results. Drop a result that does not record the SHAs and method its brief names, and respawn that worker once. After a second miss, record a gap. A gap does not count as a pass. For coverage, every required slice needs a result. For a race, apply the selection rule declared up front. Use first pass, rank all, or best-of. Do not paste raw worker dumps.

## Phase D: Report

Return one consolidated in-chat report with the table, issue one-liners, gaps or dropouts, and the race rule when used.

Adapted from pstack ([license](../LICENSE-pstack)).
