---
name: arena
description: "Spawn N parallel candidates at the same task, pick a base, graft the strongest parts of the losers into it. Use for /desk:arena, 'arena this', 'throw it in the arena', or when one attempt at a non-trivial artifact would lock in the wrong shape. Manual-only: run it only when asked for by name."
disable-model-invocation: true
---

# Arena

Open a todo list with one entry per phase (Frame, Fan out, Cross-judge, Pick, Graft, Verify) before launching anything. Use the session's todo tool if it has one. Otherwise keep the list in your reply and update it at each phase.

## Phase A: Frame

Every candidate gets the same prompt, so the prompt is the contract.

1. State the artifact each candidate is producing.
2. Derive the rubric, 3-6 concrete gradeable criteria for what success looks like on *this* task. It is the picker's tool in Phase D. Candidates only see the task.
3. Pick the runners. Default to one on the strong model at the highest effort and one on a second strong model at high effort (in Claude Code `model: "opus"` with `effort: "xhigh"`, and `model: "fable"` with `effort: "high"`), so the candidates come from different models. Spawn more runners when the arena covers multiple design directions. Use the same model N times when the work is generation-bound rather than judgment-sensitive. Pick each subagent's reasoning level for the job, per the Subagents section of the `desk:rigor` skill.
4. Give each candidate its own output location (a git worktree where possible, through `isolation: "worktree"` on the Agent tool in Claude Code or a `git worktree add` of your own elsewhere, otherwise its own folder in the session's scratch or temp directory, `arena-<slug>/candidate-<n>/`), per the [separate-before-serializing-shared-state](../principles/references/separate-before-serializing-shared-state.md) principle.

## Phase B: Fan out

Spawn all N subagents in one message (in Claude Code the Agent tool with `subagent_type: "general-purpose"`; on another harness, `../rigor/references/harness.md` maps these tools and model tiers), each with the task, the path to the shared grounding, its own output path, and instructions to produce the artifact and a short rationale naming the alternatives it considered and what it rejected.

If a candidate produces no output, proceed with N-1 and note the dropout.

## Phase C: Cross-judge

After all Phase B candidates complete, choose one of the two strong models (`opus` and `fable` in Claude Code). Prefer a different model from the parent's. Spawn one read-only judge subagent on that model (its brief says "do not edit files"). It sees the rubric and the candidates by path label, scores each criterion, and recommends a base with rationale. It runs in parallel with your reading in Phase D. Don't spawn it while candidates are still writing.

## Phase D: Pick a base

Read every candidate end to end before picking. Score each against the rubric criterion by criterion, not on holistic feel, and compare with the cross-judge. Agreement on the base confirms the pick. Disagreement means one of you is biased or the rubric was ambiguous. Read both rationales before deciding.

Pick the base a future maintainer can extend most easily without breaking invariants. When two feel tied, prefer the cleaner boundary or smaller API, per the [laziness-protocol](../principles/references/laziness-protocol.md) principle.

## Phase E: Graft

Walk each losing candidate once more for what is worth porting into the base, usually one or two things per candidate, not most of it. Fold each graft in by hand, per the [redesign-from-first-principles](../principles/references/redesign-from-first-principles.md) principle, so the result stays coherent under one mental model. Don't paste mechanically.

If the candidates converge on one shape, that is strong agreement. Note it and ship the consensus shape. No graft is needed. If they wildly diverge, Phase A was under-specified. Reframe and re-run rather than averaging the divergence.

## Phase F: Verify

Verify the synthesized artifact like any other output, per the [prove-it-works](../principles/references/prove-it-works.md) principle. If verification finds a problem the arena missed, either Phase A was wrong (re-frame and re-run) or a candidate caught it and you missed the graft (go back to Phase E). Don't paper over it.

## Outputs

One synthesized artifact, with a short synthesis note alongside naming the base and why, the cross-judge's verdict, each graft with its source candidate, what was rejected and why, any convergence or dropouts, and the verification result.

Adapted from pstack ([license](../LICENSE-pstack)).
