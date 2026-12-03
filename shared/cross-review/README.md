# Cross-Model Pull Request Review

Reusable GitHub Actions + Python 3 mechanism so pull requests written by one model family
get one automated, read-only review from another model family when marked ready.

## How it works

1. Every PR body names its author family on an unfenced line of its own:
   `Author-model: claude` or `Author-model: gemini`.
2. When the PR is opened ready or marked ready against the configured base branch
   (default `development`), `.github/workflows/cross-review.yml` runs `route-pr` against
   live GitHub PR state and dispatches the paired reviewer:
   - **Gemini PR → Claude reviewer** via `anthropics/claude-code-action` on `ubuntu-latest`
     (uses `CLAUDE_CODE_OAUTH_TOKEN`, read-only + inline comments).
   - **Claude PR → Gemini reviewer** via `agy` in read-only sandboxed plan mode
     (`--mode plan --sandbox`, explicit shell/write deny rules, structured `--json-schema`
     output) on your self-hosted runner (`[self-hosted, cross-review]` by default).
3. The workflow accepts only same-repo, owner-authored PRs (`head.repo.full_name ==
   github.repository` and `user.login == github.repository_owner`, plus a same-repo check
   inside `crossreview.py`) so external fork PRs on public repositories can never trigger
   the self-hosted runner. It applies `cross-reviewed` (or posts a fixed-text failure note
   + `cross-review-failed`). Pushes (`synchronize`) never re-trigger reviews, preventing
   infinite loops. Only the repository owner removing a stop label (or running
   `workflow_dispatch`) triggers one fresh round.
4. The author answers every finding once (fix or reply), resolves addressed review threads
   with `python3 -I scripts/crossreview.py resolve-threads <PR>` (which refuses to resolve
   unanswered threads), and stops for the operator to merge.

## Install into any repository

```sh
cd /path/to/project-harness
./shared/cross-review/setup.sh /path/to/target-repo \
  --base development \
  --gemini-runner "self-hosted,cross-review" \
  --create-labels
```

Flags:

| Flag | Default | Meaning |
|---|---|---|
| `--base <branch>` | `development` | Target branch whose PRs get cross-reviewed |
| `--gemini-runner <csv>` | `self-hosted,cross-review` | Runner labels for the `agy` Gemini review job |
| `--claude-model <id>` | `claude-opus-5-5` | Claude reviewer model |
| `--claude-effort <level>` | `xhigh` | Claude reviewer effort |
| `--gemini-model <id>` | `gemini-4-neon-xhigh` | Gemini reviewer model (`AGY_MODEL`) |
| `--extra-rule-file <relpath>` | none (repeatable) | Extra repo rule file(s) listed in `.github/cross-review.json` (e.g. `docs/exact-values.md`) |
| `--create-labels` | off | Create `cross-reviewed` and `cross-review-failed` via `gh` |
| `--check` | off | Verify target repo's installed files match current template |
| `--dry-run` | off | Print what would be written without editing files |

Add an optional `.github/cross-review-prompt.md` in any target repository to append
project-specific hard-line review checks (for example, financial precision or secret-file
prohibitions). In GitHub Actions, the workflow reads both `.github/cross-review.json` and
`.github/cross-review-prompt.md` from the trusted base-branch checkout (`--config-dir tool`),
never from the untrusted PR branch.
