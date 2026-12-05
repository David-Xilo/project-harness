"""Differential conformance & formal verification tests against `CrossReviewSpec` (Lean 4).

Verifies 100% state-by-state agreement across all 3,196 Lean-exported vectors in
`shared/cross-review/lean/spec-vectors.json` against:
  1. `crossreview.plan_pr_action` (`allow_failed=False` and `allow_failed=True`)
  2. `crossreview._desired_gate_status` (idle and active worker `pending` phases)
  3. `watch.WorkScheduler` + `watch.plan_daemon_dispatch` (including `fast_items` guard)
  4. `SIGTERM` / `ShutdownInterruptedError` non-poisoning and exact dispatch recovery
  5. `shared/hub-merge-gate.sh` real bash + `jq` evaluation (`--allow-unreviewed` off & on)
Plus unit tests for crash-recovery label healing, `KillMode=mixed`, `--status`, and `--doctor`.
"""

import concurrent.futures
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
LEAN_DIR = ROOT / "shared" / "cross-review" / "lean"
VECTORS_PATH = LEAN_DIR / "spec-vectors.json"
HUB_GATE_SH = ROOT / "shared" / "hub-merge-gate.sh"
INSTALL_SYSTEMD_SH = ROOT / "shared" / "cross-review" / "deploy" / "install-systemd.sh"
STATUS_BIN_SH = ROOT / "shared" / "cross-review" / "bin" / "cross-review-status"


def _load_mod(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


cr = _load_mod("crossreview_formal", ROOT / "shared" / "cross-review" / "crossreview.py")
watch = _load_mod("watch_formal", ROOT / "shared" / "cross-review" / "watch.py")


def _strip_lean_comments(src: str) -> str:
    text = re.sub(r"/-.*?-/", "", src, flags=re.DOTALL)
    return re.sub(r"--[^\n]*", "", text)


def _make_threads(unanswered_n: int, answered_n: int) -> tuple:
    threads = []
    idx = 0
    opener = cr.TrustedComment(
        comment_id="C_OPEN",
        author_login="David-Xilo",
        body="**high**: defect",
        created_at="2026-12-04T10:00:00Z",
        from_cross_review=True,
    )
    reply = cr.TrustedComment(
        comment_id="C_REP",
        author_login="David-Xilo",
        body="**Gemini (author)**: addressed",
        created_at="2026-12-04T10:05:00Z",
        from_cross_review=False,
    )
    for _ in range(unanswered_n):
        idx += 1
        threads.append(
            cr.TrustedThread(
                thread_id=f"T_U_{idx}",
                path="src/lib.py",
                line=idx,
                is_resolved=False,
                opening_comment=opener,
                trusted_replies=(),
            )
        )
    for _ in range(answered_n):
        idx += 1
        threads.append(
            cr.TrustedThread(
                thread_id=f"T_A_{idx}",
                path="src/lib.py",
                line=100 + idx,
                is_resolved=False,
                opening_comment=opener,
                trusted_replies=(reply,),
            )
        )
    return tuple(threads)


def _build_snapshot_and_policy(vec: dict) -> tuple:
    labels: set[str] = set()
    if vec["lblReviewed"]:
        labels.add(cr.LABEL)
    if vec["lblReviewFailed"]:
        labels.add(cr.FAILED)
    if vec["lblRemediated"]:
        labels.add(cr.REMEDIATED)
    if vec["lblRemediationFailed"]:
        labels.add(cr.REMEDIATION_FAILED)

    body = "Summary\n\nAuthor-model: gemini\n" if vec["hasAuthorModel"] else "Manual change\n"
    off_diff = tuple(
        cr.OffDiffFinding(review_id=f"R_{i}", submitted_at="2026-12-04T10:00:00Z", body=f"`a.py` **medium**: item {i}")
        for i in range(vec["unaddressedOffDiff"])
    )
    snap = cr.PrSnapshot(
        repo_slug="David-Xilo/demo",
        number=42,
        title="feat: test vector",
        body=body,
        state="open" if vec["isOpen"] else "closed",
        is_draft=bool(vec["isDraft"]),
        author_login="David-Xilo" if vec["sameRepoOwner"] else "external-user",
        base_ref="development" if vec["baseMatches"] else "other-branch",
        head_ref="gemini/feat-x" if vec["notProtectedHead"] else "main",
        head_sha="a" * 40,
        base_repo="David-Xilo/demo",
        head_repo="David-Xilo/demo" if vec["sameRepoOwner"] else "fork-user/demo",
        mergeable="MERGEABLE",
        diff_lines=12,
        labels=frozenset(labels),
        changed_files=("src/lib.py",),
        last_stage1_unlabeled_at="",
        trusted_reviews_since_reset=frozenset({"claude"}) if vec["trustedReviewPosted"] else frozenset(),
        trusted_threads=_make_threads(vec["unanswered"], vec["answeredUnresolved"]),
        other_unresolved_threads=0,
        off_diff_findings=off_diff,
        live_thread_status=None,
        pr_node_id="PR_kwDO42",
    )
    policy = cr.RepoPolicy(
        repo_slug="David-Xilo/demo",
        expected_owner="David-Xilo",
        base_branch="development",
        remediate_enabled=bool(vec["remediateEnabled"]),
    )
    return snap, policy


def _action_tag(action) -> str:
    if isinstance(action, cr.SkipAction):
        return "skip"
    if isinstance(action, cr.ReviewAction):
        return "review"
    if isinstance(action, cr.FastFinishRemediationAction):
        return "fast_finish_resolve" if action.threads_to_resolve else "fast_finish_clean"
    if isinstance(action, cr.RemediateAction):
        return "remediate"
    raise AssertionError(f"unexpected action {action!r}")


def _gate_tag(state: str, desc: str) -> str:
    if state == "success":
        return "success"
    if state == "failure":
        return "failure"
    if state == "pending":
        return "pending_review" if desc == "Waiting for cross-model review" else "pending_active"
    raise AssertionError(f"unexpected gate status {(state, desc)!r}")


class FormalConformanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.vectors = json.loads(VECTORS_PATH.read_text(encoding="utf-8"))

    def test_lean_proof_sources_free_of_unproven_escapes(self) -> None:
        lean_files = sorted(p for p in LEAN_DIR.rglob("*.lean") if ".lake" not in p.parts)
        self.assertGreaterEqual(len(lean_files), 4)
        for lf in lean_files:
            cleaned = _strip_lean_comments(lf.read_text(encoding="utf-8"))
            for forbidden in ("sorry", "admit", "axiom", "unsafe"):
                self.assertIsNone(
                    re.search(rf"\b{forbidden}\b", cleaned),
                    f"forbidden token {forbidden!r} found in {lf}",
                )

        proofs_src = (LEAN_DIR / "CrossReviewSpec" / "Proofs.lean").read_text(encoding="utf-8")
        expected_theorems = (
            "countClass_fromCount_isPos",
            "planActionNat_eq_quotient",
            "desiredGateStatusNat_eq_quotient",
            "stop_labels_block_automation",
            "in_flight_blocks_all_daemon_dispatch",
            "sigterm_never_poisons_stop_labels",
            "sigterm_after_start_recovers_dispatch",
            "potential_le_two",
            "potential_eq_zero_iff_idleSkip",
            "autonomous_completions_strictly_decrease_potential",
            "gate_success_safety",
            "manual_resolution_achieves_green_even_after_escalation",
            "hub_merge_implies_gate_success_and_clean_labels",
            "stage2_completion_achieves_ready_and_green",
        )
        for thm in expected_theorems:
            self.assertIn(f"theorem {thm}", proofs_src)

    def test_exhaustive_conformance_plan_gate_and_daemon_dispatch(self) -> None:
        self.assertGreaterEqual(len(self.vectors), 3100)
        dummy_target = watch.RepoTarget(repo="David-Xilo/demo", base="development")

        for idx, vec in enumerate(self.vectors):
            snap, policy = _build_snapshot_and_policy(vec)

            # 1. Pure planner (`allow_failed=False` and `allow_failed=True`)
            act_false = _action_tag(cr.plan_pr_action(snap, policy, allow_failed=False))
            act_true = _action_tag(cr.plan_pr_action(snap, policy, allow_failed=True))
            self.assertEqual(act_false, vec["plan"], f"vector #{idx} plan mismatch: {vec}")
            self.assertEqual(act_true, vec["planAllowFailed"], f"vector #{idx} planAllowFailed mismatch: {vec}")

            # 2. Commit status gate (`_desired_gate_status`)
            unresolved = vec["unanswered"] + vec["answeredUnresolved"]
            pr_meta = {
                "labels": snap.labels,
                "body": snap.body,
                "baseRefName": snap.base_ref,
                "isDraft": snap.is_draft,
                "unaddressed_off_diff": vec["unaddressedOffDiff"],
            }
            active_desc = (
                f"{'Reviewing' if vec['worker'] == 'reviewing' else 'Remediating'} via gemini"
                if vec["worker"] != "idle"
                else None
            )
            g_state, g_desc = cr._desired_gate_status(
                unresolved, pr_meta, base="development", active_phase_desc=active_desc
            )
            self.assertEqual(_gate_tag(g_state, g_desc), vec["gate"], f"vector #{idx} gate mismatch: {vec}")

            # 3. Daemon scheduler + `fast_items` dispatch (`plan_daemon_dispatch`)
            sched = watch.WorkScheduler(watch.SchedulerBudget())
            in_flight_item = None
            if vec["worker"] != "idle":
                stage = "review" if vec["worker"] == "reviewing" else "remediate"
                in_flight_item = watch.FleetWorkItem(
                    key=watch.WorkKey(repo_slug="David-Xilo/demo", pr_number=42, stage=stage),
                    target=dummy_target,
                    provider="gemini",
                    reason="active",
                )
                sched.mark_started(in_flight_item)

            disp = watch.plan_daemon_dispatch(sched, snap, policy)
            self.assertEqual(disp, vec["dispatch"], f"vector #{idx} dispatch mismatch: {vec}")

            # 4. SIGTERM interruption recovery (`sigtermDispatch`)
            if in_flight_item is not None:
                sched.mark_finished(in_flight_item, transient_error=False, now_monotonic=10.0)
            after_sig_disp = watch.plan_daemon_dispatch(sched, snap, policy)
            self.assertEqual(
                after_sig_disp, vec["sigtermDispatch"], f"vector #{idx} sigtermDispatch mismatch: {vec}"
            )

    def test_exhaustive_conformance_hub_merge_gate_script(self) -> None:
        projected: dict[tuple, tuple[bool, bool]] = {}
        for vec in self.vectors:
            key = (
                vec["isOpen"],
                vec["isDraft"],
                vec["baseMatches"],
                vec["hasAuthorModel"],
                vec["lblReviewed"],
                vec["lblReviewFailed"],
                vec["lblRemediated"],
                vec["lblRemediationFailed"],
                (vec["unanswered"] + vec["answeredUnresolved"]) > 0,
            )
            expected = (bool(vec["hubMerge"]), bool(vec["hubMergeOverride"]))
            if key in projected:
                self.assertEqual(projected[key], expected)
            else:
                projected[key] = expected

        self.assertGreaterEqual(len(projected), 70)

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            tasks: list[tuple[tuple, bool, Path, bool]] = []
            for idx, (key, (exp_strict, exp_override)) in enumerate(sorted(projected.items())):
                (
                    is_open,
                    is_draft,
                    base_matches,
                    has_author,
                    l_rev,
                    l_rev_fail,
                    l_rem,
                    l_rem_fail,
                    has_unres,
                ) = key
                labels = []
                if l_rev:
                    labels.append({"name": cr.LABEL})
                if l_rev_fail:
                    labels.append({"name": cr.FAILED})
                if l_rem:
                    labels.append({"name": cr.REMEDIATED})
                if l_rem_fail:
                    labels.append({"name": cr.REMEDIATION_FAILED})
                payload = {
                    "state": "OPEN" if is_open else "CLOSED",
                    "isDraft": is_draft,
                    "baseRefName": "development" if base_matches else "other",
                    "headRefOid": "b" * 40,
                    "additions": 10,
                    "deletions": 2,
                    "files": [{"path": "src/feature.py"}],
                    "body": "Summary\n\nAuthor-model: claude\n" if has_author else "Summary\n",
                    "labels": labels,
                    "unresolvedReviewThreads": 2 if has_unres else 0,
                }
                json_path = tmp_dir / f"pr-{idx}.json"
                json_path.write_text(json.dumps(payload), encoding="utf-8")
                tasks.append((key, False, json_path, exp_strict))
                tasks.append((key, True, json_path, exp_override))

            def _eval_one(task: tuple[tuple, bool, Path, bool]) -> None:
                key, allow_unrev, jpath, exp_pass = task
                cmd = [
                    "bash",
                    str(HUB_GATE_SH),
                    "--pr-json",
                    str(jpath),
                    "--base",
                    "development",
                    "--skip-git",
                ]
                if allow_unrev:
                    cmd.append("--allow-unreviewed")
                proc = subprocess.run(cmd, capture_output=True, text=True, timeout=15, check=False)
                if exp_pass:
                    self.assertEqual(
                        proc.returncode,
                        0,
                        f"hub-merge-gate rejected expected PASS for {key} (override={allow_unrev}): {proc.stdout} {proc.stderr}",
                    )
                else:
                    self.assertEqual(
                        proc.returncode,
                        1,
                        f"hub-merge-gate passed expected REJECT for {key} (override={allow_unrev}): {proc.stdout}",
                    )

            with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
                list(pool.map(_eval_one, tasks))

    def test_sigterm_interrupt_leaves_stop_labels_untouched(self) -> None:
        stop_ev = threading.Event()
        stop_ev.set()

        # 1. Stage 2 remediation interrupted by SIGTERM / shutdown_event
        snap, policy = _build_snapshot_and_policy(
            {
                "isOpen": True,
                "isDraft": False,
                "sameRepoOwner": True,
                "baseMatches": True,
                "notProtectedHead": True,
                "hasAuthorModel": True,
                "remediateEnabled": True,
                "lblReviewed": True,
                "lblReviewFailed": False,
                "lblRemediated": False,
                "lblRemediationFailed": False,
                "unanswered": 1,
                "answeredUnresolved": 0,
                "unaddressedOffDiff": 0,
                "trustedReviewPosted": True,
            }
        )
        with (
            mock.patch.object(cr, "_post_remediation_blocked_comment") as mock_comment,
            mock.patch.object(cr, "apply_remediation_label") as mock_label,
        ):
            outcome = cr.remediate_pr(42, policy, snapshot=snap, apply_labels=True, shutdown_event=stop_ev)
            self.assertEqual(outcome.status, "interrupted")
            self.assertEqual(outcome.exit_code, cr.INTERRUPTED_EXIT_CODE)
            mock_comment.assert_not_called()
            mock_label.assert_not_called()

        # 2. Subprocess exit 143 WITHOUT shutdown_event set MUST escalate normally (never loop)
        ws = cr.WorkspaceHandle(
            checkout=ROOT,
            local_repo=None,
            git_common_dir=None,
            check_spec=cr.CheckSpec("exit 143", cr.CheckSource.WATCH_CONFIG, cr.CheckMode.STRICT),
            check_lock_path=None,
            extra_env={},
            injected_cache_links=[],
        )
        with self.assertRaises(cr.RemediationBlockedError):
            cr._run_authoritative_check(ws, shutdown_event=None)

        # Whereas WITH shutdown_event set, exit 143 raises ShutdownInterruptedError
        with self.assertRaises(cr.ShutdownInterruptedError):
            cr._run_authoritative_check(ws, shutdown_event=stop_ev)

    def test_stage2_heals_missing_cross_reviewed_label_on_fast_finish(self) -> None:
        snap, policy = _build_snapshot_and_policy(
            {
                "isOpen": True,
                "isDraft": False,
                "sameRepoOwner": True,
                "baseMatches": True,
                "notProtectedHead": True,
                "hasAuthorModel": True,
                "remediateEnabled": True,
                "lblReviewed": False,
                "lblReviewFailed": False,
                "lblRemediated": False,
                "lblRemediationFailed": False,
                "unanswered": 0,
                "answeredUnresolved": 0,
                "unaddressedOffDiff": 0,
                "trustedReviewPosted": True,
            }
        )
        gh_calls: list[tuple] = []

        def _fake_gh(*args: str, stdin=None) -> str:
            gh_calls.append(args)
            return "{}"

        with (
            mock.patch.object(cr, "gh", side_effect=_fake_gh),
            mock.patch.object(cr, "sync_thread_status", return_value=("success", "All review threads resolved", 0, True)),
        ):
            out = cr.remediate_pr(42, policy, snapshot=snap, apply_labels=True)
            self.assertEqual(out.status, "fast_remediated")

        label_posts = [c for c in gh_calls if c and c[0].endswith("/issues/42/labels")]
        self.assertEqual(len(label_posts), 1)
        self.assertIn(f"labels[]={cr.LABEL}", label_posts[0])
        self.assertIn(f"labels[]={cr.REMEDIATED}", label_posts[0])

        # Concurrent owner label edits (adding cross-review-failed or removing cross-reviewed) block label overwrite
        reviewed_snap, _ = _build_snapshot_and_policy(
            {
                "isOpen": True,
                "isDraft": False,
                "sameRepoOwner": True,
                "baseMatches": True,
                "notProtectedHead": True,
                "hasAuthorModel": True,
                "remediateEnabled": True,
                "lblReviewed": True,
                "lblReviewFailed": False,
                "lblRemediated": False,
                "lblRemediationFailed": False,
                "unanswered": 0,
                "answeredUnresolved": 0,
                "unaddressedOffDiff": 0,
                "trustedReviewPosted": True,
            }
        )
        with mock.patch.object(cr, "gh", return_value=json.dumps({"labels": []})):
            allow, heal = cr._check_remediation_label_guard(
                42, repo_slug="David-Xilo/demo", initial_snap=reviewed_snap, policy=policy
            )
            self.assertFalse(allow)
            self.assertFalse(heal)

        with mock.patch.object(cr, "gh", return_value=json.dumps({"labels": [{"name": cr.FAILED}, {"name": cr.LABEL}]})):
            allow2, _ = cr._check_remediation_label_guard(
                42, repo_slug="David-Xilo/demo", initial_snap=reviewed_snap, policy=policy
            )
            self.assertFalse(allow2)

        with mock.patch.object(
            cr, "gh", return_value=json.dumps({"labels": [{"name": cr.REMEDIATION_FAILED}, {"name": cr.LABEL}]})
        ):
            allow3, _ = cr._check_remediation_label_guard(
                42, repo_slug="David-Xilo/demo", initial_snap=reviewed_snap, policy=policy
            )
            self.assertFalse(allow3)

    def test_status_flush_errors_isolated_and_lock_probe_never_calls_flock(self) -> None:
        from collections import deque
        import fcntl as _fcntl

        # 1. OSError during status.json flush or phase_cb never raises
        with tempfile.TemporaryDirectory() as tmp:
            tracker = watch.ActiveJobTracker(Path(tmp), deque(maxlen=5), dry_run=False)
            with mock.patch.object(watch, "_write_status", side_effect=OSError("disk full")):
                tracker.flush()  # must not raise
            cr._safe_emit_phase(lambda *_a: (_ for _ in ()).throw(OSError("ro fs")), "editing", "a" * 40, "desc")

            # 2. _is_lock_held detects held watcher_lock via kernel /proc/locks AND PID fallback without calling flock
            with watch.watcher_lock(Path(tmp), "watch-daemon.lock"):
                lock_file = Path(tmp) / "watch-daemon.lock"
                with mock.patch.object(_fcntl, "flock", side_effect=AssertionError("read-only probe called flock!")):
                    self.assertTrue(watch._is_lock_held(lock_file))
                    self.assertTrue(watch._is_lock_held(lock_file, flock_inodes=None))
                    with mock.patch.object(watch, "_proc_locks_flock_inodes", return_value=None):
                        self.assertTrue(watch._is_lock_held(lock_file))
            self.assertFalse(watch._is_lock_held(Path(tmp) / "watch-daemon.lock"))

        # 3. System-scope work_dir resolution & systemd unit fallback
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("CROSS_REVIEW_WORK_DIR", None)
            self.assertEqual(
                watch.default_work_dir(Path("/etc/cross-review/repos.json")),
                Path("/var/cache/cross-review"),
            )
        with (
            mock.patch("shutil.which", return_value="/bin/systemctl"),
            mock.patch.object(
                watch,
                "_query_systemd_unit",
                side_effect=lambda *, user_scope: (
                    None
                    if user_scope
                    else {
                        "scope": "system",
                        "systemd_state": "active",
                        "main_pid": 999,
                        "kill_mode": "mixed",
                        "apparmor": "unconfined",
                    }
                ),
            ),
        ):
            sysd = watch._inspect_systemd_daemon()
            self.assertEqual(sysd["scope"], "system")
            self.assertEqual(sysd["systemd_state"], "active")

    def test_commit_and_push_ff_uses_github_signed_graphql_commit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            wt = Path(tmp) / "wt"
            wt.mkdir()
            subprocess.run(["git", "-C", str(wt), "init", "-q"], check=True)
            (wt / "a.txt").write_text("v1\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(wt), "add", "a.txt"], check=True)
            subprocess.run(
                [
                    "git",
                    "-C",
                    str(wt),
                    "-c",
                    "commit.gpgsign=false",
                    "-c",
                    "user.name=t",
                    "-c",
                    "user.email=t@e",
                    "commit",
                    "-q",
                    "-m",
                    "init",
                ],
                check=True,
            )
            head_sha = subprocess.check_output(["git", "-C", str(wt), "rev-parse", "HEAD"], text=True).strip()
            (wt / "a.txt").write_text("v2\n", encoding="utf-8")

            captured_stdin: list[dict] = []

            def _fake_gh(*args: str, stdin: str | None = None) -> str:
                if args[0] == "repos/David-Xilo/project-harness/pulls/23":
                    return json.dumps({"state": "open", "draft": False, "head": {"sha": head_sha}})
                if args[0] == "graphql":
                    assert stdin is not None
                    captured_stdin.append(json.loads(stdin))
                    return json.dumps({"data": {"createCommitOnBranch": {"commit": {"oid": "c" * 40}}}})
                raise AssertionError(f"unexpected gh call: {args}")

            with mock.patch.object(cr, "gh", side_effect=_fake_gh):
                pushed = cr._commit_and_push_ff(
                    wt,
                    repo_slug="David-Xilo/project-harness",
                    pr_number=23,
                    head_ref="feat/signed",
                    expected_head_sha=head_sha,
                    commit_subject="cross-review: signed fix",
                )
            self.assertEqual(pushed, "c" * 40)
            self.assertEqual(len(captured_stdin), 1)
            inp = captured_stdin[0]["variables"]["input"]
            self.assertEqual(inp["expectedHeadOid"], head_sha)
            self.assertEqual(inp["branch"]["branchName"], "feat/signed")
            self.assertEqual(inp["fileChanges"]["additions"][0]["path"], "a.txt")

    def test_worktree_hydrates_target_and_venv_symlinks_and_skips_submodules(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            td = Path(tmp)
            bare = td / "origin.git"
            subprocess.run(["git", "init", "--bare", "-q", str(bare)], check=True)
            anchor = td / "pokersim"
            subprocess.run(["git", "clone", "-q", str(bare), str(anchor)], check=True)
            subprocess.run(["git", "-C", str(anchor), "checkout", "-q", "-b", "development"], check=True)

            (anchor / "AGENTS.md").write_text("# pokersim\n- **Check command:** `./scripts/check.sh`\n", encoding="utf-8")
            (anchor / "Cargo.toml").write_text('[package]\nname = "demo"\nversion = "0.1.0"\n', encoding="utf-8")
            (anchor / "Cargo.lock").write_text("version = 3\n", encoding="utf-8")
            (anchor / "uv.lock").write_text("version = 1\n", encoding="utf-8")
            (anchor / "scripts").mkdir()
            (anchor / "scripts/check.sh").write_text(
                "#!/usr/bin/env bash\nset -euo pipefail\n"
                "test -f target/wasm32-unknown-unknown/release/pokersim_wasm.wasm\n"
                "test -f .venv/bin/pokerkit-runner\n"
                "test -f subpkg/.venv/bin/sub-marker\n"
                "test ! -e submod/.venv\n",
                encoding="utf-8",
            )
            (anchor / "scripts/check.sh").chmod(0o755)
            (anchor / "subpkg").mkdir()
            (anchor / "subpkg/mod.py").write_text("x = 1\n", encoding="utf-8")
            (anchor / "submod").mkdir()
            (anchor / "submod/README.md").write_text("stub\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(anchor), "add", "."], check=True)
            subprocess.run(
                [
                    "git",
                    "-C",
                    str(anchor),
                    "-c",
                    "commit.gpgsign=false",
                    "-c",
                    "user.name=t",
                    "-c",
                    "user.email=t@e",
                    "commit",
                    "-q",
                    "-m",
                    "base",
                ],
                check=True,
            )
            subprocess.run(["git", "-C", str(anchor), "push", "-q", "-u", "origin", "development"], check=True)
            head_sha = subprocess.check_output(["git", "-C", str(anchor), "rev-parse", "HEAD"], text=True).strip()
            subprocess.run(["git", "-C", str(anchor), "push", "-q", "origin", f"{head_sha}:refs/pull/79/head"], check=True)

            # Populate untracked local caches on anchor (+ simulated submodule .git marker)
            wasm_out = anchor / "target" / "wasm32-unknown-unknown" / "release"
            wasm_out.mkdir(parents=True)
            (wasm_out / "pokersim_wasm.wasm").write_bytes(b"\0asm")

            for vroot in (anchor / ".venv", anchor / "subpkg" / ".venv"):
                (vroot / "bin").mkdir(parents=True)
                (vroot / "pyvenv.cfg").write_text("home = /usr/bin\n", encoding="utf-8")
                sp = vroot / "lib" / "python3.12" / "site-packages"
                sp.mkdir(parents=True)
                (sp / "_editable.pth").write_text(f"{anchor.resolve()}/subpkg\n", encoding="utf-8")
                (sp / "pkg_mod.py").write_text("VAL = 1\n", encoding="utf-8")

            runner = anchor / ".venv" / "bin" / "pokerkit-runner"
            runner.write_text(f"#!{anchor.resolve()}/.venv/bin/python\nprint('ok')\n", encoding="utf-8")
            runner.chmod(0o755)
            (anchor / "subpkg" / ".venv" / "bin" / "sub-marker").write_text("ok\n", encoding="utf-8")
            (anchor / "submod" / ".git").write_text("gitdir: ../.git/modules/submod\n", encoding="utf-8")
            (anchor / "submod" / ".venv").mkdir()
            (anchor / "submod" / ".venv" / "pyvenv.cfg").write_text("home = /usr/bin\n", encoding="utf-8")

            base_vec = {
                "isOpen": True,
                "isDraft": False,
                "sameRepoOwner": True,
                "baseMatches": True,
                "notProtectedHead": True,
                "hasAuthorModel": True,
                "remediateEnabled": True,
                "lblReviewed": True,
                "lblReviewFailed": False,
                "lblRemediated": False,
                "lblRemediationFailed": False,
                "unanswered": 1,
                "answeredUnresolved": 0,
                "unaddressedOffDiff": 0,
                "trustedReviewPosted": True,
            }
            snap, policy = _build_snapshot_and_policy(base_vec)
            snap = cr.PrSnapshot(**{**snap.__dict__, "number": 79, "head_sha": head_sha})

            with mock.patch.object(cr, "_repo_git_url", return_value=str(bare)):
                with cr.prepare_remediation_workspace(
                    79, snap, policy, local_repo=anchor, work_dir=td / "work"
                ) as ws:
                    # 1. target is symlinked; .venv is an ISOLATED directory (not a symlink to anchor/.venv!)
                    self.assertTrue((ws.checkout / "target").is_symlink())
                    self.assertTrue((ws.checkout / ".venv").is_dir())
                    self.assertFalse((ws.checkout / ".venv").is_symlink())
                    self.assertFalse((ws.checkout / "submod" / ".venv").exists())

                    # Shebang and editable .pth inside worktree .venv rewrite anchor -> ws.checkout
                    rewritten_shebang = (ws.checkout / ".venv" / "bin" / "pokerkit-runner").read_text(encoding="utf-8")
                    self.assertTrue(rewritten_shebang.startswith(f"#!{ws.checkout}/.venv/bin/python"))
                    rewritten_pth = (
                        ws.checkout / ".venv" / "lib" / "python3.12" / "site-packages" / "_editable.pth"
                    ).read_text(encoding="utf-8")
                    self.assertIn(str(ws.checkout), rewritten_pth)
                    self.assertNotIn(str(anchor.resolve()), rewritten_pth)

                    cr._run_authoritative_check(ws)
                    self.assertEqual(cr._worktree_changed_paths(ws.checkout, ws.injected_cache_links), ())

                    # Wiping or overwriting worktree .venv (e.g. `python -m venv --clear .venv`) leaves anchor/.venv untouched!
                    shutil.rmtree(ws.checkout / ".venv")
                    (ws.checkout / ".venv").mkdir()
                    (ws.checkout / ".venv" / "regenerated.txt").write_text("new\n", encoding="utf-8")
                    self.assertTrue((anchor / ".venv" / "pyvenv.cfg").is_file())
                    self.assertTrue(runner.is_file())

                    # Replacing target symlink with a real directory inside wt_root IS cleaned up by _unlink_injected_caches
                    (ws.checkout / "target").unlink()
                    (ws.checkout / "target").mkdir()
                    (ws.checkout / "target" / "stale.o").write_text("obj\n", encoding="utf-8")

                    # Parent-symlink escape: swapping subpkg into a symlink to anchor/subpkg must NOT rmtree anchor/subpkg/.venv!
                    shutil.rmtree(ws.checkout / "subpkg")
                    (ws.checkout / "subpkg").symlink_to(anchor / "subpkg")

                    cr._unlink_injected_caches(list(ws.injected_cache_links), wt_root=ws.checkout)
                    self.assertFalse((ws.checkout / "target").exists())
                    self.assertFalse((ws.checkout / ".venv").exists())
                    self.assertTrue((wasm_out / "pokersim_wasm.wasm").is_file())
                    self.assertTrue((anchor / "subpkg" / ".venv" / "bin" / "sub-marker").is_file())

            # 2. Lockfile mismatch on PR branch skips stale target and .venv hydration
            pr_clone = td / "pr-bump"
            subprocess.run(["git", "clone", "-q", "-b", "development", str(bare), str(pr_clone)], check=True)
            (pr_clone / "Cargo.lock").write_text("version = 4\n", encoding="utf-8")
            (pr_clone / "uv.lock").write_text("version = 2\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(pr_clone), "add", "Cargo.lock", "uv.lock"], check=True)
            subprocess.run(
                [
                    "git",
                    "-C",
                    str(pr_clone),
                    "-c",
                    "commit.gpgsign=false",
                    "-c",
                    "user.name=t",
                    "-c",
                    "user.email=t@e",
                    "commit",
                    "-q",
                    "-m",
                    "bump locks",
                ],
                check=True,
            )
            bumped_sha = subprocess.check_output(["git", "-C", str(pr_clone), "rev-parse", "HEAD"], text=True).strip()
            subprocess.run(["git", "-C", str(pr_clone), "push", "-q", "origin", f"{bumped_sha}:refs/pull/80/head"], check=True)
            snap_bumped = cr.PrSnapshot(**{**snap.__dict__, "number": 80, "head_sha": bumped_sha})

            with mock.patch.object(cr, "_repo_git_url", return_value=str(bare)):
                with cr.prepare_remediation_workspace(
                    80, snap_bumped, policy, local_repo=anchor, work_dir=td / "work2"
                ) as ws_bumped:
                    self.assertFalse((ws_bumped.checkout / "target").exists())
                    self.assertFalse((ws_bumped.checkout / ".venv").exists())
                    self.assertNotIn("CARGO_TARGET_DIR", ws_bumped.extra_env)

    def test_install_systemd_uses_killmode_mixed_and_apparmor_safe_user_unit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "watch-repos.json"
            cfg.write_text(json.dumps({"owner": "David-Xilo", "repos": ["David-Xilo/demo"]}), encoding="utf-8")

            user_out = subprocess.run(
                ["bash", str(INSTALL_SYSTEMD_SH), "--config", str(cfg), "--user", "--dry-run"],
                capture_output=True,
                text=True,
                check=True,
            ).stdout
            self.assertIn("KillMode=mixed", user_out)
            self.assertIn("TimeoutStopSec=1500", user_out)
            self.assertNotIn("PrivateTmp=true", user_out)
            self.assertNotIn("NoNewPrivileges=true", user_out)

            sys_out = subprocess.run(
                ["bash", str(INSTALL_SYSTEMD_SH), "--config", str(cfg), "--system", "--dry-run"],
                capture_output=True,
                text=True,
                check=True,
            ).stdout
            self.assertIn("KillMode=mixed", sys_out)
            self.assertIn("PrivateTmp=true", sys_out)
            self.assertIn("NoNewPrivileges=true", sys_out)

    def test_watch_status_and_doctor_cli_offline(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            repo_dir = tmp_path / "demo"
            repo_dir.mkdir()
            subprocess.run(["git", "-C", str(repo_dir), "init", "-q"], check=True)
            subprocess.run(
                ["git", "-C", str(repo_dir), "remote", "add", "origin", "https://github.com/David-Xilo/demo.git"],
                check=True,
            )
            (repo_dir / "AGENTS.md").write_text("# demo\n- **Check command:** `python3 --version`\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(repo_dir), "add", "AGENTS.md"], check=True)
            subprocess.run(
                [
                    "git",
                    "-C",
                    str(repo_dir),
                    "-c",
                    "commit.gpgsign=false",
                    "-c",
                    "user.name=t",
                    "-c",
                    "user.email=t@e",
                    "commit",
                    "-q",
                    "-m",
                    "init",
                ],
                check=True,
            )

            cfg_file = tmp_path / "watch-repos.json"
            cfg_file.write_text(
                json.dumps(
                    {
                        "owner": "David-Xilo",
                        "local_roots": [str(tmp_path)],
                        "repos": [{"repo": "David-Xilo/demo", "base": "development"}],
                    }
                ),
                encoding="utf-8",
            )
            work_dir = tmp_path / "work"
            work_dir.mkdir()
            (work_dir / "status.json").write_text(
                json.dumps(
                    {
                        "timestamp": "2026-12-04T21:00:00Z",
                        "mode": "daemon",
                        "in_flight": [],
                        "recent_results": [{"repo": "David-Xilo/demo", "pr": 7, "stage": "remediate", "status": "remediated", "duration_s": 12.3}],
                    }
                ),
                encoding="utf-8",
            )

            # 1. `watch.py --status --offline --json`
            rc = watch.main(["watch.py", "--config", str(cfg_file), "--work-dir", str(work_dir), "--status", "--offline", "--json"])
            self.assertEqual(rc, 0)

            # 2. Wrapper script `bin/cross-review-status --offline --json`
            env = dict(os.environ, CROSS_REVIEW_CONFIG=str(cfg_file), CROSS_REVIEW_WORK_DIR=str(work_dir))
            wrap = subprocess.run(
                ["bash", str(STATUS_BIN_SH), "--offline", "--json"],
                env=env,
                capture_output=True,
                text=True,
                check=True,
            )
            parsed = json.loads(wrap.stdout)
            self.assertEqual(len(parsed["recent_results"]), 1)
            self.assertEqual(parsed["recent_results"][0]["pr"], 7)

            # 3. `run_doctor` offline with stubbed CLIs
            fake_bin = tmp_path / "bin"
            fake_bin.mkdir()
            for tool, flags in (
                ("gh", "auth status"),
                ("claude", "--json-schema --permission-mode"),
                ("agy", "--json-schema --mode"),
            ):
                script = fake_bin / tool
                script.write_text(f"#!/usr/bin/env bash\necho '{flags}'\nexit 0\n", encoding="utf-8")
                script.chmod(0o755)
            with mock.patch.dict(
                os.environ,
                {"PATH": f"{fake_bin}{os.pathsep}{os.environ.get('PATH', '')}", "GH": str(fake_bin / "gh")},
            ):
                cfg_obj = watch.load_watch_config(cfg_file)
                doc = watch.run_doctor(cfg_obj, work_dir, offline=True)
                by_name = {c["name"]: c for c in doc["checks"]}
                self.assertEqual(by_name["gh_cli"]["status"], "ok")
                self.assertEqual(by_name["claude_cli"]["status"], "ok")
                self.assertEqual(by_name["agy_cli"]["status"], "ok")
                self.assertEqual(by_name["repo_check_specs"]["status"], "ok")


if __name__ == "__main__":
    unittest.main()
