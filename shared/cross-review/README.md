# Cross-Model Pull Request Review

Read-only cross-model pull request review plus optional bounded Stage-2 author remediation
and Stage-3 conflict/CI/base-branch unblocking in Python 3 (plus optional GitHub Actions)
so every ready pull request gets one thorough review from the paired model family and bounded
autonomous pickup before merging, backed by 29 machine-checked Lean 4 proofs and 30,304
exported protocol conformance vectors.

## Lifecycle and bounded 3-stage state machine

1. Every PR body names its author family on an unfenced line of its own:
   `Author-model: claude` or `Author-model: gemini`.
2. **Stage 1 (`cross-reviewed` / `cross-review-failed`):** When the PR is opened ready or
   marked ready against the configured base branch (default `development`), [watch.py](watch.py)
   routes against live GitHub PR state, prepares an ephemeral tokenless read-only shallow
   checkout at the PR's head SHA (removing `.git` and any escaping symlinks), writes the
   portable [cross-review skill](../../desk/skills/cross-review/SKILL.md), PR manifest,
   and per-file `patches/*.patch` context (so large PRs and bulk lockfile/doc deletions never
   hit bundle size limits), and runs a fresh paired reviewer session (`claude` <-> `gemini`)
   in read-only JSON-schema mode (`claude --restricted --tools Read,Grep,Glob`, `agy --sandbox`
   with all write/command/network tools denied and GitHub tokens stripped from its environment).
   `crossreview.py` validates findings against diff hunks, posts inline comments, verifies
   GitHub returned a real review ID, and only then applies `cross-reviewed`.
3. **Review-existence invariant:** `cross-review/threads` and
   [hub-merge-gate.sh](../hub-merge-gate.sh) NEVER pass on a `cross-reviewed` label with zero
   trusted reviews posted since the last stop-label reset. Watch-mode repos must not also run
   `.github/workflows/cross-review.yml` (detected automatically by `watch.py --doctor`).
4. **Zero-finding fast path:** When Stage 1 posts zero findings and zero unresolved review
   threads remain, it applies `cross-reviewed` and sets `cross-review/threads` to `success`
   immediately.
5. **Stage 2 — optional bounded review remediation (`cross-remediated` /
   `cross-remediation-failed`):** When `remediate: true` is enabled in `watch-repos.json`,
   [watch.py](watch.py) discovers reviewed PRs with unresolved review findings and no Stage-2
   stop label (running at most `max_remediations`, default `1`, at a time):
   - **Protected paths blocked:** Stage 2 NEVER invokes an LLM agent (posting one
     escalation comment and applying `cross-remediation-failed` for the operator) whenever a
     PR diff modifies any executable/CI/hook/build-manifest/check-script/cross-review
     protected path (`.github/`, `.githooks/`, `Makefile`, `Cargo.toml`, `package.json`,
     `pyproject.toml`, `go.mod`, `check.sh`, `scripts/check*`, `shared/cross-review/`,
     `third-party-skills/sources.tsv`) OR whenever any unresolved review thread, off-diff
     finding, CodeQL alert, or merge conflict targets any protected path (including
     `AGENTS.md` / `CLAUDE.md`), failing closed on empty-path findings or unannotated CodeQL
     checks. Only in Stage 2, when a PR's protected diff is limited to pure governance docs
     (`AGENTS.md` / `CLAUDE.md`) and every unresolved finding and conflict targets
     non-protected files, may automation fix the non-protected items — while still refusing
     any edit to protected paths, verifying operator-configured check scripts match
     `base_oid`, and keeping `hub-merge-gate.sh` manual-merge on the PR. Stage 3 escalates
     ANY protected PR diff (including `AGENTS.md` / `CLAUDE.md`) or protected CI/CodeQL
     finding directly with `cross-unblock-failed`.
   - **Safe single-pass pickup:** When no executable protected path or protected finding blocks
     Stage 2 and a trusted check command resolves (from operator `check_command` verified against
     `base_oid`, or an unchanged base-branch `scripts/check.sh`, `check.sh`, `tools/check.sh`, or
     `package.json` `check` script — failing fast before calling an LLM when none resolves),
     `crossreview.py` waits while trusted CI/CodeQL checks are pending or GitHub mergeability is
     `UNKNOWN`, then prepares an isolated checkout with a detached git dir (seeded read-only
     from `local_roots` when present, including symlink-stripped offline `.lake` and
     `node_modules` caches plus `merge-base..HEAD` `pr.diff` for deleted-line context). When
     review findings coincide with merge conflicts or required behind-base drift, Stage 2 merges
     `origin/<base>` with `git merge --no-commit --no-ff` (escalating binary, delete/modify,
     or protected-path conflicts directly without calling an LLM), runs one fresh `Author-model`
     session following [/desk:address-review](../../desk/skills/address-review/SKILL.md) with
     GitHub tokens stripped and push/network tools denied, performs a full-tree symlink check
     (exempting only untracked vetted `.venv/bin/python*` interpreter symlinks), conflict-marker
     check, and protected-edit check, deterministically runs the trusted check command, commits
     (`-c commit.gpgsign=false`), fast-forward pushes (never `--force`), posts inline replies,
     resolves every addressed thread (acknowledging off-diff findings), applies
     `cross-remediated`, and flips `cross-review/threads` to `success`.
   - **Manual resolution fallback:** Authors or operators can always fix findings manually
     and run:
     ```sh
     cross-review-resolve <PR>
     # Or when acknowledging off-diff findings:
     cross-review-resolve <PR> --ack-off-diff "Fixed in <sha>"
     ```
     (or `python3 -I scripts/crossreview.py resolve-threads <PR> ...`, or post a PR comment
     containing `Off-diff-ack: <summary>` on its own unfenced line when no local script is
     installed).
6. **Stage 3 — optional bounded post-review unblock (`cross-unblocked` /
   `cross-unblock-failed`):** When `remediate: true` is enabled, review findings are clear
   (zero-finding Stage 1 review or completed `cross-remediated`, never after
   `cross-remediation-failed`), and no Stage-3 stop label is present, [watch.py](watch.py)
   automatically unblocks non-protected PRs that hit merge conflicts (`CONFLICTING`/`DIRTY`),
   required behind-base updates (`mergeStateStatus == "BEHIND"`), failing GitHub Advanced
   Security CodeQL alerts, or failing first-party GitHub Actions CI checks (ignoring untrusted
   third-party apps):
   - **Zero-LLM clean behind-base fast path:** When a PR is cleanly `BEHIND` with no
     conflicts and no failing CI, `crossreview.py` runs `git merge --no-commit --no-ff`
     against `origin/<base>`, runs the trusted check script, commits a real 2-parent merge
     commit, fast-forward pushes (never force-pushing), and applies `cross-unblocked` with
     zero LLM tokens. If the clean merge hits a semantic test/check failure, it hands the
     merged worktree and check tail to the author model inside the same bounded pass.
   - **Conflict & CI resolution:** For merge conflicts and failing trusted CI/CodeQL checks,
     `crossreview.py` merges `origin/<base>` into the detached checkout (fetching full
     ancestry for `git merge-base`), verifies neither PR changes nor conflicts touch protected
     paths, fetches bounded sanitized GitHub Actions annotations/step names/log tails (framed
     as untrusted data), runs one author-model pass, verifies zero leftover conflict markers
     and zero protected-path changes relative to base, runs the trusted check script, creates
     a 2-parent merge commit (or fix commit), fast-forward pushes, and applies
     `cross-unblocked` (or `cross-unblock-failed`).
7. **Bounded termination (potential in `{0, 1, 2, 3}`):** Pushes never re-trigger Stage 1,
   Stage 2, or Stage 3. Once `cross-review-failed` or `cross-remediation-failed` is present —
   or `cross-reviewed` is accompanied by both Stage-2 and Stage-3 stop labels — automatic
   planning always returns `skip`. Removing a stop label as the repository owner is the
   explicit one-shot retry trigger.

## Deployable single-process reconciler (sole runner, zero workflow files in target repos)

Run [watch.py](watch.py) from `project-harness` (on a laptop or server) as the **sole**
review and Stage-2 remediation runner across many repositories and submodules with zero
workflow files, zero self-hosted Actions runners, zero per-repo secrets, and zero REST
`/search/issues` polling:

- **One batched GraphQL sweep (`sweep_open_prs`):** queries up to 25 configured repos per
  HTTP request (`repository { pullRequests(states: [OPEN]) }` + scalar `statusCheckRollup { state }`
  + `rateLimit`), never hitting the Search API secondary rate limit, with adaptive cadence
  (20s active / 60s idle) and exponential backoff with jitter on errors.
- **Lightweight stdlib SQLite WAL state store ([state.py](state.py), `state.db`):** tracks
  open PRs with a change-detection fingerprint (including external CI/CodeQL rollup state),
  skips untouched `ready`/`waiting` PRs with zero extra API calls, keeps PRs with failing or
  pending external CI checks out of `READY TO MERGE`, prunes merged/closed PRs automatically,
  reconciles `cross-review/threads` commit statuses inline, recovers interrupted in-flight
  rows cleanly on restart, and serves instant zero-API-call `cross-review-status` (`--live`
  forces a fresh batched sweep).
- **Disjoint-repo Stage-2 concurrency:** `max_remediations` (e.g. `2`) allows concurrent
  remediation across distinct repositories (still at most 1 active remediation per repo and
  bounded by `max_per_provider`), hydrating local `.lake/packages` and `.lake/build` caches
  read-only for fast incremental Lean builds.

1. Copy [watch.example.json](watch.example.json) to a gitignored config file (such as
   `local/watch-repos.json` locally, or `/etc/cross-review/repos.json` on a server).
2. Ensure all six stop labels exist across configured repositories:
   ```sh
   python3 -I shared/cross-review/watch.py --config local/watch-repos.json --ensure-labels
   ```
3. Check instant fleet status, run host preflight, preview routing, or run one pass:
   ```sh
   cross-review-status            # instant read from state.db (0 GitHub calls)
   cross-review-status --live     # fresh batched GraphQL sweep
   python3 -I shared/cross-review/watch.py --config local/watch-repos.json --doctor
   python3 -I shared/cross-review/watch.py --config local/watch-repos.json --dry-run
   python3 -I shared/cross-review/watch.py --config local/watch-repos.json --once
   ```
   Symlink [bin/cross-review-status](bin/cross-review-status) and
   [bin/cross-review-resolve](bin/cross-review-resolve) to `~/.local/bin/` (done automatically
   by `install-systemd.sh --user`) for zero-flag fleet status and version-matched thread/off-diff
   resolution across every repository.
4. **Deploy on a laptop (`systemd --user`, zero `sudo`) or Linux server (`systemd --system`):**
   installs the single `cross-review-watch.service` unit (`Type=simple`, `KillMode=mixed`,
   `Restart=always`, `StartLimitIntervalSec=0`, adaptive 20s/60s cadence) and retires any
   legacy `cross-review-threads.timer`:
   ```sh
   ./shared/cross-review/deploy/install-systemd.sh --config /abs/path/to/watch-repos.json --user
   # Or on a cloud Linux VM:
   sudo ./shared/cross-review/deploy/install-systemd.sh \
     --config /etc/cross-review/repos.json --env-file /etc/cross-review/env --system
   ```

## Optional per-repository GitHub Actions install (use only on repos NOT watched by `watch.py`)

```sh
cd /path/to/project-harness
./shared/cross-review/setup.sh /path/to/target-repo \
  --base development \
  --gemini-runner "self-hosted,cross-review" \
  --create-labels
```

Do not combine `.github/workflows/cross-review.yml` with `watch.py` on the same repository;
`watch.py --doctor` fails when a watched repo also triggers `cross-review.yml`. In GitHub
Actions, `.github/workflows/cross-review.yml` reads `.github/cross-review.json` and optional
`.github/cross-review-prompt.md` from the trusted base-branch checkout (`--config-dir tool`),
grants write permission to post reviews, and runs `crossreview.py verify-review` in the
`label` job so `cross-reviewed` is never applied unless a trusted review actually landed.

## Merge-safety layers and Lean 4 formal verification

- **Native GitHub server-side blocking (`enforce-branch-protection.sh`):** enforces
  `required_review_thread_resolution: true` and required status check `cross-review/threads`
  via Repository Rulesets, with optional `RepositoryRole` 5 (`Repository Admin`) bypass
  when `--bypass-admin` is passed.
- **Deterministic hub merge gate (`shared/hub-merge-gate.sh`):** blocks autonomous merges
  until `cross-reviewed` is present (whenever `Author-model:` or `--require-cross-review`
  applies, unless `--allow-unreviewed` is passed) and rejects any PR with unresolved review
  threads, `cross-review-failed` / `cross-remediation-failed` / `cross-unblock-failed`,
  merge conflicts / required behind-base / `UNKNOWN` mergeability, or failing/pending
  external CI/CodeQL checks in `statusCheckRollup`.
- **Machine-checked Lean 4 proofs ([lean/](lean/CrossReviewSpec/Proofs.lean)):** 29 theorems
  proving quotient bisimulation over unbounded `Nat` thread/finding counts and raw CI/merge
  flags, stop-label absorption, Stage-2 failure blocking Stage 3, pending-CI/`UNKNOWN`-merge
  waiting, protected-finding non-remediation and non-unblocking alongside protected-diff
  hub-merge blocking, in-flight mutual exclusion, `SIGTERM` non-poisoning and exact dispatch
  recovery, `potential <= 3` bounded 3-stage termination, post-remediation single-pass
  conflict unblock liveness, zero-finding / post-remediation / post-unblock green liveness,
  merge-gate safety, resolution liveness, and hub-merge soundness.
  [ExportVectors.lean](lean/ExportVectors.lean) exports **30,304** differential conformance
  vectors (100% of the eligible idle state space, 100% of active worker states, and all
  ineligible guard boundaries), verified state-by-state against `crossreview.py`, `watch.py`,
  and `shared/hub-merge-gate.sh` in
  `tests/test_formal_conformance.py`.
