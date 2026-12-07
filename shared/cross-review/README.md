# Cross-Model Pull Request Review

Read-only cross-model pull request review plus optional bounded Stage-2 author remediation
in Python 3 (plus optional GitHub Actions) so every ready pull request gets one thorough
review from the paired model family and optional single-pass author pickup before merging,
backed by an exhaustive Lean 4 formal proof over all 12,288 protocol states.

## Lifecycle and bounded 2-stage state machine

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
5. **Stage 2 — optional bounded author remediation (`cross-remediated` /
   `cross-remediation-failed`):** When `remediate: true` is enabled in `watch-repos.json`,
   [watch.py](watch.py) discovers reviewed PRs with unresolved findings and no Stage-2 stop
   label (running at most `max_remediations`, default `1`, at a time):
   - **Protected paths blocked:** Any PR touching protected governance, CI, hook,
     build-manifest, check-script, or cross-review paths (`AGENTS.md`, `CLAUDE.md`,
     `.github/`, `.githooks/`, `Makefile`, `Cargo.toml`, `package.json`, `pyproject.toml`,
     `go.mod`, `check.sh`, `scripts/check*`, `shared/cross-review/`) NEVER invokes an LLM
     remediation agent — `watch.py` posts one concise escalation comment and applies
     `cross-remediation-failed` for the operator.
   - **Safe single-pass pickup:** For non-protected PRs, `crossreview.py` prepares a
     self-contained isolated checkout (seeded read-only from `local_roots` when present,
     including offline `.lake/packages` caches), runs one fresh `Author-model` session
     following [/desk:address-review](../../desk/skills/address-review/SKILL.md) with GitHub
     tokens stripped and push/network tools denied, verifies no protected paths or escaping
     symlinks were touched, deterministically runs the trusted base-branch check script,
     commits (`-c commit.gpgsign=false`), fast-forward pushes (never `--force`), posts
     inline replies, resolves every addressed thread (acknowledging off-diff findings),
     applies `cross-remediated`, and flips `cross-review/threads` to `success` — stopping
     for the operator to merge.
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
6. **Bounded termination (potential in `{0, 1, 2}`):** Pushes never re-trigger Stage 1 or
   Stage 2. Once `cross-review-failed` is present — or `cross-reviewed` is accompanied by
   `cross-remediated` or `cross-remediation-failed` — automatic planning always returns
   `skip`. Removing a stop label as the repository owner is the explicit one-shot retry
   trigger.

## Deployable watcher mode (sole runner, zero workflow files in target repos)

Run [watch.py](watch.py) from `project-harness` (on a laptop or server) as the **sole**
review runner across many repositories and submodules with zero workflow files, zero
self-hosted Actions runners, zero per-repo secrets, and zero build-cache dependencies
(ephemeral shallow read-only checkouts are deleted immediately after each review):

1. Copy [watch.example.json](watch.example.json) to a gitignored config file (such as
   `local/watch-repos.json` locally, or `/etc/cross-review/repos.json` on a server).
2. Ensure both stop labels exist across configured repositories:
   ```sh
   python3 -I shared/cross-review/watch.py --config local/watch-repos.json --ensure-labels
   ```
3. Check live fleet status, run host preflight, preview routing, or run one pass:
   ```sh
   cross-review-status
   python3 -I shared/cross-review/watch.py --config local/watch-repos.json --doctor
   python3 -I shared/cross-review/watch.py --config local/watch-repos.json --dry-run
   python3 -I shared/cross-review/watch.py --config local/watch-repos.json --once
   ```
   Symlink [bin/cross-review-status](bin/cross-review-status) and
   [bin/cross-review-resolve](bin/cross-review-resolve) to `~/.local/bin/` (done automatically
   by `install-systemd.sh --user`) for zero-flag fleet status and version-matched thread/off-diff
   resolution across every repository.
4. **Deploy on a laptop (`systemd --user`, zero `sudo`) or Linux server (`systemd --system`):**
   installs `cross-review-watch.service` (`Type=simple`, `KillMode=mixed`, `Restart=always`,
   `StartLimitIntervalSec=0`, 20s poll interval with per-provider `flock` slot pools and
   round-robin repo fairness) plus an independent `cross-review-threads.timer` (20s
   thread-status sync):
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
  threads or `cross-review-failed`.
- **Exhaustive Lean 4 proofs ([lean/](lean/CrossReviewSpec/Proofs.lean)):** proves quotient
  bisimulation over unbounded `Nat` thread/finding counts, stop-label absorption,
  protected-path non-remediation, in-flight mutual exclusion, `SIGTERM` non-poisoning and
  exact dispatch recovery, `potential <= 2` bounded 2-stage termination, zero-finding and
  post-remediation green liveness, merge-gate safety, resolution liveness, and hub-merge
  soundness. [ExportVectors.lean](lean/ExportVectors.lean) exports all **12,288** states of
  `PrState` (100% of the finite state space), verified state-by-state against
  `crossreview.py`, `watch.py`, and `shared/hub-merge-gate.sh` in
  `tests/test_formal_conformance.py`.
