---
name: interrogate
description: "Adversarial multi-model review of a diff: reviewers on different models challenge it through a rubric and a strict code-quality lens, and you sort their findings into act on, consider, noted and dismissed. Use for /desk:interrogate, adversarial review, stress-test this, find blind spots. It adds to code-review and never replaces it. Manual-only: run it only when asked for by name."
disable-model-invocation: true
effort: high
---

# Interrogate

Spawn one reviewer per configured model to adversarially review code changes. The adversarial signal comes from model diversity, not assigned personas. The deliverable is a synthesized verdict. Do NOT auto-apply changes.

## Step 1, Scope

Identify what to review from context:

- If the user points at specific files or a diff, use that.
- If on a feature branch, run `git diff <default branch>...HEAD` for the full changeset.
- Otherwise review the working tree against HEAD (`git diff HEAD`, plus untracked files).
- If the user's message references recent work, gather the relevant files.

Package the diff or file contents with any surrounding context files the reviewers need to understand the code.

## Step 2, Intent

Before spawning reviewers, state the intent in one clear paragraph from the user's message, commit messages, the PR description if one exists, and the code. If you're unsure about the intent, pick the most likely reading, say which one you picked in the paragraph, and proceed. The user can redirect.

## Step 3, Spawn Reviewers

Launch both reviewers in a single message as subagents, labeled Reviewer A and
Reviewer B. The signal comes from model diversity, so give each a different model:

| Reviewer | Model | In Claude Code |
|----------|-------|----------------|
| Reviewer A | strong | `opus` |
| Reviewer B | fast | `sonnet` |

The operator may name other models, or a third reviewer (a second strong model or the
cheap one; `fable` or `haiku` in Claude Code). In Claude Code use the Agent tool with
`subagent_type: "general-purpose"`; on another harness, `../rigor/references/harness.md`
maps these tools and model tiers, and says what to report when both reviewers had to run
on one model. Tell each reviewer it is read-only: it may read, grep and run read-only
commands, and it edits no file and runs no git write.

Read `references/reviewer-prompt.md` and fill in the same template for every reviewer
with the stated intent, the diff or file contents, the rubric from `references/rubric.md`,
and the code-quality lens from `references/code-quality-review.md`.

## Step 4, Synthesize

As results come back, build a unified picture. Parse every reviewer's findings. Merge findings that describe the same issue differently, and note which models raised each one. Findings two or more models raised independently are the highest signal. Read a lone model's finding, but weight it accordingly. Note disagreements. If one model flags something and another explicitly says the opposite, that is context for the verdict.

## Step 5, Lead Judgment

You are the lead reviewer, a pragmatic senior engineer, not a neutral aggregator. Read `references/lead-judgment.md` for the full framework. Put every finding in one of four buckets, with the model(s) that raised it and a one-line rationale.

- **Act on**. Real issues affecting correctness, security, or maintainability given the actual goals. They would block a real PR.
- **Consider**. Legitimate, but you're not sure they outweigh the cost of addressing them now. Worth the user's attention.
- **Noted**. Technically valid but not actionable. Context-dependent, premature optimization, or low-impact at this stage.
- **Dismissed**. Wrong, nitpicky, or missing context, with a brief reason.

## Output Format

### Intent
> [The stated intent paragraph from Step 2]

### Reviewers
- Reviewer [label]: [model name], [N findings] (one bullet per reviewer)

### Act On
[Each: description, which models raised it, why it matters.]

### Consider
[Each: description, which models raised it, the tradeoff.]

### Noted
[Brief list.]

### Dismissed
[Each with a brief rationale.]

### Agreement Map
[Where models agreed and diverged, and what that pattern tells us.]

## Where it fits

`code-review` stays the review every change gets before its PR. Run `/interrogate` on top
of it for a change that is large, risky or hard to undo, ideally from a verifier subagent
on another model at the pushed head. Put the result in the PR body ("code-review, 1
finding, fixed; interrogate, 2 act on, both fixed").

Adapted from pstack ([license](../LICENSE-pstack)).
