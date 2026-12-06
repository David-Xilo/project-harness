# Cross-Model Pull Request Review

Zero-tool cross-model pull request verification in Python 3 (plus optional GitHub Actions)
so every ready pull request gets one read-only review from the paired model family before
merging, backed by an exhaustive Lean 4 formal proof over all 4,096 protocol states.

## Lifecycle and monotone 2-label state machine

1. Every PR body names its author family on an unfenced line of its own:
   `Author-model: claude` or `Author-model: gemini`.
2. **Stage 1 (`cross-reviewed` / `cross-review-failed`):** When the PR is opened ready or
   marked ready against the configured base branch (default `development`), [watch.py](watch.py)
   (or `.github/workflows/cross-review.yml`) routes against live GitHub PR state, bundles
   the PR metadata, repository rule files (`AGENTS.md`, `CLAUDE.md`, `extra_rule_files`),
   unified diff, and changed text files directly from the GitHub API (zero git clones or
   worktrees), and runs the paired reviewer (`claude` <-> `gemini`) in single-turn
   zero-tool JSON-schema mode (`claude --tools ""`, `agy` with all tools explicitly denied
   in `--settings`).
3. **Zero-finding fast path:** When Stage 1 posts zero findings and zero unresolved review
   threads remain, it applies `cross-reviewed` and sets `cross-review/threads` to `success`
   immediately.
4. **Findings and author resolution:** When Stage 1 posts inline or off-diff findings, it
   applies `cross-reviewed` and sets `cross-review/threads` to `failure`. The author (or
   operator) addresses each finding in a real checkout, replies inline, and runs:
   ```sh
   cross-review-resolve <PR>
   # Or when acknowledging off-diff findings:
   cross-review-resolve <PR> --ack-off-diff "Fixed in <sha>"
   ```
   (or `python3 -I scripts/crossreview.py resolve-threads <PR> ...` in repositories that commit
   the script). When no local script is installed (zero-file repos, cloud containers, or the
   GitHub Web UI), posting a PR comment containing `Off-diff-ack: <summary>` on its own
   unfenced line clears off-diff findings on the next thread-status sync. Both paths flip
   `cross-review/threads` to `success`.
5. **Bounded termination (potential in `{0, 1}`):** Pushes never re-trigger review. Once
   `cross-reviewed` or `cross-review-failed` is present, automatic planning always returns
   `skip`. Removing `cross-review-failed` (or `cross-reviewed`) as the repository owner is
   the explicit one-shot retry trigger.

## Deployable watcher mode (zero files or git clones in target repos)

Run [watch.py](watch.py) from `project-harness` (on a laptop or server) to supervise many
repositories and submodules with zero workflow files, zero self-hosted Actions runners,
zero per-repo secrets, and zero local checkout or build-cache dependencies:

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
   installs `cross-review-watch.service` (`Type=simple`, `KillMode=mixed` non-blocking
   daemon with per-provider `flock` slot pools and round-robin repo fairness) plus an
   independent `cross-review-threads.timer` (30s thread-status sync):
   ```sh
   ./shared/cross-review/deploy/install-systemd.sh --config /abs/path/to/watch-repos.json --user
   # Or on a cloud Linux VM:
   sudo ./shared/cross-review/deploy/install-systemd.sh \
     --config /etc/cross-review/repos.json --env-file /etc/cross-review/env --system
   ```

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
  bisimulation over unbounded `Nat` thread/finding counts, stop-label absorption, in-flight
  mutual exclusion, `SIGTERM` non-poisoning and exact dispatch recovery, `potential <= 1`
  single-round termination, zero-finding green liveness, merge-gate safety, resolution
  liveness, and hub-merge soundness. [ExportVectors.lean](lean/ExportVectors.lean) exports
  all **4,096** states of `PrState` (100% of the finite state space), verified state-by-state
  against `crossreview.py`, `watch.py`, and `shared/hub-merge-gate.sh` in
  `tests/test_formal_conformance.py`.
