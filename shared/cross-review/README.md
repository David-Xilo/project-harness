# Cross-Model Pull Request Review & Author Remediation

Full-duplex pull request verification and remediation in Python 3 (plus optional GitHub
Actions) so every ready pull request gets one read-only review from the paired model family
and one bounded author-model remediation pass before waiting on the operator to merge.

## Lifecycle and monotone 4-label state machine

1. Every PR body names its author family on an unfenced line of its own:
   `Author-model: claude` or `Author-model: gemini`.
2. **Stage 1 (`cross-reviewed` / `cross-review-failed`):** When the PR is opened ready or
   marked ready against the configured base branch (default `development`), [watch.py](watch.py)
   (or `.github/workflows/cross-review.yml`) routes against live GitHub PR state and runs
   the paired reviewer in read-only mode (`claude` <-> `gemini`). When Stage 1 posts zero
   findings and zero unresolved threads remain, it applies both `cross-reviewed` and
   `cross-remediated` and sets `cross-review/threads` to `success`. When findings are
   posted, it applies `cross-reviewed` and sets `cross-review/threads` to `failure`.
3. **Stage 2 (`cross-remediated` / `cross-remediation-failed`):** On repositories watched
   by [watch.py](watch.py) (or when invoked via `crossreview.py remediate-pr <PR>`), Stage 2
   hydrates an isolated detached git worktree for the PR head, runs the PR's **author**
   model family (`gemini` via `agy` or `claude` via `claude`) once against the trusted
   cross-review threads, runs the repository's check command read strictly from trusted
   base-branch rules (`origin/<base>` or `watch-repos.json`), fast-forward pushes any code
   fix, posts structured inline replies, calls `resolve-threads`, flips
   `cross-review/threads` to `success`, and applies `cross-remediated`.
4. **Bounded termination (zero infinite loops):** Pushes never re-trigger Stage 1 or Stage
   2. If a finding requires operator judgment, touches a protected control path
   (`.github/`, `AGENTS.md`, `CLAUDE.md`, `scripts/check*`, `shared/cross-review/`), or
   fails the repository check command, Stage 2 posts any informational replies, leaves
   escalated threads unresolved, posts one escalation summary, and applies
   `cross-remediation-failed`. Removing `cross-review-failed` or
   `cross-remediation-failed` is the operator's explicit one-shot retry trigger.

## Deployable watcher mode (zero files in target repos, laptop or server)

Run [watch.py](watch.py) from `project-harness` (or in a cloud VM or container) to supervise
many repositories and submodules with zero workflow files, zero self-hosted Actions
runners, and zero per-repo secrets in target repositories:

1. Copy [watch.example.json](watch.example.json) to a gitignored config file (such as
   `local/watch-repos.json` locally, or `/etc/cross-review/repos.json` on a server).
   Configure `local_roots` (auto-detected for `local/watch-repos.json`) so Stage 2
   attaches ephemeral detached worktrees to existing local checkouts and submodules,
   reusing compiled Rust `CARGO_TARGET_DIR`, Python `.venv`, and lockfile-verified
   `node_modules` / `.lake` caches without touching your active checkout branch.
2. Ensure all four lifecycle labels exist across configured repositories:
   ```sh
   python3 -I shared/cross-review/watch.py --config local/watch-repos.json --ensure-labels
   ```
3. Preview or run one bounded-parallel pass, check live fleet status, run host preflight,
   or remediate a single PR on demand:
   ```sh
   python3 -I shared/cross-review/watch.py --config local/watch-repos.json --status
   python3 -I shared/cross-review/watch.py --config local/watch-repos.json --doctor
   python3 -I shared/cross-review/watch.py --config local/watch-repos.json --dry-run
   python3 -I shared/cross-review/watch.py --config local/watch-repos.json --once
   python3 -I scripts/crossreview.py remediate-pr 74 --repo owner/repo --local-repo /path/to/checkout
   ```
   Symlink [bin/cross-review-status](bin/cross-review-status) to `~/.local/bin/cross-review-status`
   for a zero-flag terminal dashboard (`cross-review-status` or `cross-review-status --json`).
   Protocol termination, mutual exclusion, `SIGTERM` restart recovery, and merge-gate safety
   are machine-checked in Lean 4 under [lean/](lean/CrossReviewSpec/Proofs.lean) and verified
   against exported conformance vectors in `tests/test_formal_conformance.py`.
4. **Deploy on a laptop (`systemd --user`, zero `sudo`) or Linux server (`systemd --system`):**
   installs `cross-review-watch.service` (`Type=simple` non-blocking continuous daemon with
   per-provider slot pools and round-robin repo fairness, retiring any legacy blocking
   `cross-review-watch.timer`) plus an independent `cross-review-threads.timer` (30s
   thread-status sync):
   ```sh
   ./shared/cross-review/deploy/install-systemd.sh --config /abs/path/to/watch-repos.json --user
   # Or on a cloud Linux VM:
   sudo ./shared/cross-review/deploy/install-systemd.sh \
     --config /etc/cross-review/repos.json --env-file /etc/cross-review/env --system
   ```
   Pass `--mode timer` if you prefer `Type=oneshot` timer execution instead of `--daemon`.
5. **Deploy in a container:** build [deploy/Dockerfile](deploy/Dockerfile) and run
   `watch.py --daemon` with `/config/watch-repos.json` mounted.

## Optional per-repository GitHub Actions install

```sh
cd /path/to/project-harness
./shared/cross-review/setup.sh /path/to/target-repo \
  --base development \
  --gemini-runner "self-hosted,cross-review" \
  --create-labels
```

In GitHub Actions, `.github/workflows/cross-review.yml` reads `.github/cross-review.json`
and optional `.github/cross-review-prompt.md` from the trusted base-branch checkout
(`--config-dir tool`), never from the untrusted PR branch.

## Blocking merges before review, with unresolved threads, or on failure labels

Three layers enforce merge safety from the instant a PR opens while keeping manual operator
override available at any time:

- **Native GitHub server-side blocking with Admin bypass (`enforce-branch-protection.sh`):**
  enforces both `required_review_thread_resolution: true` and required status check
  `cross-review/threads` via active Repository Rulesets on public repos (GitHub Free) and
  private repos (GitHub Pro/Team/Enterprise), with `RepositoryRole` 5 (`Repository Admin`)
  configured in `bypass_actors` when `--bypass-admin` is passed. Because `cross-review/threads`
  is required, **a brand-new PR is blocked from merging from second zero** (`Expected` at
  creation, `pending: Waiting for cross-model review` within 30s, `failure` while threads
  are unresolved or on stop-failure labels, and `success` only once `cross-reviewed` is
  present and zero unresolved threads remain), while the repository owner can always check
  "Merge without waiting for requirements to be met (bypass branch protections)" in the
  GitHub UI or pass `gh pr merge <PR> --admin`:
  ```sh
  ./shared/cross-review/enforce-branch-protection.sh --config local/watch-repos.json --require-status-check --bypass-admin --check
  ./shared/cross-review/enforce-branch-protection.sh --config local/watch-repos.json --require-pr --require-status-check --bypass-admin
  ```
- **Agent and hub merge gate (`shared/hub-merge-gate.sh`):** blocks autonomous merges on
  all repos (public and GitHub Free private) until both `cross-reviewed` and
  `cross-remediated` are present (whenever `Author-model:` or `--require-cross-review` is
  set, unless the operator explicitly passes `--allow-unreviewed`), and rejects any PR with
  unresolved review threads or `cross-review-failed` / `cross-remediation-failed`.
- **PR UI status indicator (`cross-review/threads` commit status):** maintained every 30s by
  `watch.py --sync-thread-status` (plus `route-pr`, `review-pr`, `remediate-pr`, and
  `resolve-threads`) across all open ready PRs, including unreviewed PRs (`pending: Waiting
  for cross-model review`).

---

## Problem

Across a 25-repository fleet (including public repos and superprojects with submodules),
Stage 1 cross-model PR reviews worked via [watch.py](watch.py) even when GitHub Actions
queued indefinitely or failed with `startup_failure`, yet 6 of 8 open `cross-reviewed` PRs
sat stranded with `cross-review/threads = FAILURE` and zero author replies. Three structural
flaws caused this: (1) split ownership across rules (`AGENTS.md`, `working-rules.md`) and
`/kickoff` stream subagents that exited immediately upon returning the PR URL while web or
chat sessions lacked 20-minute wakeups; (2) no automated Stage 2 author-remediation executor
capable of safely checking out PR branches, reusing heavy local Rust, Lean, Node, and Python
caches without corrupting active worktrees, running trusted repository checks, and closing
threads; and (3) serial `Type=oneshot` timer execution in `watch.py` where three 15-minute
reviews starved the rest of a multi-PR wave for over 30 minutes.

## Usage (caller's view)

Operators run one non-blocking daemon for the entire fleet, while author sessions simply
open ready PRs with `Author-model:` and stop:

```sh
# Fleet daemon (laptop systemd --user or server)
python3 -I shared/cross-review/watch.py --config local/watch-repos.json --daemon

# Ad-hoc single-PR remediation (dry-run or live)
python3 -I scripts/crossreview.py remediate-pr 74 \
  --repo David-Xilo/forging-fantasy \
  --local-repo /path/to/forging-fantasy
```

```python
import crossreview as cr

snap = cr.fetch_pr_snapshot("David-Xilo/forging-fantasy", 74, expected_owner="David-Xilo")
action = cr.plan_pr_action(snap, policy)
outcome = cr.remediate_pr(74, policy, local_repo=checkout_path, snapshot=snap)
```

## Shape

Data structures come first (`per model-the-domain`). GitHub labels and GraphQL review
threads remain the sole durable state (`per subtract-before-you-add` and
`make-operations-idempotent`): `PrSnapshot` and `TrustedThread` capture live PR metadata,
4-label monotone state (`cross-reviewed`, `cross-review-failed`, `cross-remediated`,
`cross-remediation-failed`), and paginated review comments filtered strictly to reviews by
`BOT_REVIEWERS` or `expected_owner` carrying `REVIEW_MARKS`. `plan_pr_action(snap, policy)`
is a pure total function returning `ReviewAction`, `FastFinishRemediationAction`,
`RemediateAction`, or `SkipAction`.

Execution hides three hazards behind `remediate_pr` (`per encode-lessons-in-structure`):
1. **Public-repo prompt-injection and credential isolation:** `TrustedThread` drops
   third-party comments and prevents stranger reply-spoofing on public repositories. Stage
   2 runs author CLIs (`agy --sandbox` and `claude` wrapped in Linux `bwrap` mount
   namespaces when available to mask `~/.config/gh`, `~/.ssh`, `~/.gnupg`, `~/.netrc`,
   `~/.git-credentials`, and `.git/hooks` + `.git/config`) alongside `scrub_agent_env()`
   across agent, bootstrap, `npm ci`, and repository check subprocesses, verifies `.git`
   control-file SHA-256 digests, folds any agent commits back to `head_sha` before
   unconditionally rejecting control-plane path edits, and invokes post-agent `git` with
   `core.hooksPath=/dev/null` and `core.fsmonitor=false`.
2. **Non-destructive worktree and cache hydration:** `prepare_remediation_workspace`
   creates an ephemeral detached `git worktree` (preserving full-clone object stores by
   checking `--is-shallow-repository` before passing `--depth=1`), checks base-tip ancestry
   via `git merge-tree --write-tree`, reads check commands strictly from `origin/<base>` or
   `watch-repos.json` (never from the PR branch), reuses `CARGO_TARGET_DIR`, `.venv/bin`,
   and lockfile-OID-verified `node_modules` / `.lake` symlinks, and unlinks injected
   symlinks before `git add` so symlinks and shared `.git/info/exclude` mutations never
   leak.
3. **Fair bounded concurrency:** `WorkScheduler` and `ProviderSlotPool` (`flock` slots per
   provider plus per-repo remediation mutexes) interleave repositories round-robin,
   prioritize Stage 2 closures ahead of new Stage 1 reviews, and chain Stage 1 findings
   into Stage 2 within the same daemon cycle (`per redesign-from-first-principles`).

## Synthesis decision

Built via two independent architecture runners and a blind cross-judge:
- **Base (`Candidate 1`):** chosen for pure functional `plan_pr_action` routing, explicit
  `TrustedThread` public-repo RCE and reply-spoofing defenses, `scrub_agent_env` credential
  stripping, trusted `origin/<base>` check extraction, and non-blocking `--daemon`
  supervision.
- **Grafted from `Candidate 2`:** (1) `FastFinishRemediationAction` zero-LLM fast path when
  0 findings remain or all trusted threads already carry a trusted reply; (2) non-shallow
  local anchor preservation (preventing `git fetch --depth=1` from corrupting full local
  clones with `.git/shallow`); (3) lockfile-blob-OID-verified `node_modules` / `.lake`
  symlink hydration unlinked before staging (instead of mutating shared
  `.git/info/exclude`); (4) shallow-safe `git merge-tree --write-tree` conflict preflight;
  and (5) `ProviderSlotPool` (`flock` slot files) plus round-robin repo interleaving.
- **Rejected:** storing a local SQLite state database (duplicates GitHub's durable label and
  thread state and drifts across restarts) and trusting `AGENTS.md` from the PR head
  worktree (allows a compromised PR diff to redefine its own check command).

## Tradeoffs accepted

- We accept **strictly one automated remediation round** (`cross-remediated` or
  `cross-remediation-failed`) in exchange for guaranteed termination with zero multi-agent
  ping-pong loops or unbounded token spend.
- We accept **per-repository serialization of Stage 2 remediations** (`repo-remediate-*.lock`)
  while running Stage 1 reviews and cross-repo remediations in parallel in exchange for
  protecting shared `CARGO_TARGET_DIR` and `.lake` build caches from lock contention.
- We accept **refusing automated edits to control-plane paths** (`.github/`, `AGENTS.md`,
  `CLAUDE.md`, `scripts/check*`, `shared/cross-review/`) during Stage 2 in exchange for
  ensuring an automated remediation pass never weakens repository guardrails.

## Alternatives considered

- **Keep remediation inside `/kickoff` stream subagents via longer polling timers:**
  Rejected because Claude web/project threads have no background timer wakeup, holding 6+
  subagents idle for 20-35 minutes wastes context and worker slots, and a crashed session
  permanently orphans the PR. Moving Stage 2 into `watch.py` shrinks the caller's contract
  to "open a ready PR with `Author-model:` and stop."
- **Run Stage 2 on GitHub-hosted Actions runners (`pull_request_review` trigger):**
  Rejected because GitHub Actions on this account exhibits `startup_failure` and indefinite
  queueing, hosted runners lack `agy` authentication for Gemini-authored PRs, and cold
  cloud runners lack multi-gigabyte local Rust and Lean build caches.

## Open questions and risks

- Should repositories with slow full-suite benchmarks define a dedicated fast
  `check_command` override in `local/watch-repos.json` if their default `AGENTS.md` check
  exceeds the 900-second Stage 2 timeout?

## Next implementation step

Run `.operator/2026-12-04-upgrade-cross-review-daemon.sh` after merging to ensure the four
lifecycle labels across all 25 watched repositories and switch `cross-review-watch` from
the legacy oneshot timer to the non-blocking full-duplex daemon.
