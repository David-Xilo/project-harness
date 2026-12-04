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

## Deployable Watcher Mode (Zero Files in Target Repos, Laptop or Cloud Server)

If you manage many repositories or submodules and want **zero workflow files, zero scripts,
zero self-hosted Actions runners, and zero per-repo OAuth secrets** in your target repos,
run [watch.py](watch.py) directly from `project-harness` (or in a cloud VM / container):

1. Copy [watch.example.json](watch.example.json) to a gitignored config file (such as
   `local/watch-repos.json` locally, or `/etc/cross-review/repos.json` on a server) and list
   every repository and submodule with its base branch, optional `extra_rule_files`, and
   optional `prompt` / `prompt_file`.
2. Ensure the stop labels exist once across all configured repositories:
   ```sh
   python3 -I shared/cross-review/watch.py --config local/watch-repos.json --ensure-labels
   ```
3. Preview or run one tick (makes **1 GitHub Search API request** across all listed repos,
   shallow-fetches each candidate PR head into an ephemeral directory over HTTPS using `gh`
   credentials, runs read-only `agy` for Claude PRs or read-only `claude` for Gemini PRs,
   posts inline diff comments, and applies `cross-reviewed` / `cross-review-failed`):
   ```sh
   python3 -I shared/cross-review/watch.py --config local/watch-repos.json --dry-run
   python3 -I shared/cross-review/watch.py --config local/watch-repos.json --once
   ```
4. **Deploy on a laptop (`systemd --user`, zero `sudo`) or Linux server (`systemd --system`):**
   installs both `cross-review-watch.timer` (60s review polling) and an independent
   `cross-review-threads.timer` (30s thread-status sync using a separate lock so slow
   reviews never delay flipping `cross-review/threads` to green):
   ```sh
   ./shared/cross-review/deploy/install-systemd.sh --config /abs/path/to/watch-repos.json --user
   # Or on a cloud Linux VM:
   sudo ./shared/cross-review/deploy/install-systemd.sh \
     --config /etc/cross-review/repos.json --env-file /etc/cross-review/env --system
   ```
5. **Deploy in a container:** build [deploy/Dockerfile](deploy/Dockerfile) and run
   `watch.py --daemon` with `/config/watch-repos.json` mounted and `GH_TOKEN` + reviewer CLI
   auth provided via environment variables.

## Blocking Merges with Unresolved Review Threads

Three layers work together — note the GitHub plan boundary so there are no surprises:

- **Native GitHub server-side blocking (`enforce-branch-protection.sh`):** enforces
  `required_review_thread_resolution: true` via active Repository Rulesets on public repos
  (GitHub Free) and private repos (GitHub Pro/Team/Enterprise). GitHub only exposes
  `required_review_thread_resolution` inside a `pull_request` rule (which blocks direct
  pushes to the base branch), so by default the script only updates branches that already
  have an active `pull_request` rule. Pass `--require-pr` to add one (and `--bypass-admin`
  if repository admins should still be able to push directly, or `--require-status-check`
  to also require `cross-review/threads`):
  ```sh
  ./shared/cross-review/enforce-branch-protection.sh --config local/watch-repos.json --check
  ./shared/cross-review/enforce-branch-protection.sh --config local/watch-repos.json --require-pr
  ```
- **Agent/hub merge gate (`shared/hub-merge-gate.sh`):** enforces hard merge blocking on
  **all** repos (public and GitHub Free private) whenever an agent or hub script gates a
  merge — queries live paginated GraphQL `reviewThreads` (failing closed on errors) or
  checks `unresolvedReviewThreads` / `reviewThreads` in offline `--pr-json` mode.
- **PR UI status indicator (`cross-review/threads` commit status):** maintained by
  `watch.py`, `review-pr --apply-labels`, and `resolve-threads` on all repos (public and
  private, free). Shows a red failing status (`"N unresolved review thread(s)"`) until every
  thread is resolved, then flips to green (`"All review threads resolved"`). On GitHub Free
  private repos, GitHub does not enforce rulesets or required status checks server-side, so
  this status is a visible PR UI warning for manual merges rather than a server-side lock
  (agent merges are still blocked by `shared/hub-merge-gate.sh`; upgrading to GitHub Pro
  enables server-side enforcement via `enforce-branch-protection.sh`).
