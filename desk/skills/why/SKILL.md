---
name: why
description: "Use for 'why does X work this way', 'why we picked Y', design rationale, regressions, postmortems, or data-backed thresholds. Traces git history, pull requests, local docs and decision logs, plus any MCP evidence sources available in the session, then returns a cited read on decisions and tradeoffs. Use how for runtime behavior. Manual-only: run it only when asked for by name."
---

# Why

Investigate the motivation and intent behind code. The companion `desk:how` skill answers what the code does and how it works. This skill answers what forces led to its shape.

Investigators run on the `fast` model tier and the synthesizer on the `strong` model tier (see `../rigor/references/harness.md`).

Every spawn is a read-only subagent that keeps the session's MCP tools; investigators write nothing and run no git writes.

## Operating Posture

Operate as a **careful, cautious, and precise investigator**. Be honest about what you know vs what you're inferring. Read `references/epistemics.md` for the full confidence framework and phrasing guide. The synthesizer must follow it.

## Step 1. Understand the Target and the Question

The **target** is usually a chunk of code, a pattern, a feature, or a named design decision. The **question** is usually a design rationale, a tradeoff, a motivating edge case, an external constraint, dead code, or a broad history sweep.

If the target is vague ("why do we do it this way?" with no clear referent), make your best guess from conversation context (open files, recent edits, what was just discussed). State your interpretation briefly so the user can redirect if you're off, then proceed.

## Step 2. Establish the Code Anchor

Before spawning investigators, build the seed context inline: file paths and line ranges, key symbols (functions, classes, constants), the last few commits touching the target, PR numbers from merge commits (pattern `(#1234)` in the subject line), and any linked ticket IDs. Run `git blame -L <start>,<end> <file>` for last-touch commits, `git log --follow -p -- <file>` for full history with patches through renames, `git log --oneline -20 -- <file>` for recent commits with PR numbers visible, and `git log -1 --format=%B <commit>` to extract PR numbers. Then pull the PR bodies and discussion for any substantive commit: `gh pr view <number> --json title,body,author,createdAt,mergedAt,labels,closingIssuesReferences,comments,reviews`. This anchor goes to every investigator and to the synthesizer.

## Step 3. Investigate Available Sources

**Default to searching every source actually available in this environment.** Start with the two sources always present in a checkout — **source control** (`git`, `gh`, code comments, tests) and **local project records** (decision logs, `CHANGELOG.md`, `plan.md`, research notes, `AGENTS.md`) — and add parallel investigators only for external MCP categories that exist in this session. Document null results; never pad the output with six absent enterprise tools.

### Discovery

List the MCP servers this session exposes from your tool list (loading deferred tools first if your harness uses deferred discovery; see `../rigor/references/harness.md`). Map only the MCPs actually present to an optional external category (issue tracker, long-form docs, team chat, infrastructure observability, error tracking, product analytics warehouse). When no external MCP is installed, run the source-control and local-records investigation directly (or with a single `fast` read-only investigator) and note in one line under Sources Consulted that no external MCP sources were configured.

When one or more external MCPs are available, spawn one read-only investigator per available source in a single turn on the `fast` model tier, each owning one source. Give each investigator `references/investigator-prompt.md` filled in, plus:
- the optional category playbook `references/sources/<source>.md` when a matching external MCP is present (adapt tool names to the session's actual MCP schema; see `references/source-playbook.md`)
- `references/sources/incident-postmortem.md` **if the target code looks defensive** (null checks, retry logic, timeout handling, rate limiting, feature flags, egress guards, OOM handlers)
- the code anchor and the user's original question

### Evidence categories

1. **Source control & local records (always available):** `git` history, `gh` PRs/issues, code comments, tests, decision logs, `CHANGELOG.md`, and project docs. Best at *implementation-time rationale, review tradeoffs, and recorded local decisions*.
2. **Optional external MCP categories (only when installed):** issue/ticket tracker, long-form docs, team chat, infrastructure observability, error tracking, and product analytics warehouse. Query only the categories with an available MCP; list absent external categories in a single skipped line rather than separate stub blocks.

If your scope assessment suggests a single-commit trivial target where the PR description or commit message already contains the complete answer, answer inline **after** confirming git history and local records add nothing more. Say so explicitly.

## Step 4. Synthesize

Spawn one read-only synthesizer on the `strong` model tier. It gets:
1. The investigator findings, including any null results and any categories skipped with justification
2. The code anchor
3. The user's original question
4. The epistemics framework from `references/epistemics.md`
5. The synthesizer prompt template from `references/synthesizer-prompt.md`

## Step 5. Present

Present the synthesizer's output to the user. You may lightly edit for clarity or add context from the conversation, but **do not rewrite the confidence language**.

## Output Format

The structure is the one in `references/synthesizer-prompt.md`: The Question, The Code in Question, What We Found, What We Can Reasonably Infer, Competing Hypotheses, What We Don't Know, Sources Consulted, Confidence Summary. Adapt as needed, but keep the confidence separation intact, and keep Sources Consulted as one line per investigator, including the ones that returned nothing or were skipped, with the reason.

After Sources Consulted, if the user's "why" question is a precursor to changing this code, convert the lineage findings into a Preserve / Change / Avoid / Risk constraint set for planning the change.

## Common Failure Modes to Avoid

- **Recency bias**. Assuming the most recent commit is authoritative. The current shape is often the accretion of many earlier decisions. Trace back.

Adapted from pstack ([license](../LICENSE-pstack)).
