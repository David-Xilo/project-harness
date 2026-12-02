"""Offline unit tests for shared/cross-review/crossreview.py and setup.sh."""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location("crossreview", ROOT / "shared/cross-review/crossreview.py")
assert SPEC and SPEC.loader
cr = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(cr)


class TestRoutingAndMarkers(unittest.TestCase):
    def _pr(self, **overrides: object) -> dict:
        base = {
            "number": 42,
            "state": "open",
            "draft": False,
            "base": {"ref": "development"},
            "head": {"sha": "a" * 40},
            "labels": [],
            "body": "Author-model: claude\n\nSummary of change.",
        }
        base.update(overrides)
        return base

    def test_routes_claude_to_gemini_and_gemini_to_claude(self) -> None:
        self.assertEqual(cr.route(self._pr(body="Author-model: claude"))[0], "gemini")
        self.assertEqual(cr.route(self._pr(body="- **Author-model**: `gemini`"))[0], "claude")

    def test_ignores_fenced_author_model_but_keeps_inline_code_line(self) -> None:
        body = (
            "Example:\n"
            "```md\n"
            "Author-model: gemini\n"
            "```\n"
            "~~~yaml\n"
            "Author-model: claude\n"
            "~~~\n"
        )
        self.assertEqual(cr.authors(body), set())
        self.assertEqual(cr.route(self._pr(body=body))[0], "none")
        # Inline triple-backtick span on one line does NOT open a fence, so the next line still counts
        inline = "```some inline code```\nAuthor-model: gemini\n"
        self.assertEqual(cr.authors(inline), {"gemini"})

    def test_claude_footprint_fallback_and_multi_author_refusal(self) -> None:
        fp = "Generated with [Claude Code](https://claude.com)"
        self.assertEqual(cr.route(self._pr(body=fp))[0], "gemini")
        both = "Author-model: claude\nAuthor-model: gemini\n"
        reviewer, reason = cr.route(self._pr(body=both))
        self.assertEqual(reviewer, "none")
        self.assertIn("more than one", reason)

    def test_skips_draft_closed_wrong_base_and_stop_labels(self) -> None:
        self.assertEqual(cr.route(self._pr(draft=True))[0], "none")
        self.assertEqual(cr.route(self._pr(state="closed"))[0], "none")
        self.assertEqual(cr.route(self._pr(base={"ref": "main"}))[0], "none")
        self.assertEqual(cr.route(self._pr(labels=[{"name": "cross-reviewed"}]))[0], "none")
        self.assertEqual(cr.route(self._pr(labels=[{"name": "cross-review-failed"}]))[0], "none")
        self.assertEqual(
            cr.route(self._pr(labels=[{"name": "cross-review-failed"}]), allow_failed=True)[0],
            "gemini",
        )

    def test_rejects_fork_and_deleted_head_repo_prs(self) -> None:
        same_repo = self._pr(
            base={"ref": "development", "repo": {"full_name": "acme/demo"}},
            head={"sha": "a" * 40, "repo": {"full_name": "acme/demo"}},
        )
        self.assertEqual(cr.route(same_repo)[0], "gemini")

        fork_pr = self._pr(
            base={"ref": "development", "repo": {"full_name": "acme/demo"}},
            head={"sha": "a" * 40, "repo": {"full_name": "attacker/demo"}},
        )
        reviewer, reason = cr.route(fork_pr)
        self.assertEqual(reviewer, "none")
        self.assertIn("fork PR", reason)

        deleted_fork = self._pr(
            base={"ref": "development", "repo": {"full_name": "acme/demo"}},
            head={"sha": "a" * 40, "repo": None},
        )
        self.assertEqual(cr.route(deleted_fork)[0], "none")

    def test_custom_review_map_and_base(self) -> None:
        rmap = cr.parse_review_map("codex:claude,claude:gemini")
        self.assertEqual(
            cr.route(self._pr(base={"ref": "main"}, body="Author-model: codex"), base="main", review_map=rmap)[0],
            "claude",
        )


class TestDiffParsingAndOutput(unittest.TestCase):
    def test_commentable_lines_handles_hunks_deleted_files_and_quoted_paths(self) -> None:
        diff = (
            "diff --git a/src/app.py b/src/app.py\n"
            "--- a/src/app.py\n"
            "+++ b/src/app.py\n"
            "@@ -10,3 +10,4 @@ def f():\n"
            " keep1\n"
            "-old\n"
            "+new1\n"
            "+new2\n"
            " keep2\n"
            "diff --git a/gone.py b/gone.py\n"
            "--- a/gone.py\n"
            "+++ /dev/null\n"
            "@@ -1,2 +0,0 @@\n"
            "-x\n"
            "-y\n"
            'diff --git "a/dir\\tname.py" "b/dir\\tname.py"\n'
            '--- "a/dir\\tname.py"\n'
            '+++ "b/dir\\tname.py"\n'
            "@@ -1 +1 @@\n"
            "-a\n"
            "+b\n"
        )
        lines = cr.commentable_lines(diff)
        self.assertEqual(lines["src/app.py"], {10, 11, 12, 13})
        self.assertNotIn("gone.py", lines)
        self.assertEqual(lines["dir\tname.py"], {1})

    def test_parse_agy_output_and_payload_inline_vs_outside(self) -> None:
        raw = json.dumps({
            "status": "SUCCESS",
            "structured_output": {
                "summary": "Found two issues.",
                "findings": [
                    {"path": "src/app.py", "line": 11, "severity": "high", "body": "Null dereference."},
                    {"path": "src/other.py", "line": 99, "severity": "low", "body": "Off-diff caller."},
                ],
            },
        })
        ans = cr.parse_agy_output(raw)
        self.assertEqual(len(ans["findings"]), 2)

        diff = "--- a/src/app.py\n+++ b/src/app.py\n@@ -10,2 +10,2 @@\n ctx\n+bad\n"
        payload = cr.review_payload(ans, diff, "b" * 40, inline=True, model="gemini-4-neon-xhigh", pr_number=7)
        self.assertEqual(len(payload["comments"]), 1)
        self.assertEqual(payload["comments"][0]["line"], 11)
        self.assertIn("Not on a line of the diff:", payload["body"])
        self.assertIn("resolve-threads 7", payload["body"])

    def test_parse_agy_output_rejects_error_status(self) -> None:
        with self.assertRaises(cr.ReviewError):
            cr.parse_agy_output(json.dumps({"status": "ERROR", "error": "cancelled"}))


class TestPostingIdempotencyAndThreads(unittest.TestCase):
    def test_post_falls_back_on_422_but_raises_on_502(self) -> None:
        payload = {"commit_id": "a" * 40, "event": "COMMENT", "body": "hi", "comments": [{"path": "x", "line": 1}]}
        fallback = {"commit_id": "a" * 40, "event": "COMMENT", "body": "hi"}

        calls = []

        def fake_gh(*args, stdin=None):
            calls.append((args, stdin))
            if len(calls) == 1:
                raise subprocess.CalledProcessError(1, ["gh"], "", "gh: HTTP 422 Unprocessable Entity")
            return "{}"

        with mock.patch.dict(os.environ, {"GITHUB_REPOSITORY": "acme/demo"}), mock.patch.object(cr, "gh", side_effect=fake_gh):
            cr.post(5, payload, fallback, live_sha="c" * 40)
        self.assertEqual(len(calls), 2)
        self.assertEqual(json.loads(calls[1][1])["commit_id"], "c" * 40)

        # HTTP 502 must NOT trigger a second post (prevents duplicate reviews)
        calls.clear()

        def fake_gh_502(*args, stdin=None):
            calls.append(args)
            raise subprocess.CalledProcessError(1, ["gh"], "", "gh: HTTP 502 Bad Gateway")

        with mock.patch.dict(os.environ, {"GITHUB_REPOSITORY": "acme/demo"}), mock.patch.object(cr, "gh", side_effect=fake_gh_502):
            with self.assertRaises(subprocess.CalledProcessError):
                cr.post(5, payload, fallback)
        self.assertEqual(len(calls), 1)

    def test_earlier_review_respects_stop_label_removal_timestamp(self) -> None:
        events = [{"event": "unlabeled", "label": {"name": "cross-reviewed"}, "created_at": "2026-12-02T12:00:00Z"}]
        old_review = [{"body": f"{cr.REVIEW_MARK} abc", "submitted_at": "2026-12-02T11:00:00Z"}]
        new_review = [{"body": f"{cr.REVIEW_MARK} def", "submitted_at": "2026-12-02T12:05:00Z"}]

        with mock.patch.dict(os.environ, {"GITHUB_REPOSITORY": "acme/demo"}):
            with mock.patch.object(cr, "pages", side_effect=[events, old_review]):
                self.assertFalse(cr.earlier_review(10))
            with mock.patch.object(cr, "pages", side_effect=[events, new_review]):
                self.assertTrue(cr.earlier_review(10))

    def test_resolve_threads_refuses_unanswered_and_resolves_answered(self) -> None:
        threads = [
            {
                "id": "T_UNANSWERED",
                "isResolved": False,
                "path": "a.py",
                "line": 4,
                "comments": {"totalCount": 1, "nodes": [{"author": {"login": "github-actions"}}]},
            },
            {
                "id": "T_ANSWERED",
                "isResolved": False,
                "path": "b.py",
                "line": 9,
                "comments": {
                    "totalCount": 2,
                    "nodes": [{"author": {"login": "github-actions"}}, {"author": {"login": "dev"}}],
                },
            },
        ]
        resolved_ids = []

        def fake_graphql(query, *args):
            if "resolveReviewThread" in query:
                tid = [a.split("=", 1)[1] for a in args if a.startswith("threadId=")][0]
                resolved_ids.append(tid)
                return {"resolveReviewThread": {"thread": {"id": tid, "isResolved": True}}}
            return {"repository": {"pullRequest": {"reviewThreads": {"pageInfo": {"hasNextPage": False}, "nodes": threads}}}}

        with mock.patch.dict(os.environ, {"GITHUB_REPOSITORY": "acme/demo"}), mock.patch.object(cr, "_graphql", side_effect=fake_graphql):
            # Explicit unanswered thread ID must be refused
            self.assertEqual(cr.resolve_threads(12, thread_ids=["T_UNANSWERED"]), 1)
            self.assertEqual(resolved_ids, [])
            # Auto mode skips unanswered and resolves answered only
            self.assertEqual(cr.resolve_threads(12), 0)
            self.assertEqual(resolved_ids, ["T_ANSWERED"])


class TestSetupScript(unittest.TestCase):
    setup_sh = str(ROOT / "shared/cross-review/setup.sh")

    def test_install_check_drift_and_custom_runner(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            target = Path(td)
            r = subprocess.run(
                [
                    "bash",
                    self.setup_sh,
                    str(target),
                    "--base",
                    "main",
                    "--gemini-runner",
                    "self-hosted,my-runner",
                    "--claude-model",
                    "claude-opus-5-5",
                    "--gemini-model",
                    "gemini-4-neon-xhigh",
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            wf = (target / ".github/workflows/cross-review.yml").read_text(encoding="utf-8")
            self.assertIn("branches: [main]", wf)
            self.assertIn("runs-on: [self-hosted, my-runner]", wf)
            self.assertIn("AGY_MODEL: gemini-4-neon-xhigh", wf)
            cfg = json.loads((target / ".github/cross-review.json").read_text(encoding="utf-8"))
            self.assertEqual(cfg["base"], "main")

            r_chk = subprocess.run(
                [
                    "bash",
                    self.setup_sh,
                    str(target),
                    "--base",
                    "main",
                    "--gemini-runner",
                    "self-hosted,my-runner",
                    "--check",
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(r_chk.returncode, 0, r_chk.stdout + r_chk.stderr)

            # Mutate installed script -> --check must detect drift
            (target / "scripts/crossreview.py").write_text("# drifted\n", encoding="utf-8")
            r_drift = subprocess.run(
                [
                    "bash",
                    self.setup_sh,
                    str(target),
                    "--base",
                    "main",
                    "--gemini-runner",
                    "self-hosted,my-runner",
                    "--check",
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(r_drift.returncode, 1)
            self.assertIn("differs", r_drift.stdout)


if __name__ == "__main__":
    unittest.main()
