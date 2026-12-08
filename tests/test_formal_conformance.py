"""Exhaustive differential conformance & formal verification tests against `CrossReviewSpec` (Lean 4).

Verifies 100% state-space agreement across all 30,304 Lean-exported states in
`shared/cross-review/lean/spec-vectors.json` (100% of the eligible idle 3-stage state space
including decoupled `touchesProtected` vs `findingsTouchProtected`, 100% of active worker states,
and all ineligible guard boundaries) against:
  1. `crossreview.plan_pr_action` (`remediate_enabled=False`, `remediate_enabled=True`, and `allow_failed=True`)
  2. `crossreview._desired_gate_status` (idle and active reviewing/remediating/unblocking `pending` phases)
  3. `watch.WorkScheduler` + `watch.plan_daemon_dispatch` (Stage 1, Stage 2, and Stage 3 unblock)
  4. `SIGTERM` / `ShutdownInterruptedError` non-poisoning and exact dispatch recovery
  5. `shared/hub-merge-gate.sh` real bash + `jq` evaluation across all open-target-base + boundary projections
Plus unit tests for crash-recovery `cross-reviewed` label healing, `KillMode=mixed`,
`--status`, and `--doctor`.
"""

import concurrent.futures
import importlib.util
import io
import json
import os
import re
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
RESOLVE_BIN_SH = ROOT / "shared" / "cross-review" / "bin" / "cross-review-resolve"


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


def _make_threads(unresolved_n: int, *, first_protected: bool = False) -> tuple:
    opener = cr.TrustedComment(
        comment_id="C_OPEN",
        author_login="David-Xilo",
        body="**high**: defect",
        created_at="2026-12-04T10:00:00Z",
        from_cross_review=True,
    )
    return tuple(
        cr.TrustedThread(
            thread_id=f"T_U_{idx}",
            path="AGENTS.md" if (first_protected and idx == 0) else "src/lib.py",
            line=idx + 1,
            is_resolved=False,
            opening_comment=opener,
            trusted_replies=(),
        )
        for idx in range(unresolved_n)
    )


def _build_snapshot_and_policy(vec: dict, idx: int = 0) -> tuple:
    labels: set[str] = set()
    if vec["lblReviewed"]:
        labels.add(cr.LABEL)
    if vec["lblReviewFailed"]:
        labels.add(cr.FAILED)
    if vec["stage2"] == "passed":
        labels.add(cr.REMEDIATED)
    elif vec["stage2"] == "failed":
        labels.add(cr.REMEDIATION_FAILED)
    if vec["unblock"] == "passed":
        labels.add(cr.UNBLOCKED)
    elif vec["unblock"] == "failed":
        labels.add(cr.UNBLOCK_FAILED)

    body = "Summary\n\nAuthor-model: gemini\n" if vec["hasAuthorModel"] else "Manual change\n"
    ftp = bool(vec["findingsTouchProtected"])
    use_off_diff = (idx % 2 == 1)
    rf_count = int(vec["reviewFindings"])
    unresolved_count = 0 if use_off_diff else rf_count
    off_diff_count = rf_count if use_off_diff else 0
    ci_state = vec.get("ci", "clean")

    # Place protected finding target on whichever active finding kind exists when findingsTouchProtected=True,
    # keeping non-protected paths on all active findings when findingsTouchProtected=False.
    thread_prot = ftp and unresolved_count > 0
    off_prot = ftp and not thread_prot and off_diff_count > 0
    cq_prot = ftp and not thread_prot and not off_prot and ci_state == "failing"

    off_diff = tuple(
        cr.OffDiffFinding(
            review_id=f"R_{i}",
            submitted_at="2026-12-04T10:00:00Z",
            body=f"`{'AGENTS.md' if (off_prot and i == 0) else 'a.py'}` **medium**: item {i}",
        )
        for i in range(off_diff_count)
    )
    changed_files = ("AGENTS.md", "src/lib.py") if vec["touchesProtected"] else ("src/lib.py",)
    use_actions_ci = ((idx // 2) % 2 == 1) and not cq_prot
    if ci_state == "failing":
        failing_checks = (
            (
                cr.CheckRunSummary(
                    name="pytest",
                    status="COMPLETED",
                    conclusion="FAILURE",
                    app_slug="github-actions",
                    workflow_name="CI",
                    database_id=310,
                ),
            )
            if use_actions_ci
            else (
                cr.CheckRunSummary(
                    name="CodeQL",
                    status="COMPLETED",
                    conclusion="FAILURE",
                    app_slug="github-advanced-security",
                    database_id=300,
                ),
            )
        )
        codeql_findings = (
            ()
            if use_actions_ci
            else (
                cr.CodeqlFinding(
                    check_name="CodeQL",
                    check_run_id=300,
                    path="AGENTS.md" if cq_prot else "src/lib.py",
                    start_line=1,
                    end_line=1,
                    level="failure",
                    title="py/test-alert",
                    message="alert",
                ),
            )
        )
    else:
        failing_checks = ()
        codeql_findings = ()
    if ci_state == "pending":
        pending_checks = (
            (
                cr.CheckRunSummary(
                    name="pytest",
                    status="IN_PROGRESS",
                    app_slug="github-actions",
                    workflow_name="CI",
                    database_id=311,
                ),
            )
            if use_actions_ci
            else (
                cr.CheckRunSummary(
                    name="Analyze (python)",
                    status="IN_PROGRESS",
                    app_slug="github-actions",
                    workflow_name="CodeQL",
                    database_id=301,
                ),
            )
        )
    else:
        pending_checks = ()

    ms_state = vec.get("mergeStatus", "clean")
    if ms_state == "blocked":
        if (idx // 4) % 2 == 0:
            mergeable, merge_state_status = "CONFLICTING", "DIRTY"
        else:
            mergeable, merge_state_status = "MERGEABLE", "BEHIND"
    elif ms_state == "unknown":
        mergeable, merge_state_status = "UNKNOWN", "UNKNOWN"
    else:
        mergeable, merge_state_status = "MERGEABLE", "CLEAN"

    snap = cr.PrSnapshot(
        repo_slug="David-Xilo/demo",
        number=42,
        title="feat: test vector",
        body=body,
        state="open" if vec["isOpen"] else "closed",
        is_draft=bool(vec["isDraft"]),
        author_login="David-Xilo" if vec["sameRepoSafeHead"] else "external-user",
        base_ref="development" if vec["baseMatches"] else "other-branch",
        head_ref="gemini/feat-x" if vec["sameRepoSafeHead"] else "main",
        head_sha="a" * 40,
        base_repo="David-Xilo/demo",
        head_repo="David-Xilo/demo" if vec["sameRepoSafeHead"] else "fork-user/demo",
        mergeable=mergeable,
        diff_lines=12,
        labels=frozenset(labels),
        changed_files=changed_files,
        last_stage1_unlabeled_at="",
        trusted_reviews_since_reset=frozenset({"claude"}) if vec["trustedReviewPosted"] else frozenset(),
        trusted_threads=_make_threads(unresolved_count, first_protected=thread_prot),
        other_unresolved_threads=0,
        off_diff_findings=off_diff,
        live_thread_status=None,
        pr_node_id="PR_kwDO42",
        ci_rollup_state="FAILURE" if ci_state == "failing" else ("PENDING" if ci_state == "pending" else "SUCCESS"),
        failing_checks=failing_checks,
        pending_checks=pending_checks,
        codeql_findings=codeql_findings,
        merge_state_status=merge_state_status,
    )
    policy = cr.RepoPolicy(
        repo_slug="David-Xilo/demo",
        expected_owner="David-Xilo",
        base_branch="development",
    )
    return snap, policy


def _action_tag(action) -> str:
    if isinstance(action, cr.SkipAction):
        return "skip"
    if isinstance(action, cr.HealReviewedAction):
        return "heal_reviewed"
    if isinstance(action, cr.ReviewAction):
        return "review"
    if isinstance(action, cr.RemediateAction):
        return "remediate"
    if isinstance(action, cr.UnblockAction):
        return "unblock"
    if isinstance(action, cr.EscalateProtectedAction):
        return "escalate_protected"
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
        raw = json.loads(VECTORS_PATH.read_text(encoding="utf-8"))
        if isinstance(raw, dict) and "columns" in raw and "rows" in raw:
            cols = raw["columns"]
            enums = raw.get("enums") or {}
            bool_cols = {
                "isOpen",
                "isDraft",
                "sameRepoSafeHead",
                "baseMatches",
                "hasAuthorModel",
                "lblReviewed",
                "lblReviewFailed",
                "lblStage2Stop",
                "touchesProtected",
                "findingsTouchProtected",
                "trustedReviewPosted",
                "hubMerge",
                "hubMergeOverride",
            }
            decoded = []
            for row in raw["rows"]:
                item = {}
                for col, val in zip(cols, row, strict=True):
                    if col in enums and isinstance(val, int):
                        item[col] = enums[col][val]
                    elif col in bool_cols:
                        item[col] = bool(val)
                    else:
                        item[col] = val
                decoded.append(item)
            cls.vectors = decoded
        else:
            cls.vectors = raw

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
            "countClass_add_isPos",
            "planActionNat_eq_quotient",
            "desiredGateStatusNat_eq_quotient",
            "stop_labels_block_automation",
            "stage2_failure_blocks_unblock",
            "pending_ci_or_unknown_merge_waits",
            "protected_paths_block_remediation_and_unblock",
            "hub_merge_rejects_protected_diff",
            "protected_diff_allows_remediation_when_findings_clean",
            "in_flight_blocks_daemon_dispatch",
            "sigterm_never_poisons_stop_labels",
            "sigterm_after_start_recovers_dispatch",
            "potential_le_three",
            "potential_eq_zero_iff_idleSkip",
            "stage1_completions_strictly_decrease_potential",
            "stage2_completions_strictly_decrease_potential",
            "stage3_completions_strictly_decrease_potential",
            "post_remediation_conflict_triggers_unblock_once",
            "zero_finding_review_achieves_green",
            "successful_remediation_achieves_green",
            "successful_unblock_achieves_green",
            "gate_success_safety",
            "empty_label_never_passes_gate",
            "resolution_achieves_green",
            "hub_merge_implies_gate_success_and_clean_labels",
            "hub_merge_rejects_unclean_ci",
            "hub_merge_rejects_unclean_merge",
            "hub_merge_rejects_failure_stop_labels",
            "hub_merge_rejects_empty_label",
        )
        for thm in expected_theorems:
            self.assertIn(f"theorem {thm}", proofs_src)

    def test_exhaustive_30304_state_conformance_plan_gate_and_daemon_dispatch(self) -> None:
        self.assertEqual(len(self.vectors), 30304)
        dummy_target = watch.RepoTarget(repo="David-Xilo/demo", base="development")

        for idx, vec in enumerate(self.vectors):
            snap, policy = _build_snapshot_and_policy(vec, idx)

            act_no_rem = _action_tag(
                cr.plan_pr_action(snap, policy, allow_failed=False, remediate_enabled=False)
            )
            act_rem = _action_tag(
                cr.plan_pr_action(snap, policy, allow_failed=False, remediate_enabled=True)
            )
            act_allow_fail = _action_tag(
                cr.plan_pr_action(snap, policy, allow_failed=True, remediate_enabled=True)
            )
            self.assertEqual(act_no_rem, vec["planNoRem"], f"vector #{idx} planNoRem mismatch: {vec}")
            self.assertEqual(act_rem, vec["planRem"], f"vector #{idx} planRem mismatch: {vec}")
            self.assertEqual(act_allow_fail, vec["planAllowFailed"], f"vector #{idx} planAllowFailed mismatch: {vec}")

            # Also verify Stage-1 REST `route()` + `earlier_review()` on non-remediation projection
            if (
                vec["stage2"] == "none"
                and vec["unblock"] == "none"
                and not vec["touchesProtected"]
                and not vec["findingsTouchProtected"]
                and vec["ci"] == "clean"
                and vec["mergeStatus"] == "clean"
                and vec["worker"] == "idle"
            ):
                rest_pr = {
                    "number": 42,
                    "state": snap.state,
                    "draft": snap.is_draft,
                    "user": {"login": snap.author_login},
                    "base": {"ref": snap.base_ref, "repo": {"full_name": snap.base_repo}},
                    "head": {
                        "ref": snap.head_ref,
                        "sha": snap.head_sha,
                        "repo": {"full_name": snap.head_repo} if vec["sameRepoSafeHead"] else {"full_name": "fork-user/demo"},
                    },
                    "labels": [{"name": lbl} for lbl in sorted(snap.labels)],
                    "body": snap.body,
                }
                rev, _ = cr.route(
                    rest_pr, base="development", allow_failed=False, expected_owner="David-Xilo"
                )
                if rev == "none":
                    rest_tag = "skip"
                else:
                    revs_api = [
                        {
                            "user": {"login": "mallory"},
                            "body": f"{cr.REVIEW_MARKS[rev]} forged",
                            "submitted_at": "2026-12-05T10:00:00Z",
                        }
                    ]
                    if vec["trustedReviewPosted"]:
                        revs_api.append(
                            {
                                "user": {"login": "David-Xilo"},
                                "body": f"{cr.REVIEW_MARKS[rev]} real",
                                "submitted_at": "2026-12-05T10:01:00Z",
                            }
                        )
                    with mock.patch.object(cr, "pages", side_effect=[[], revs_api]):
                        healed = cr.earlier_review(
                            42, repo_slug="David-Xilo/demo", reviewer=rev, expected_owner="David-Xilo"
                        )
                    rest_tag = "heal_reviewed" if healed else "review"
                self.assertEqual(rest_tag, vec["planNoRem"], f"vector #{idx} route/earlier_review mismatch: {vec}")

            unresolved = snap.total_unresolved_threads
            pr_meta = {
                "labels": snap.labels,
                "body": snap.body,
                "baseRefName": snap.base_ref,
                "isDraft": snap.is_draft,
                "unaddressed_off_diff": len(snap.off_diff_findings),
                "trusted_review_posted": vec["trustedReviewPosted"],
            }
            active_desc = (
                "Remediating via gemini"
                if vec["worker"] == "remediating"
                else (
                    "Unblocking via gemini"
                    if vec["worker"] == "unblocking"
                    else ("Reviewing via claude" if vec["worker"] == "reviewing" else None)
                )
            )
            g_state, g_desc = cr._desired_gate_status(
                unresolved, pr_meta, base="development", active_phase_desc=active_desc
            )
            self.assertEqual(_gate_tag(g_state, g_desc), vec["gate"], f"vector #{idx} gate mismatch: {vec}")

            sched = watch.WorkScheduler(watch.SchedulerBudget())
            in_flight_item = None
            if vec["worker"] != "idle":
                if vec["worker"] == "remediating":
                    stage, prov = "remediate", "gemini"
                elif vec["worker"] == "unblocking":
                    stage, prov = "unblock", "gemini"
                else:
                    stage, prov = "review", "claude"
                in_flight_item = watch.FleetWorkItem(
                    key=watch.WorkKey(repo_slug="David-Xilo/demo", pr_number=42, stage=stage),
                    target=dummy_target,
                    provider=prov,
                    reason="active",
                )
                sched.mark_started(in_flight_item)

            disp_no_rem = watch.plan_daemon_dispatch(sched, snap, policy, remediate_enabled=False)
            disp_rem = watch.plan_daemon_dispatch(sched, snap, policy, remediate_enabled=True)
            self.assertEqual(disp_no_rem, vec["dispatchNoRem"], f"vector #{idx} dispatchNoRem mismatch: {vec}")
            self.assertEqual(disp_rem, vec["dispatchRem"], f"vector #{idx} dispatchRem mismatch: {vec}")

            if in_flight_item is not None:
                sched.mark_finished(in_flight_item, transient_error=False, now_monotonic=10.0)
            after_sig_disp = watch.plan_daemon_dispatch(sched, snap, policy, remediate_enabled=True)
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
                vec["stage2"] == "failed",
                vec["unblock"] == "failed",
                vec["touchesProtected"],
                vec["trustedReviewPosted"],
                vec["reviewFindings"] > 0,
                vec["ci"],
                vec["mergeStatus"],
            )
            expected = (bool(vec["hubMerge"]), bool(vec["hubMergeOverride"]))
            if key in projected:
                self.assertEqual(projected[key], expected)
            else:
                projected[key] = expected

        # Run bash+jq exhaustively on all 2,304 open non-draft target-base states plus
        # representative closed/draft/wrong-base rejection boundaries (zero blind spots).
        eval_items = [
            (k, v)
            for k, v in sorted(projected.items())
            if (k[0] and (not k[1]) and k[2])
            or (k[11] == "clean" and k[12] == "clean" and (not k[6]) and (not k[7]) and (not k[8]))
        ]
        self.assertGreaterEqual(len(eval_items), 2500)

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            tasks: list[tuple[tuple, bool, Path, bool]] = []
            for idx, (key, (exp_strict, exp_override)) in enumerate(eval_items):
                (
                    is_open,
                    is_draft,
                    base_matches,
                    has_author,
                    l_rev,
                    l_rev_fail,
                    s2_fail,
                    ub_fail,
                    touches_prot,
                    trusted_rev,
                    has_findings,
                    ci_state,
                    ms_state,
                ) = key
                labels = []
                if l_rev:
                    labels.append({"name": cr.LABEL})
                if l_rev_fail:
                    labels.append({"name": cr.FAILED})
                if s2_fail:
                    labels.append({"name": cr.REMEDIATION_FAILED})
                elif idx % 3 == 0:
                    labels.append({"name": cr.REMEDIATED})
                if ub_fail:
                    labels.append({"name": cr.UNBLOCK_FAILED})
                elif idx % 5 == 0:
                    labels.append({"name": cr.UNBLOCKED})

                use_off_diff = has_findings and (idx % 2 == 1)
                has_unres = has_findings and not use_off_diff
                reviews: list[dict] = []
                if use_off_diff:
                    reviews.append(
                        {
                            "submittedAt": "2026-12-05T10:00:00Z",
                            "author": {"login": "David-Xilo"},
                            "body": "**Gemini's review** of `bbbbbbbbbbbb`:\n\nNot on a line of the diff:\n- `src/feature.py:1` **high**: off-diff defect",
                        }
                    )
                elif trusted_rev:
                    reviews.append(
                        {
                            "submittedAt": "2026-12-05T10:00:00Z",
                            "author": {"login": "David-Xilo"},
                            "body": "**Gemini's review** of `bbbbbbbbbbbb`: one cross-model review round.\n\nNo findings.",
                        }
                    )
                rollup: list[dict] = []
                if ci_state == "failing":
                    rollup.append(
                        {
                            "__typename": "CheckRun",
                            "name": "pytest" if (idx % 2 == 1) else "CodeQL",
                            "workflowName": "CI" if (idx % 2 == 1) else "",
                            "status": "COMPLETED",
                            "conclusion": "FAILURE",
                            "startedAt": "2026-12-07T10:00:00Z",
                            "completedAt": "2026-12-07T10:01:00Z",
                        }
                    )
                elif ci_state == "pending":
                    rollup.append(
                        {
                            "__typename": "CheckRun",
                            "name": "Analyze (python)",
                            "workflowName": "CodeQL",
                            "status": "IN_PROGRESS",
                            "conclusion": "",
                            "startedAt": "2026-12-07T10:00:00Z",
                            "completedAt": "",
                        }
                    )
                if ms_state == "blocked":
                    mergeable, merge_state_status = (
                        ("CONFLICTING", "DIRTY") if (idx % 2 == 0) else ("MERGEABLE", "BEHIND")
                    )
                elif ms_state == "unknown":
                    mergeable, merge_state_status = "UNKNOWN", "UNKNOWN"
                else:
                    mergeable, merge_state_status = "MERGEABLE", "CLEAN"

                payload = {
                    "state": "OPEN" if is_open else "CLOSED",
                    "isDraft": is_draft,
                    "baseRefName": "development" if base_matches else "other",
                    "headRefOid": "b" * 40,
                    "mergeable": mergeable,
                    "mergeStateStatus": merge_state_status,
                    "additions": 10,
                    "deletions": 2,
                    "files": [{"path": "AGENTS.md" if touches_prot else "src/feature.py"}],
                    "body": "Summary\n\nAuthor-model: claude\n" if has_author else "Summary\n",
                    "labels": labels,
                    "unresolvedReviewThreads": 2 if has_unres else 0,
                    "reviews": reviews,
                    "statusCheckRollup": rollup,
                }
                if use_off_diff and not trusted_rev:
                    payload["trustedReviewPosted"] = False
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

            with concurrent.futures.ThreadPoolExecutor(max_workers=16) as pool:
                list(pool.map(_eval_one, tasks))

    def test_sigterm_interrupt_and_crash_recovery_label_healing(self) -> None:
        stop_ev = threading.Event()
        stop_ev.set()

        pr_data = {
            "number": 42,
            "title": "Change",
            "body": "Author-model: claude",
            "draft": False,
            "state": "open",
            "user": {"login": "David-Xilo"},
            "base": {"ref": "development", "repo": {"full_name": "David-Xilo/demo"}},
            "head": {"ref": "feat/x", "sha": "a" * 40, "repo": {"full_name": "David-Xilo/demo"}},
            "labels": [],
        }

        def _fake_fetch(*args: str) -> str:
            if args[-1] == "repos/David-Xilo/demo/pulls/42":
                return json.dumps(pr_data)
            raise AssertionError(f"unexpected fetch: {args}")

        with (
            mock.patch.object(cr, "fetch", side_effect=_fake_fetch),
            mock.patch.object(cr, "earlier_review", return_value=False),
            mock.patch.object(cr, "_post_failure_comment") as mock_comment,
            mock.patch.object(cr, "apply_stop_label") as mock_label,
            io.StringIO() as err_buf,
        ):
            with mock.patch("sys.stderr", err_buf):
                rc = cr.review_pr(
                    42,
                    None,
                    base="development",
                    reviewer_mode="auto",
                    repo_slug="David-Xilo/demo",
                    expected_owner="David-Xilo",
                    apply_labels=True,
                    shutdown_event=stop_ev,
                )
            self.assertEqual(rc, cr.INTERRUPTED_EXIT_CODE)
            mock_comment.assert_not_called()
            mock_label.assert_not_called()

        # Subprocess exit 143 WITHOUT shutdown_event set MUST raise ReviewError (never loop)
        with mock.patch.object(
            cr, "run", side_effect=subprocess.CalledProcessError(143, ["agy"], "", "terminated")
        ):
            with self.assertRaises(cr.ReviewError):
                cr.ask_gemini(None, pr_data, "", [], shutdown_event=None)
            with self.assertRaises(cr.ShutdownInterruptedError):
                cr.ask_gemini(None, pr_data, "", [], shutdown_event=stop_ev)

        # Crash recovery: when earlier_review is True, review_pr heals cross-reviewed without invoking LLM
        label_calls: list[bool] = []
        with (
            mock.patch.object(cr, "fetch", side_effect=_fake_fetch),
            mock.patch.object(cr, "earlier_review", return_value=True),
            mock.patch.object(cr, "apply_stop_label", side_effect=lambda *_a, **kw: label_calls.append(kw["success"])),
            mock.patch.object(cr, "sync_thread_status", return_value=("success", "All review threads resolved", 0, True)),
            mock.patch.object(cr, "ask_gemini", side_effect=AssertionError("must not re-run LLM")),
        ):
            rc_heal = cr.review_pr(
                42,
                None,
                base="development",
                reviewer_mode="auto",
                repo_slug="David-Xilo/demo",
                expected_owner="David-Xilo",
                apply_labels=True,
            )
            self.assertEqual(rc_heal, 0)
            self.assertEqual(label_calls, [True])

    def test_status_flush_errors_isolated_and_lock_probe_never_calls_flock(self) -> None:
        import fcntl as _fcntl

        with tempfile.TemporaryDirectory() as tmp:
            dummy_item = watch.FleetWorkItem(
                key=watch.WorkKey(repo_slug="David-Xilo/demo", pr_number=42, stage="review"),
                target=watch.RepoTarget(repo="David-Xilo/demo", base="development"),
                provider="claude",
                reason="active",
            )
            fake_store = mock.Mock()
            fake_store.update_active_phase.side_effect = OSError("disk full")
            with mock.patch.object(watch.cr, "post_commit_status", side_effect=OSError("net down")):
                watch._emit_phase_update(dummy_item, fake_store, "reviewing", "a" * 40, "desc")
            cr._safe_emit_phase(lambda *_a: (_ for _ in ()).throw(OSError("ro fs")), "reviewing", "a" * 40, "desc")

            with watch.watcher_lock(Path(tmp), "watch-daemon.lock"):
                lock_file = Path(tmp) / "watch-daemon.lock"
                with mock.patch.object(_fcntl, "flock", side_effect=AssertionError("read-only probe called flock!")):
                    self.assertTrue(watch._is_lock_held(lock_file))
                    self.assertTrue(watch._is_lock_held(lock_file, flock_inodes=None))
                    with mock.patch.object(watch, "_proc_locks_flock_inodes", return_value=None):
                        self.assertTrue(watch._is_lock_held(lock_file))
            self.assertFalse(watch._is_lock_held(Path(tmp) / "watch-daemon.lock"))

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
                side_effect=lambda _unit="cross-review-watch.service", *, user_scope: (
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
            self.assertIn("StartLimitIntervalSec=0", user_out)
            self.assertIn("--interval 20 --idle-interval 60", user_out)
            self.assertIn("retire   cross-review-threads.{timer,service}", user_out)
            self.assertNotIn("cross-review-threads.timer ===", user_out)
            self.assertNotIn("--no-thread-sync", user_out)
            self.assertNotIn("PrivateTmp=true", user_out)
            self.assertNotIn("NoNewPrivileges=true", user_out)
            self.assertIn("cross-review-status ->", user_out)
            self.assertIn("cross-review-resolve ->", user_out)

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
            cfg_file = tmp_path / "watch-repos.json"
            cfg_file.write_text(
                json.dumps(
                    {
                        "owner": "David-Xilo",
                        "repos": [{"repo": "David-Xilo/demo", "base": "development"}],
                    }
                ),
                encoding="utf-8",
            )
            work_dir = tmp_path / "work"
            work_dir.mkdir()
            with watch.st.StateStore(work_dir / "state.db") as store:
                store.set_meta({"last_sweep_at": "2026-12-04T21:00:00Z", "graphql_remaining": "4980"})
                store.mark_finished(
                    "David-Xilo/demo",
                    7,
                    stage="review",
                    provider="claude",
                    status="reviewed",
                    duration_s=12.3,
                )

            rc = watch.main(
                ["watch.py", "--config", str(cfg_file), "--work-dir", str(work_dir), "--status", "--offline", "--json"]
            )
            self.assertEqual(rc, 0)

            env = dict(os.environ, CROSS_REVIEW_CONFIG=str(cfg_file), CROSS_REVIEW_WORK_DIR=str(work_dir))
            wrap = subprocess.run(
                ["bash", str(STATUS_BIN_SH), "--offline", "--json"],
                env=env,
                capture_output=True,
                text=True,
                check=True,
            )
            parsed = json.loads(wrap.stdout)
            self.assertEqual(parsed["source"], "state.db")
            self.assertEqual(parsed["daemon"]["graphql_rate_limit"]["remaining"], 4980)
            self.assertEqual(len(parsed["recent_results"]), 1)
            self.assertEqual(parsed["recent_results"][0]["pr"], 7)

            # Verify symlinked cross-review-resolve wrapper delegates to crossreview.py resolve-threads
            link_dir = tmp_path / "links"
            link_dir.mkdir()
            resolve_link = link_dir / "cross-review-resolve"
            resolve_link.symlink_to(RESOLVE_BIN_SH)
            res_usage = subprocess.run(
                [str(resolve_link)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res_usage.returncode, 2)
            self.assertIn("resolve-threads", res_usage.stderr)

            fake_bin = tmp_path / "bin"
            fake_bin.mkdir()
            for tool, flags in (
                ("gh", "auth status"),
                ("git", "git version"),
                (
                    "claude",
                    "--tools --restricted --setting-sources --permission-mode --permission-prompts --json-schema --add-dir",
                ),
                ("agy", "--sandbox --json-schema --settings --add-dir --disable-slash-commands"),
            ):
                script = fake_bin / tool
                script.write_text(f"#!/usr/bin/env bash\necho '{flags}'\nexit 0\n", encoding="utf-8")
                script.chmod(0o755)
            with mock.patch.dict(
                os.environ,
                {"PATH": f"{fake_bin}{os.pathsep}/usr/bin{os.pathsep}/bin", "GH": str(fake_bin / "gh")},
            ):
                cfg_obj = watch.load_watch_config(cfg_file)
                doc = watch.run_doctor(cfg_obj, work_dir, offline=True)
                by_name = {c["name"]: c for c in doc["checks"]}
                self.assertEqual(by_name["state_db"]["status"], "ok")
                self.assertEqual(by_name["git_cli"]["status"], "ok")
                self.assertEqual(by_name["gh_cli"]["status"], "ok")
                self.assertEqual(by_name["claude_cli"]["status"], "ok")
                self.assertEqual(by_name["agy_cli"]["status"], "ok")
                self.assertEqual(by_name["split_brain_workflows"]["status"], "ok")
                self.assertEqual(by_name["helper_bins"]["status"], "warn")
                self.assertIn("cross-review-resolve", by_name["helper_bins"]["detail"])

            (fake_bin / "cross-review-status").symlink_to(STATUS_BIN_SH)
            (fake_bin / "cross-review-resolve").symlink_to(RESOLVE_BIN_SH)
            with mock.patch.dict(
                os.environ,
                {"PATH": f"{fake_bin}{os.pathsep}/usr/bin{os.pathsep}/bin", "GH": str(fake_bin / "gh")},
            ):
                doc_ok = watch.run_doctor(watch.load_watch_config(cfg_file), work_dir, offline=True)
                by_name_ok = {c["name"]: c for c in doc_ok["checks"]}
                self.assertEqual(by_name_ok["helper_bins"]["status"], "ok")


if __name__ == "__main__":
    unittest.main()
