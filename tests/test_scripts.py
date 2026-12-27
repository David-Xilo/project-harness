"""Deterministic unit and adversarial regression tests for project-harness scripts."""
from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def run(cmd: list[str], *, cwd: Path | None = None, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    merged_env = os.environ.copy()
    if env:
        merged_env.update(env)
    return subprocess.run(
        cmd,
        cwd=str(cwd or ROOT),
        env=merged_env,
        capture_output=True,
        text=True,
    )


def git(cwd: Path, *args: str) -> str:
    env = {
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_SYSTEM": "/dev/null",
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.com",
    }
    res = run(["git", "-c", "commit.gpgsign=false", *args], cwd=cwd, env=env)
    if res.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {res.stderr}")
    return res.stdout.strip()


class TestDocBudget(unittest.TestCase):
    script = str(ROOT / "shared/doc-budget.sh")

    def test_clean_plan_and_fenced_blocks_pass(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            plan = Path(td) / "plan.md"
            plan.write_text(
                "# Plan\n"
                "```markdown\n"
                "- [x] Example done checkbox inside fence\n"
                "| A1 | Done | Example table row inside fence |\n"
                "```\n"
                "| A2 | Open | Done when tests pass |\n"
                "- [ ] Real open task\n",
                encoding="utf-8",
            )
            r = run(["bash", self.script, f"{plan}:10"])
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("ok       ", r.stdout)

    def test_detects_finished_rows_with_accurate_line_numbers_after_fence(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            plan = Path(td) / "plan.md"
            plan.write_text(
                "# Plan\n"
                "```\n"
                "- [x] ignored\n"
                "```\n"
                "- [ ] open\n"
                "| R1 | **Done.** | finished |\n"
                "- [X] finished bullet\n",
                encoding="utf-8",
            )
            r = run(["bash", self.script, f"{plan}:10"])
            self.assertEqual(r.returncode, 1)
            self.assertIn("finished rows: 2, the first on line 6", r.stdout)

    def test_keep_done_and_over_budget_and_invalid_regex(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            plan = Path(td) / "plan.md"
            plan.write_text("- [x] done\n" + ("x" * 2048), encoding="utf-8")
            r_keep = run(["bash", self.script, "--keep-done", f"{plan}:10"])
            self.assertEqual(r_keep.returncode, 0, r_keep.stdout + r_keep.stderr)

            r_over = run(["bash", self.script, "--keep-done", f"{plan}:1"])
            self.assertEqual(r_over.returncode, 1)
            self.assertIn("over     ", r_over.stdout)

            r_bad = run(["bash", self.script, "--done", "[unclosed", f"{plan}:10"])
            self.assertEqual(r_bad.returncode, 2)

    def test_unclosed_or_mismatched_fence_cannot_hide_finished_rows(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            plan = Path(td) / "plan.md"
            plan.write_text(
                "# Plan\n"
                "```markdown\n"
                "- [ ] inside unclosed fence\n"
                "~~~\n"
                "- [x] finished row after unclosed fence\n",
                encoding="utf-8",
            )
            r = run(["bash", self.script, f"{plan}:10"])
            self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
            self.assertIn("finished rows: 1, the first on line 5", r.stdout)


class TestLogSh(unittest.TestCase):
    script = str(ROOT / "desk/skills/show-me-your-work/scripts/log.sh")

    def test_formula_neutralization_including_leading_space_and_pipe(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            lf = Path(td) / "sub" / "trail.tsv"
            r = run(["bash", self.script, str(lf), "phase", "=1+1", " +2+2", "|DDE", " -3\tline\n2"])
            self.assertEqual(r.returncode, 0, r.stderr)
            lines = lf.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), 2)
            self.assertEqual(lines[0], "ts\tphase\tdecision\twhy\tevidence\tresult")
            cols = lines[1].split("\t")
            self.assertEqual(len(cols), 6)
            self.assertEqual(cols[2], "'=1+1")
            self.assertEqual(cols[3], "' +2+2")
            self.assertEqual(cols[4], "'|DDE")
            self.assertEqual(cols[5], "' -3 line 2")

    def test_concurrent_appends_write_single_header_and_all_rows(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            lf = Path(td) / "concurrent.tsv"
            procs = [
                subprocess.Popen(
                    ["bash", self.script, str(lf), f"p{i}", f"dec {i}", "why", f"ev-{i}", "ok"],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )
                for i in range(12)
            ]
            for p in procs:
                _, err = p.communicate()
                self.assertEqual(p.returncode, 0, err)
            lines = lf.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), 13)
            self.assertEqual(sum(1 for l in lines if l.startswith("ts\tphase\t")), 1)
            for row in lines[1:]:
                self.assertEqual(len(row.split("\t")), 6, row)


class TestInstallSh(unittest.TestCase):
    script = str(ROOT / "install.sh")

    def test_copy_check_link_and_foreign_protection(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = Path(td) / "home"
            dest = home / "custom-skills"
            env = {"HOME": str(home)}

            # Copy account + desk into custom folder and check
            r = run(["bash", self.script, "--to", str(dest), "account", "desk"], env=env)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertTrue((dest / "kickoff" / "SKILL.md").is_file())
            self.assertTrue((dest / "kickoff" / ".project-harness").is_file())
            # no-comments symlink must be dereferenced into a real file on copy
            sicko = dest / "no-comments" / "references" / "comment-sicko.md"
            self.assertTrue(sicko.is_file() and not sicko.is_symlink())
            self.assertIn("Comment Sicko", sicko.read_text(encoding="utf-8"))

            r_chk = run(["bash", self.script, "--check", "--to", str(dest), "account", "desk"], env=env)
            self.assertEqual(r_chk.returncode, 0, r_chk.stdout + r_chk.stderr)

            # Foreign skill without marker must NOT be clobbered without --force
            foreign_dest = home / "foreign-skills"
            (foreign_dest / "kickoff").mkdir(parents=True)
            (foreign_dest / "kickoff" / "SKILL.md").write_text("foreign", encoding="utf-8")
            r_keep = run(["bash", self.script, "--to", str(foreign_dest), "account"], env=env)
            self.assertEqual(r_keep.returncode, 1)
            self.assertEqual((foreign_dest / "kickoff" / "SKILL.md").read_text(encoding="utf-8"), "foreign")

            r_force = run(["bash", self.script, "--force", "--to", str(foreign_dest), "account"], env=env)
            self.assertEqual(r_force.returncode, 0, r_force.stdout + r_force.stderr)
            self.assertIn("Kickoff", (foreign_dest / "kickoff" / "SKILL.md").read_text(encoding="utf-8"))

            # --link to a folder symlinks each skill to this checkout
            linked = home / "linked skills"
            r_link = run(["bash", self.script, "--link", "--to", str(linked), "account"], env=env)
            self.assertEqual(r_link.returncode, 0, r_link.stdout + r_link.stderr)
            linked_kickoff = linked / "kickoff"
            self.assertTrue(linked_kickoff.is_symlink())
            self.assertEqual(linked_kickoff.resolve(), (ROOT / "account-skills" / "kickoff").resolve())

            # A name that shared/harnesses.sh does not list is refused, never read as a folder
            r_unknown = run(["bash", self.script, "--to", "no-such-harness", "account"], env=env)
            self.assertEqual(r_unknown.returncode, 1)
            self.assertIn("unknown harness: no-such-harness", r_unknown.stderr)
            self.assertFalse((ROOT / "no-such-harness").exists())

    def test_default_install_finds_each_harness_home(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = Path(td) / "home"
            claude_home = home / ".claude"
            claude_home.mkdir(parents=True)
            env = {"HOME": str(home), "CLAUDE_CONFIG_DIR": str(claude_home), "SKILLS_DEST": ""}

            # Only Claude Code has a home: account skills go there alone
            r = run(["bash", self.script, "account"], env=env)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertTrue((claude_home / "skills" / "kickoff" / "SKILL.md").is_file())
            self.assertFalse((home / ".gemini").exists())

            # With Antigravity's home too, desk skips Claude Code (it loads the plugin)
            (home / ".gemini" / "config").mkdir(parents=True)
            r_desk = run(["bash", self.script, "account", "desk"], env=env)
            self.assertEqual(r_desk.returncode, 0, r_desk.stdout + r_desk.stderr)
            agy_skills = home / ".gemini" / "config" / "skills"
            self.assertTrue((agy_skills / "kickoff" / "SKILL.md").is_file())
            self.assertTrue((agy_skills / "how" / "SKILL.md").is_file())
            self.assertFalse((claude_home / "skills" / "how").exists())
            self.assertIn("skipped  " + str(claude_home / "skills"), r_desk.stdout)


class TestThirdPartySync(unittest.TestCase):
    def _make_bare_skill_repo(self, base: Path, rel_name: str, skill_path: str, body: str, add_symlink: bool = False) -> tuple[Path, Path, str]:
        bare = base / rel_name
        bare.parent.mkdir(parents=True, exist_ok=True)
        git(base, "init", "--bare", str(bare))
        work = base / (rel_name.replace("/", "_") + "_work")
        git(base, "clone", str(bare), str(work))
        sdir = work / skill_path
        sdir.mkdir(parents=True, exist_ok=True)
        (sdir / "SKILL.md").write_text(body, encoding="utf-8")
        if add_symlink:
            os.symlink("/etc/passwd", sdir / "leak.txt")
        git(work, "add", ".")
        git(work, "commit", "-m", "initial")
        branch = git(work, "rev-parse", "--abbrev-ref", "HEAD")
        git(work, "push", "origin", branch)
        git(bare, "symbolic-ref", "HEAD", f"refs/heads/{branch}")
        sha = git(work, "rev-parse", "HEAD")
        return bare, work, sha

    def _setup_sync_sandbox(self, td: Path, rows: list[str]) -> tuple[Path, dict[str, str]]:
        # Copy sync.sh and shared/harnesses.sh into isolated sandbox tree
        (td / "shared").mkdir()
        (td / "third-party-skills").mkdir()
        shutil.copy2(ROOT / "shared/harnesses.sh", td / "shared/harnesses.sh")
        shutil.copy2(ROOT / "third-party-skills/sync.sh", td / "third-party-skills/sync.sh")
        os.chmod(td / "third-party-skills/sync.sh", 0o755)
        (td / "third-party-skills/sources.tsv").write_text(
            "# skill\trepository\tpath\tcommit\n" + "\n".join(rows) + "\n",
            encoding="utf-8",
        )
        env = {
            "HOME": str(td / "home"),
            "XDG_CACHE_HOME": str(td / "cache"),
            "SKILL_CLONES": "",
        }
        return td / "third-party-skills/sync.sh", env

    def test_colliding_repo_basenames_and_toctou_and_foreign_protection(self) -> None:
        with tempfile.TemporaryDirectory() as td_str:
            td = Path(td_str)
            bare_a, work_a, sha_a = self._make_bare_skill_repo(
                td / "remotes", "org-a/skills.git", "skills/alpha", "---\nname: alpha\ndescription: A\n---\nA1\n"
            )
            bare_b, _, sha_b = self._make_bare_skill_repo(
                td / "remotes", "org-b/skills.git", "skills/beta", "---\nname: beta\ndescription: B\n---\nB1\n"
            )
            sync_sh, env = self._setup_sync_sandbox(
                td,
                [
                    f"alpha\t{bare_a}\tskills/alpha\t{sha_a}",
                    f"beta\t{bare_b}\tskills/beta\t{sha_b}",
                ],
            )
            dest = td / "dest"

            r_inst = run(["bash", str(sync_sh), "--to", str(dest), "--install"], env=env)
            self.assertEqual(r_inst.returncode, 0, r_inst.stdout + r_inst.stderr)
            self.assertIn("A1", (dest / "alpha/SKILL.md").read_text(encoding="utf-8"))
            self.assertIn("B1", (dest / "beta/SKILL.md").read_text(encoding="utf-8"))

            r_chk = run(["bash", str(sync_sh), "--to", str(dest), "--check"], env=env)
            self.assertEqual(r_chk.returncode, 0, r_chk.stdout + r_chk.stderr)

            # --accept without prior --diff must fail
            r_no_diff = run(["bash", str(sync_sh), "--to", str(dest), "--accept", "alpha"], env=env)
            self.assertEqual(r_no_diff.returncode, 1)
            self.assertIn("run --diff first", r_no_diff.stderr)

            # Push v2 and run --diff (records v2 as reviewed)
            (work_a / "skills/alpha/SKILL.md").write_text("---\nname: alpha\ndescription: A\n---\nA2\n", encoding="utf-8")
            git(work_a, "add", ".")
            git(work_a, "commit", "-m", "v2")
            git(work_a, "push", "origin", "HEAD")
            sha_a2 = git(work_a, "rev-parse", "HEAD")

            r_diff = run(["bash", str(sync_sh), "--to", str(dest), "--diff"], env=env)
            self.assertEqual(r_diff.returncode, 0, r_diff.stdout + r_diff.stderr)
            self.assertIn("changed    alpha", r_diff.stdout)

            # Simulate TOCTOU: another commit v3 lands and gets fetched into cache without re-running --diff
            (work_a / "skills/alpha/SKILL.md").write_text("---\nname: alpha\ndescription: A\n---\nA3-unreviewed\n", encoding="utf-8")
            git(work_a, "add", ".")
            git(work_a, "commit", "-m", "v3")
            git(work_a, "push", "origin", "HEAD")
            sha_a3 = git(work_a, "rev-parse", "HEAD")
            cache_dir = td / "cache" / "third-party-skills"
            for repo_clone in cache_dir.iterdir():
                if repo_clone.is_dir() and (repo_clone / ".git").is_dir():
                    git(repo_clone, "fetch", "origin")

            r_toctou = run(["bash", str(sync_sh), "--to", str(dest), "--accept", "alpha"], env=env)
            self.assertEqual(r_toctou.returncode, 1)
            self.assertIn("upstream moved since last --diff", r_toctou.stderr)
            self.assertIn("A1", (dest / "alpha/SKILL.md").read_text(encoding="utf-8"))

            # Explicit @sha accept of reviewed v2 succeeds without touching unreviewed v3
            r_acc_explicit = run(["bash", str(sync_sh), "--to", str(dest), "--accept", f"alpha@{sha_a2}"], env=env)
            self.assertEqual(r_acc_explicit.returncode, 0, r_acc_explicit.stdout + r_acc_explicit.stderr)
            self.assertIn("A2", (dest / "alpha/SKILL.md").read_text(encoding="utf-8"))
            self.assertIn(sha_a2, (td / "third-party-skills/sources.tsv").read_text(encoding="utf-8"))

            # Re-run --diff then --accept picks up v3 cleanly
            r_diff2 = run(["bash", str(sync_sh), "--to", str(dest), "--diff"], env=env)
            self.assertEqual(r_diff2.returncode, 0, r_diff2.stdout + r_diff2.stderr)
            r_acc3 = run(["bash", str(sync_sh), "--to", str(dest), "--accept", "alpha"], env=env)
            self.assertEqual(r_acc3.returncode, 0, r_acc3.stdout + r_acc3.stderr)
            self.assertIn("A3-unreviewed", (dest / "alpha/SKILL.md").read_text(encoding="utf-8"))
            self.assertIn(sha_a3, (td / "third-party-skills/sources.tsv").read_text(encoding="utf-8"))

            # Foreign skill folder without marker must not be overwritten without --force
            foreign = td / "foreign"
            (foreign / "alpha").mkdir(parents=True)
            (foreign / "alpha/SKILL.md").write_text("do-not-clobber", encoding="utf-8")
            r_for = run(["bash", str(sync_sh), "--to", str(foreign), "--install"], env=env)
            self.assertEqual(r_for.returncode, 1)
            self.assertEqual((foreign / "alpha/SKILL.md").read_text(encoding="utf-8"), "do-not-clobber")

    def test_rejects_symlinks_non_sha_and_path_traversal(self) -> None:
        with tempfile.TemporaryDirectory() as td_str:
            td = Path(td_str)
            bare, _, sha = self._make_bare_skill_repo(
                td / "remotes", "evil/skills.git", "skills/bad", "---\nname: bad\ndescription: bad\n---\n", add_symlink=True
            )
            dest = td / "dest"

            # Symlink rejection
            sync_sh, env = self._setup_sync_sandbox(td, [f"bad\t{bare}\tskills/bad\t{sha}"])
            r_sym = run(["bash", str(sync_sh), "--to", str(dest), "--install"], env=env)
            self.assertNotEqual(r_sym.returncode, 0)
            self.assertIn("symlink", r_sym.stderr.lower())
            self.assertFalse((dest / "bad").exists())

            # Non-SHA rejection
            (td / "third-party-skills/sources.tsv").write_text(f"bad\t{bare}\tskills/bad\tmain\n", encoding="utf-8")
            r_sha = run(["bash", str(sync_sh), "--to", str(dest), "--install"], env=env)
            self.assertNotEqual(r_sha.returncode, 0)
            self.assertIn("40-char hex SHA", r_sha.stderr)

            # Path traversal rejection
            (td / "third-party-skills/sources.tsv").write_text(f"bad\t{bare}\t../escape\t{sha}\n", encoding="utf-8")
            r_trv = run(["bash", str(sync_sh), "--to", str(dest), "--install"], env=env)
            self.assertNotEqual(r_trv.returncode, 0)
            self.assertIn("unsafe skill path", r_trv.stderr)

    def test_prune_and_check_handle_removed_marker_skills_without_touching_foreign(self) -> None:
        with tempfile.TemporaryDirectory() as td_str:
            td = Path(td_str)
            bare_a, _, sha_a = self._make_bare_skill_repo(
                td / "remotes", "org-a/skills.git", "skills/alpha", "---\nname: alpha\ndescription: A\n---\nA\n"
            )
            bare_b, _, sha_b = self._make_bare_skill_repo(
                td / "remotes", "org-b/skills.git", "skills/beta", "---\nname: beta\ndescription: B\n---\nB\n"
            )
            sync_sh, env = self._setup_sync_sandbox(
                td,
                [
                    f"alpha\t{bare_a}\tskills/alpha\t{sha_a}",
                    f"beta\t{bare_b}\tskills/beta\t{sha_b}",
                ],
            )
            dest = td / "dest"
            r_inst = run(["bash", str(sync_sh), "--to", str(dest), "--install"], env=env)
            self.assertEqual(r_inst.returncode, 0, r_inst.stdout + r_inst.stderr)

            # Add an unmanaged foreign skill folder without the sync.sh marker
            (dest / "foreign-local").mkdir()
            (dest / "foreign-local" / "SKILL.md").write_text("keep\n", encoding="utf-8")

            # Remove beta from sources.tsv
            (td / "third-party-skills/sources.tsv").write_text(
                f"# skill\trepository\tpath\tcommit\nalpha\t{bare_a}\tskills/alpha\t{sha_a}\n",
                encoding="utf-8",
            )

            # --check must report beta as extra and exit 1
            r_chk_extra = run(["bash", str(sync_sh), "--to", str(dest), "--check"], env=env)
            self.assertEqual(r_chk_extra.returncode, 1)
            self.assertIn("extra    ", r_chk_extra.stdout)
            self.assertIn("beta", r_chk_extra.stdout)

            # --prune removes only marker-tagged unlisted beta, leaving alpha and foreign-local intact
            r_prune = run(["bash", str(sync_sh), "--to", str(dest), "--prune"], env=env)
            self.assertEqual(r_prune.returncode, 0, r_prune.stdout + r_prune.stderr)
            self.assertIn("pruned   ", r_prune.stdout)
            self.assertFalse((dest / "beta").exists())
            self.assertTrue((dest / "alpha" / "SKILL.md").is_file())
            self.assertTrue((dest / "foreign-local" / "SKILL.md").is_file())

            # --check passes now that stale pin is pruned
            r_chk_ok = run(["bash", str(sync_sh), "--to", str(dest), "--check"], env=env)
            self.assertEqual(r_chk_ok.returncode, 0, r_chk_ok.stdout + r_chk_ok.stderr)


class TestHubMergeGate(unittest.TestCase):
    script = str(ROOT / "shared/hub-merge-gate.sh")

    def _run_gate(self, payload: dict, extra: list[str] | None = None) -> subprocess.CompletedProcess[str]:
        with tempfile.TemporaryDirectory() as td:
            pj = Path(td) / "pr.json"
            pj.write_text(json.dumps(payload), encoding="utf-8")
            cmd = ["bash", self.script, "--pr-json", str(pj), "--base", "development", *(extra or [])]
            return run(cmd)

    def _valid_payload(self) -> dict:
        return {
            "state": "OPEN",
            "isDraft": False,
            "isCrossRepository": False,
            "baseRefName": "development",
            "headRefOid": "a" * 40,
            "additions": 25,
            "deletions": 10,
            "changedFiles": 1,
            "files": [{"path": "src/widget.py"}],
            "body": "Implements row R4. All checks green.",
        }

    def test_valid_pr_passes(self) -> None:
        r = self._run_gate(self._valid_payload(), ["--skip-git"])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("PASS     " + "a" * 40, r.stdout)

    def test_rejects_protected_paths_draft_oversize_and_operator_body(self) -> None:
        for protected in (
            "AGENTS.md",
            "sub/AGENTS.md",
            "CLAUDE.md",
            "GEMINI.md",
            ".github/workflows/ci.yml",
            "sub/.github/workflows/ci.yml",
            "sub/.claude/settings.json",
            ".claude-plugin/marketplace.json",
            "desk/.claude-plugin/plugin.json",
            "third-party-skills/sources.tsv",
            "sub/third-party-skills/sources.tsv",
            "build.rs",
            "lean/lakefile.lean",
            ".gitmodules",
            "Makefile",
            "package.json",
            "shared/doc-budget.sh",
            "shared/hub-merge-gate.sh",
            "tools/crossreview.py",
            "scripts/check.sh",
        ):
            p = self._valid_payload()
            p["files"] = [{"path": protected}]
            r = self._run_gate(p, ["--skip-git"])
            self.assertEqual(r.returncode, 1, f"expected reject for {protected}")
            self.assertIn("protected path", r.stdout)

        # Renaming a protected file away (previous_filename) must still reject
        p_rename = self._valid_payload()
        p_rename["files"] = [{"path": "docs/renamed.md", "previous_filename": "AGENTS.md"}]
        r_rename = self._run_gate(p_rename, ["--skip-git"])
        self.assertEqual(r_rename.returncode, 1)
        self.assertIn("protected path", r_rename.stdout)

        # Missing state, fork PRs, non-numeric additions, and truncated file lists must reject
        p_nostate = self._valid_payload()
        del p_nostate["state"]
        self.assertEqual(self._run_gate(p_nostate, ["--skip-git"]).returncode, 1)

        p_fork = self._valid_payload()
        p_fork["isCrossRepository"] = True
        r_fork = self._run_gate(p_fork, ["--skip-git"])
        self.assertEqual(r_fork.returncode, 1)
        self.assertIn("fork repository", r_fork.stdout)

        p_inj = self._valid_payload()
        p_inj["additions"] = "a[$(touch /tmp/should-not-run)]"
        r_inj = self._run_gate(p_inj, ["--skip-git"])
        self.assertEqual(r_inj.returncode, 1)
        self.assertIn("invalid additions/deletions", r_inj.stdout)

        p_trunc = self._valid_payload()
        p_trunc["changedFiles"] = 105
        r_trunc = self._run_gate(p_trunc, ["--skip-git"])
        self.assertEqual(r_trunc.returncode, 1)
        self.assertIn("does not match listed files", r_trunc.stdout)

        p_draft = self._valid_payload()
        p_draft["isDraft"] = True
        self.assertEqual(self._run_gate(p_draft, ["--skip-git"]).returncode, 1)

        p_big = self._valid_payload()
        p_big["additions"] = 500
        # No default diff-size cap; explicit --max-lines 0 also allows large diffs
        self.assertEqual(self._run_gate(p_big, ["--skip-git"]).returncode, 0)
        self.assertEqual(self._run_gate(p_big, ["--skip-git", "--max-lines", "0"]).returncode, 0)
        self.assertEqual(self._run_gate(p_big, ["--skip-git", "--max-lines", "400"]).returncode, 1)
        self.assertEqual(self._run_gate(p_big, ["--skip-git", "--max-lines", "-1"]).returncode, 2)
        self.assertEqual(self._run_gate(p_big, ["--skip-git", "--max-lines", "abc"]).returncode, 2)

        # hold-merge blocks autonomous merge regardless of casing or label shape
        for hold_lbl in ([{"name": "hold-merge"}], ["hold-merge"], [{"name": "Hold-Merge"}]):
            p_hold = self._valid_payload()
            p_hold["labels"] = hold_lbl
            r_hold = self._run_gate(p_hold, ["--skip-git"])
            self.assertEqual(r_hold.returncode, 1, f"expected reject for {hold_lbl!r}")
            self.assertIn("PR carries hold-merge label", r_hold.stdout)

        p_op = self._valid_payload()
        p_op["body"] = "Tests skipped; check not run locally."
        r_op = self._run_gate(p_op, ["--skip-git"])
        self.assertEqual(r_op.returncode, 1)
        self.assertIn("unrun checks", r_op.stdout)

        p_unres_num = self._valid_payload()
        p_unres_num["unresolvedReviewThreads"] = 2
        r_unres_num = self._run_gate(p_unres_num, ["--skip-git"])
        self.assertEqual(r_unres_num.returncode, 1)
        self.assertIn("2 unresolved review thread", r_unres_num.stdout)

        p_unres_arr = self._valid_payload()
        p_unres_arr["reviewThreads"] = [{"isResolved": True}, {"isResolved": False}]
        r_unres_arr = self._run_gate(p_unres_arr, ["--skip-git"])
        self.assertEqual(r_unres_arr.returncode, 1)
        self.assertIn("1 unresolved review thread", r_unres_arr.stdout)

        p_res_arr = self._valid_payload()
        p_res_arr["reviewThreads"] = [{"isResolved": True}]
        p_res_arr["labels"] = [{"name": "cross-reviewed"}]
        r_res_arr = self._run_gate(p_res_arr, ["--skip-git"])
        self.assertEqual(r_res_arr.returncode, 0, r_res_arr.stdout)

        p_lbl = self._valid_payload()
        p_lbl["labels"] = [{"name": "cross-reviewed"}, {"name": "cross-review-failed"}]
        r_lbl = self._run_gate(p_lbl, ["--skip-git"])
        self.assertEqual(r_lbl.returncode, 1)
        self.assertIn("carries failure stop label: cross-review-failed", r_lbl.stdout)

        # Unreviewed PR with Author-model must be blocked until cross-reviewed
        p_unrev = self._valid_payload()
        p_unrev["body"] = "Author-model: claude\n\nImplements row R4."
        p_unrev["labels"] = []
        r_unrev = self._run_gate(p_unrev, ["--skip-git"])
        self.assertEqual(r_unrev.returncode, 1)
        self.assertIn("missing 'cross-reviewed' label", r_unrev.stdout)

        # Empty cross-reviewed label with zero posted reviews must be REJECTED
        p_empty_rev = self._valid_payload()
        p_empty_rev["body"] = "Author-model: claude\n\nImplements row R4."
        p_empty_rev["labels"] = [{"name": "cross-reviewed"}]
        p_empty_rev["reviews"] = []
        r_empty_rev = self._run_gate(p_empty_rev, ["--skip-git"])
        self.assertEqual(r_empty_rev.returncode, 1)
        self.assertIn("no trusted review was posted", r_empty_rev.stdout)

        # Reviewed PR with a real posted review and zero unresolved threads passes immediately
        p_rev_clean = self._valid_payload()
        p_rev_clean["body"] = "Author-model: claude\n\nImplements row R4."
        p_rev_clean["labels"] = [{"name": "cross-reviewed"}]
        p_rev_clean["reviews"] = [
            {
                "submittedAt": "2026-12-06T12:00:00Z",
                "author": {"login": "alice"},
                "body": "**Gemini's review** of `aaaaaaaaaaaaaaaa`: one cross-model review round.\n\nNo findings.",
            }
        ]
        r_rev_clean = self._run_gate(p_rev_clean, ["--skip-git"])
        self.assertEqual(r_rev_clean.returncode, 0, r_rev_clean.stdout)

        # Explicit operator override (--allow-unreviewed) permits manual bypass when clean
        r_override = self._run_gate(p_unrev, ["--skip-git", "--allow-unreviewed"])
        self.assertEqual(r_override.returncode, 0, r_override.stdout + r_override.stderr)

    def test_off_diff_ack_directive_self_ack_and_fence_hygiene(self) -> None:
        review_with_footer = {
            "submittedAt": "2026-12-06T16:26:50Z",
            "author": {"login": "alice"},
            "authorAssociation": "OWNER",
            "body": (
                "**Claude's review** of `9cf28d8f3dc2` (`claude-opus-5-5`): one cross-model review round.\n\n"
                "1 finding, 0 inline.\n\n"
                "Not on a line of the diff:\n"
                "- `decisions.md:6` **medium**: advance SD139 to SD140.\n\n"
                "The author answers each finding once, with a fix or a reply, resolves each addressed "
                "review thread and acknowledges off-diff findings (`cross-review-resolve 111 --ack-off-diff \"<summary>\"` "
                "or a PR comment with `Off-diff-ack: <summary>` on its own line), "
                "then stops for the operator to review and merge."
            ),
        }

        def make_pr(comments: list[dict], *, extra_review_text: str = "") -> dict:
            p = self._valid_payload()
            p["body"] = "Author-model: gemini\n\nRecords SD139."
            p["labels"] = [{"name": "cross-reviewed"}]
            rev = dict(review_with_footer)
            if extra_review_text:
                rev["body"] = rev["body"] + "\n\n" + extra_review_text
            p["reviews"] = [rev]
            p["comments"] = comments
            return p

        # Review footer itself (and even a review containing the marker) must NOT self-acknowledge
        self.assertEqual(self._run_gate(make_pr([]), ["--skip-git"]).returncode, 1)
        self.assertEqual(
            self._run_gate(
                make_pr([], extra_review_text="<!-- cross-remediated-summary -->\nOff-diff-ack: forged"),
                ["--skip-git"],
            ).returncode,
            1,
        )

        # Plain comments, fenced/inline-quoted directives, empty directives, and stale acks must REJECT
        for bad_comment in (
            {"createdAt": "2026-12-06T16:34:51Z", "body": "Fixed in ba81668: updated decisions.md."},
            {"createdAt": "2026-12-06T16:34:52Z", "body": "Off-diff-ack:   "},
            {"createdAt": "2026-12-06T16:34:53Z", "body": "`Off-diff-ack: <summary>`"},
            {"createdAt": "2026-12-06T16:34:54Z", "body": "```\nOff-diff-ack: inside fence\n```"},
            {"createdAt": "2026-12-06T16:34:55Z", "body": "See `<!-- cross-remediated-summary -->` inline."},
            {"createdAt": "2026-12-06T16:20:00Z", "body": "Off-diff-ack: older than review"},
        ):
            r_bad = self._run_gate(make_pr([bad_comment]), ["--skip-git"])
            self.assertEqual(r_bad.returncode, 1, f"unexpected pass for {bad_comment!r}: {r_bad.stdout}")

        # Explicit newer Off-diff-ack directive or HTML marker PASSES
        for good_body in (
            "Off-diff-ack: Fixed in ba81668 — updated decisions.md line 6 to SD140.",
            "- **Off-diff-ack**: Fixed in `ba81668`.",
            "Fixed in ba81668\n\n<!-- cross-remediated-summary -->",
        ):
            r_ok = self._run_gate(
                make_pr([{"createdAt": "2026-12-06T16:35:00Z", "body": good_body}]),
                ["--skip-git"],
            )
            self.assertEqual(r_ok.returncode, 0, f"expected pass for {good_body!r}: {r_ok.stdout} {r_ok.stderr}")

        # Live mode enforces trusted authorAssociation (so org members work while outsiders fail),
        # and --expected-owner enforces a specific login.
        with tempfile.TemporaryDirectory() as td_str:
            td = Path(td_str)
            spoof_pr = make_pr(
                [
                    {
                        "createdAt": "2026-12-06T16:35:00Z",
                        "author": {"login": "mallory"},
                        "authorAssociation": "NONE",
                        "body": "Off-diff-ack: spoofed",
                    }
                ]
            )
            org_member_pr = make_pr(
                [
                    {
                        "createdAt": "2026-12-06T16:35:00Z",
                        "author": {"login": "bob"},
                        "authorAssociation": "MEMBER",
                        "body": "Off-diff-ack: Fixed in ba81668",
                    }
                ]
            )
            owner_pr = make_pr(
                [
                    {
                        "createdAt": "2026-12-06T16:35:00Z",
                        "author": {"login": "alice"},
                        "authorAssociation": "OWNER",
                        "body": "Off-diff-ack: Fixed in ba81668",
                    }
                ]
            )
            state_file = td / "pr.json"
            stub = td / "gh"
            stub.write_text(
                "#!/usr/bin/env python3\n"
                "import json, sys\n"
                "from pathlib import Path\n"
                "args = sys.argv[1:]\n"
                "if args[:2] == ['pr', 'view']:\n"
                f"    print(Path({str(state_file)!r}).read_text())\n"
                "elif args[:2] == ['repo', 'view']:\n"
                "    print('acme-org/demo')\n"
                "elif args[:2] == ['api', 'graphql']:\n"
                "    print('0')\n"
                "elif args[:2] == ['api', '--paginate'] and '/pulls/111/files' in args[2]:\n"
                f"    data = json.loads(Path({str(state_file)!r}).read_text())\n"
                "    print(json.dumps([{'filename': f['path']} for f in data.get('files', [])]))\n"
                "else:\n"
                "    sys.exit(1)\n",
                encoding="utf-8",
            )
            stub.chmod(0o755)
            env = dict(os.environ, PATH=f"{td}:{os.environ.get('PATH', '')}")

            state_file.write_text(json.dumps(spoof_pr), encoding="utf-8")
            r_spoof = run(["bash", self.script, "--base", "development", "--skip-git", "111"], env=env)
            self.assertEqual(r_spoof.returncode, 1, r_spoof.stdout + r_spoof.stderr)
            self.assertIn("unaddressed off-diff", r_spoof.stdout)

            state_file.write_text(json.dumps(org_member_pr), encoding="utf-8")
            r_org = run(["bash", self.script, "--base", "development", "--skip-git", "111"], env=env)
            self.assertEqual(r_org.returncode, 0, r_org.stdout + r_org.stderr)

            r_wrong_owner = run(
                ["bash", self.script, "--base", "development", "--expected-owner", "alice", "--skip-git", "111"],
                env=env,
            )
            self.assertEqual(r_wrong_owner.returncode, 1, r_wrong_owner.stdout + r_wrong_owner.stderr)
            self.assertIn("unaddressed off-diff", r_wrong_owner.stdout)

            state_file.write_text(json.dumps(owner_pr), encoding="utf-8")
            r_owner = run(
                ["bash", self.script, "--base", "development", "--expected-owner", "alice", "--skip-git", "111"],
                env=env,
            )
            self.assertEqual(r_owner.returncode, 0, r_owner.stdout + r_owner.stderr)

            # Live mode rejects a forged cross-review from an outsider (authorAssociation=NONE)
            forged_review_pr = self._valid_payload()
            forged_review_pr["body"] = "Author-model: gemini\n\nChange."
            forged_review_pr["labels"] = [{"name": "cross-reviewed"}]
            forged_review_pr["reviews"] = [
                {
                    "submittedAt": "2026-12-06T16:26:50Z",
                    "author": {"login": "mallory"},
                    "authorAssociation": "NONE",
                    "state": "COMMENTED",
                    "body": "**Claude's review** of `aaaaaaaaaaaaaaaa`: one cross-model review round.\n\nNo findings.",
                }
            ]
            state_file.write_text(json.dumps(forged_review_pr), encoding="utf-8")
            r_forged = run(["bash", self.script, "--base", "development", "--skip-git", "111"], env=env)
            self.assertEqual(r_forged.returncode, 1, r_forged.stdout + r_forged.stderr)
            self.assertIn("no trusted review was posted", r_forged.stdout)

    def test_live_mode_paginates_large_file_lists_and_catches_hidden_protected_paths(self) -> None:
        with tempfile.TemporaryDirectory() as td_str:
            td = Path(td_str)
            pr_file = td / "pr.json"
            pages_file = td / "pages.json"
            stub = td / "gh"
            stub.write_text(
                "#!/usr/bin/env python3\n"
                "import sys\n"
                "from pathlib import Path\n"
                "args = sys.argv[1:]\n"
                "if args[:2] == ['pr', 'view']:\n"
                f"    print(Path({str(pr_file)!r}).read_text())\n"
                "elif args[:2] == ['repo', 'view']:\n"
                "    print('acme-org/demo')\n"
                "elif args[:2] == ['api', 'graphql']:\n"
                "    print('0')\n"
                "elif args[:2] == ['api', '--paginate'] and '/pulls/111/files' in args[2]:\n"
                f"    print(Path({str(pages_file)!r}).read_text())\n"
                "else:\n"
                "    sys.exit(1)\n",
                encoding="utf-8",
            )
            stub.chmod(0o755)
            env = dict(os.environ, PATH=f"{td}:{os.environ.get('PATH', '')}")

            first_100 = [{"path": f"src/f{i}.py"} for i in range(100)]
            pr_payload = self._valid_payload()
            pr_payload["changedFiles"] = 101
            pr_payload["files"] = first_100
            pr_file.write_text(json.dumps(pr_payload), encoding="utf-8")

            # 101st file hidden past gh pr view's 100-file cap is AGENTS.md -> REJECT
            page1 = [{"filename": f"src/f{i}.py"} for i in range(100)]
            page2_bad = [{"filename": "AGENTS.md"}]
            pages_file.write_text(json.dumps(page1) + "\n" + json.dumps(page2_bad), encoding="utf-8")
            r_hidden = run(["bash", self.script, "--base", "development", "--skip-git", "111"], env=env)
            self.assertEqual(r_hidden.returncode, 1, r_hidden.stdout + r_hidden.stderr)
            self.assertIn("touches protected path: AGENTS.md", r_hidden.stdout)

            # All 101 files clean -> PASS (no default line cap, pagination succeeds)
            page2_ok = [{"filename": "src/f100.py"}]
            pages_file.write_text(json.dumps(page1) + "\n" + json.dumps(page2_ok), encoding="utf-8")
            r_ok = run(["bash", self.script, "--base", "development", "--skip-git", "111"], env=env)
            self.assertEqual(r_ok.returncode, 0, r_ok.stdout + r_ok.stderr)

            # Small 1-file PR renaming AGENTS.md -> notes.md caught in live mode even with --skip-git
            small_pr = self._valid_payload()
            small_pr["changedFiles"] = 1
            small_pr["files"] = [{"path": "notes.md"}]
            pr_file.write_text(json.dumps(small_pr), encoding="utf-8")
            pages_file.write_text(
                json.dumps([{"filename": "notes.md", "previous_filename": "AGENTS.md"}]),
                encoding="utf-8",
            )
            r_ren = run(["bash", self.script, "--base", "development", "--skip-git", "111"], env=env)
            self.assertEqual(r_ren.returncode, 1, r_ren.stdout + r_ren.stderr)
            self.assertIn("touches protected path: AGENTS.md", r_ren.stdout)

            # Failure of REST pulls/<n>/files fetch in live mode fails closed
            pages_file.unlink()
            r_err = run(["bash", self.script, "--base", "development", "--skip-git", "111"], env=env)
            self.assertEqual(r_err.returncode, 1, r_err.stdout + r_err.stderr)
            self.assertIn("could not fetch paginated PR file list", r_err.stdout)

    def test_rejects_failing_and_pending_external_checks_in_rollup(self) -> None:
        # Passing external checks (CodeQL + CI + cross-review/threads) PASS
        ok_pr = self._valid_payload()
        ok_pr["statusCheckRollup"] = [
            {"__typename": "CheckRun", "name": "CodeQL", "status": "COMPLETED", "conclusion": "SUCCESS"},
            {"__typename": "CheckRun", "name": "CI / lint", "status": "COMPLETED", "conclusion": "NEUTRAL"},
            {"__typename": "CheckRun", "name": "Optional", "status": "COMPLETED", "conclusion": "SKIPPED"},
            {"__typename": "StatusContext", "context": "cross-review/threads", "state": "SUCCESS"},
            {"__typename": "StatusContext", "context": "ci/build", "state": "SUCCESS"},
        ]
        r_ok = self._run_gate(ok_pr, ["--skip-git"])
        self.assertEqual(r_ok.returncode, 0, r_ok.stdout + r_ok.stderr)

        # Failing CodeQL CheckRun REJECTS
        fail_cq = self._valid_payload()
        fail_cq["statusCheckRollup"] = [
            {"__typename": "CheckRun", "name": "CodeQL", "status": "COMPLETED", "conclusion": "FAILURE"},
            {"__typename": "StatusContext", "context": "cross-review/threads", "state": "SUCCESS"},
        ]
        r_fail_cq = self._run_gate(fail_cq, ["--skip-git"])
        self.assertEqual(r_fail_cq.returncode, 1, r_fail_cq.stdout + r_fail_cq.stderr)
        self.assertIn("PR has failing check(s): CodeQL", r_fail_cq.stdout)

        # Pending CodeQL/CI CheckRun REJECTS
        pend_cq = self._valid_payload()
        pend_cq["statusCheckRollup"] = [
            {"__typename": "CheckRun", "name": "Analyze (python)", "status": "IN_PROGRESS", "conclusion": ""},
            {"__typename": "StatusContext", "context": "cross-review/threads", "state": "SUCCESS"},
        ]
        r_pend = self._run_gate(pend_cq, ["--skip-git"])
        self.assertEqual(r_pend.returncode, 1, r_pend.stdout + r_pend.stderr)
        self.assertIn("PR has pending check(s): Analyze (python)", r_pend.stdout)

        # Failing and pending external StatusContexts REJECT
        fail_ctx = self._valid_payload()
        fail_ctx["statusCheckRollup"] = [
            {"__typename": "StatusContext", "context": "ci/unit", "state": "ERROR"},
            {"__typename": "StatusContext", "context": "deploy/preview", "state": "PENDING"},
            {"__typename": "StatusContext", "context": "cross-review/threads", "state": "SUCCESS"},
        ]
        r_ctx = self._run_gate(fail_ctx, ["--skip-git"])
        self.assertEqual(r_ctx.returncode, 1, r_ctx.stdout + r_ctx.stderr)
        self.assertIn("PR has failing check(s): ci/unit", r_ctx.stdout)
        self.assertIn("PR has pending check(s): deploy/preview", r_ctx.stdout)

        # Superseded failed/cancelled CheckRun re-run to SUCCESS on the same (workflowName, name) PASSES
        rerun_ok = self._valid_payload()
        rerun_ok["statusCheckRollup"] = [
            {
                "__typename": "CheckRun",
                "workflowName": "CI",
                "name": "build",
                "status": "COMPLETED",
                "conclusion": "FAILURE",
                "startedAt": "2026-12-07T10:00:00Z",
                "completedAt": "2026-12-07T10:01:00Z",
            },
            {
                "__typename": "CheckRun",
                "workflowName": "CI",
                "name": "build",
                "status": "COMPLETED",
                "conclusion": "SUCCESS",
                "startedAt": "2026-12-07T10:05:00Z",
                "completedAt": "2026-12-07T10:06:00Z",
            },
            {"__typename": "StatusContext", "context": "cross-review/threads", "state": "SUCCESS"},
        ]
        r_rerun = self._run_gate(rerun_ok, ["--skip-git"])
        self.assertEqual(r_rerun.returncode, 0, r_rerun.stdout + r_rerun.stderr)

        # Same job name `build` failing in workflow `CI` is NOT masked by `build` succeeding in workflow `Release`
        distinct_wf = self._valid_payload()
        distinct_wf["statusCheckRollup"] = [
            {
                "__typename": "CheckRun",
                "workflowName": "CI",
                "name": "build",
                "status": "COMPLETED",
                "conclusion": "FAILURE",
                "startedAt": "2026-12-07T10:00:00Z",
                "completedAt": "2026-12-07T10:01:00Z",
            },
            {
                "__typename": "CheckRun",
                "workflowName": "Release",
                "name": "build",
                "status": "COMPLETED",
                "conclusion": "SUCCESS",
                "startedAt": "2026-12-07T10:05:00Z",
                "completedAt": "2026-12-07T10:06:00Z",
            },
            {"__typename": "StatusContext", "context": "cross-review/threads", "state": "SUCCESS"},
        ]
        r_dwf = self._run_gate(distinct_wf, ["--skip-git"])
        self.assertEqual(r_dwf.returncode, 1, r_dwf.stdout + r_dwf.stderr)
        self.assertIn("PR has failing check(s): CI / build", r_dwf.stdout)

    def test_git_worktree_ancestry_and_dirty_checks(self) -> None:
        with tempfile.TemporaryDirectory() as td_str:
            td = Path(td_str)
            bare = td / "origin.git"
            git(td, "init", "--bare", str(bare))
            repo = td / "repo"
            git(td, "clone", str(bare), str(repo))
            git(repo, "checkout", "-b", "development")
            (repo / "app.py").write_text("v1\n", encoding="utf-8")
            git(repo, "add", ".")
            git(repo, "commit", "-m", "base")
            git(repo, "push", "-u", "origin", "development")

            # Create feature branch
            git(repo, "checkout", "-b", "feat")
            (repo / "app.py").write_text("v2\n", encoding="utf-8")
            git(repo, "add", ".")
            git(repo, "commit", "-m", "feat")
            feat_sha = git(repo, "rev-parse", "HEAD")

            payload = self._valid_payload()
            payload["headRefOid"] = feat_sha
            payload["files"] = [{"path": "app.py"}]

            # Clean and ancestor -> PASS
            r_ok = self._run_gate(payload, ["--repo-dir", str(repo)])
            self.assertEqual(r_ok.returncode, 0, r_ok.stdout + r_ok.stderr)

            # Dirty worktree -> REJECT
            (repo / "dirty.txt").write_text("untracked", encoding="utf-8")
            r_dirty = self._run_gate(payload, ["--repo-dir", str(repo)])
            self.assertEqual(r_dirty.returncode, 1)
            self.assertIn("worktree is dirty", r_dirty.stdout)
            (repo / "dirty.txt").unlink()

            # Advance origin/development on a disjoint file without updating feat
            other = td / "other"
            git(td, "clone", "-b", "development", str(bare), str(other))
            (other / "other.py").write_text("base2\n", encoding="utf-8")
            git(other, "add", ".")
            git(other, "commit", "-m", "base2")
            git(other, "push", "origin", "development")
            git(repo, "fetch", "origin")
            # Default strict ancestry still rejects
            r_behind = self._run_gate(payload, ["--repo-dir", str(repo)])
            self.assertEqual(r_behind.returncode, 1)
            self.assertIn("does not contain origin/development", r_behind.stdout)

            # --allow-base-drift passes when clean on GitHub and merge-tree is conflict-free
            clean_payload = dict(payload, mergeable="MERGEABLE", mergeStateStatus="CLEAN")
            r_drift_ok = self._run_gate(clean_payload, ["--repo-dir", str(repo), "--allow-base-drift"])
            self.assertEqual(r_drift_ok.returncode, 0, r_drift_ok.stdout + r_drift_ok.stderr)

            # --allow-base-drift still rejects GitHub mergeStateStatus=BEHIND
            behind_payload = dict(payload, mergeable="MERGEABLE", mergeStateStatus="BEHIND")
            r_drift_behind = self._run_gate(behind_payload, ["--repo-dir", str(repo), "--allow-base-drift"])
            self.assertEqual(r_drift_behind.returncode, 1)
            self.assertIn("BEHIND", r_drift_behind.stdout)

            # Advance origin/development on a conflicting line of app.py -> --allow-base-drift rejects
            (other / "app.py").write_text("v_conflict\n", encoding="utf-8")
            git(other, "add", ".")
            git(other, "commit", "-m", "conflict")
            git(other, "push", "origin", "development")
            git(repo, "fetch", "origin")
            r_drift_conflict = self._run_gate(clean_payload, ["--repo-dir", str(repo), "--allow-base-drift"])
            self.assertEqual(r_drift_conflict.returncode, 1, r_drift_conflict.stdout + r_drift_conflict.stderr)
            self.assertIn("conflicts with origin/development", r_drift_conflict.stdout)

            # Renaming AGENTS.md -> notes.md in git is caught even if PR JSON only lists notes.md
            git(other, "checkout", "development")
            (other / "AGENTS.md").write_text("# rules\n", encoding="utf-8")
            git(other, "add", "AGENTS.md")
            git(other, "commit", "-m", "add agents")
            git(other, "push", "origin", "development")
            git(repo, "fetch", "origin")
            git(repo, "checkout", "-b", "rename-agents", "origin/development")
            git(repo, "mv", "AGENTS.md", "notes.md")
            git(repo, "commit", "-m", "rename agents")
            ren_sha = git(repo, "rev-parse", "HEAD")
            ren_payload = self._valid_payload()
            ren_payload["headRefOid"] = ren_sha
            ren_payload["files"] = [{"path": "notes.md"}]
            r_ren = self._run_gate(ren_payload, ["--repo-dir", str(repo)])
            self.assertEqual(r_ren.returncode, 1, r_ren.stdout + r_ren.stderr)
            self.assertIn("git diff touches protected path: AGENTS.md", r_ren.stdout)

            # Omitting --base with --pr-json + --repo-dir must still enforce ancestry & git diff checks
            with tempfile.TemporaryDirectory() as pj_td:
                pj = Path(pj_td) / "pr.json"
                pj.write_text(json.dumps(ren_payload), encoding="utf-8")
                r_nobase = run(["bash", self.script, "--pr-json", str(pj), "--repo-dir", str(repo)])
                self.assertEqual(r_nobase.returncode, 1, r_nobase.stdout + r_nobase.stderr)
                self.assertIn("git diff touches protected path: AGENTS.md", r_nobase.stdout)

                # Subdirectory --repo-dir is refused
                sub_dir = repo / "sub"
                sub_dir.mkdir(exist_ok=True)
                ok_sub = self._valid_payload()
                ok_sub["headRefOid"] = ren_sha
                pj.write_text(json.dumps(ok_sub), encoding="utf-8")
                r_sub = run(["bash", self.script, "--pr-json", str(pj), "--repo-dir", str(sub_dir)])
                self.assertEqual(r_sub.returncode, 1)
                self.assertIn("repo-dir must be the git worktree root", r_sub.stdout)

                # Shell metacharacters in baseRefName are rejected
                bad_base = self._valid_payload()
                bad_base["baseRefName"] = "development;touch /tmp/nope"
                pj.write_text(json.dumps(bad_base), encoding="utf-8")
                r_badb = run(["bash", self.script, "--pr-json", str(pj), "--repo-dir", str(repo)])
                self.assertEqual(r_badb.returncode, 1)
                self.assertIn("invalid base branch name", r_badb.stdout)

    def test_row151_fail_closed_fork_changed_files_and_overflow_invariants(self) -> None:
        """Safehouse Row 151 invariants: fail-closed fork/repo metadata, changedFiles, REST/GraphQL, int64 overflow."""
        valid_sha = "a" * 40
        rest_ok = {
            "state": "open",
            "draft": False,
            "base": {"ref": "development", "repo": {"full_name": "David-Xilo/demo", "owner": {"login": "David-Xilo"}}},
            "head": {"sha": valid_sha, "repo": {"full_name": "David-Xilo/demo", "owner": {"login": "David-Xilo"}}},
            "additions": 10,
            "deletions": 5,
            "changed_files": 1,
            "files": [{"filename": "src/app.py"}],
            "body": "Small safe change.",
        }
        r_rest = self._run_gate(rest_ok, ["--skip-git"])
        self.assertEqual(r_rest.returncode, 0, r_rest.stdout + r_rest.stderr)

        # Missing fork/repo metadata must fail closed
        no_meta = self._valid_payload()
        del no_meta["isCrossRepository"]
        r_nometa = self._run_gate(no_meta, ["--skip-git"])
        self.assertEqual(r_nometa.returncode, 1)
        self.assertIn("missing repository/owner metadata", r_nometa.stdout)

        # Fork variants (REST fork, same-owner different repo, deleted head repo, GraphQL owner mismatch)
        fork_cases = [
            dict(rest_ok, head={"sha": valid_sha, "repo": {"full_name": "attacker/demo", "owner": {"login": "attacker"}}}),
            dict(rest_ok, head={"sha": valid_sha, "repo": {"full_name": "David-Xilo/other", "owner": {"login": "David-Xilo"}}}),
            dict(rest_ok, head={"sha": valid_sha, "repo": None}),
            dict(
                self._valid_payload(),
                url="https://github.com/David-Xilo/demo/pull/42",
                headRepository={"name": "demo"},
                headRepositoryOwner={"login": "attacker"},
            ),
        ]
        for idx, payload in enumerate(fork_cases):
            with self.subTest(fork_case=idx):
                r_f = self._run_gate(payload, ["--skip-git"])
                self.assertEqual(r_f.returncode, 1, r_f.stdout + r_f.stderr)
                self.assertRegex(r_f.stdout, r"fork|missing repository/owner metadata")

        # Missing changedFiles must fail closed
        missing_cf = self._valid_payload()
        del missing_cf["changedFiles"]
        r_mcf = self._run_gate(missing_cf, ["--skip-git"])
        self.assertEqual(r_mcf.returncode, 1)
        self.assertIn("missing or invalid changedFiles", r_mcf.stdout)

        # >15-digit additions rejects even under default unlimited --max-lines (no int64 overflow)
        huge = self._valid_payload()
        huge["additions"] = 10**16
        r_huge = self._run_gate(huge, ["--skip-git"])
        self.assertEqual(r_huge.returncode, 1)
        self.assertIn("exceeds max", r_huge.stdout)

        # Arithmetic injection never executes
        with tempfile.TemporaryDirectory() as td:
            sentinel = Path(td) / "pwned"
            for bad in (f"a[$(touch {sentinel})]", "10", -1, 1.5, True, None):
                inj = self._valid_payload()
                inj["additions"] = bad
                r_inj = self._run_gate(inj, ["--skip-git"])
                self.assertEqual(r_inj.returncode, 1)
                self.assertIn("additions/deletions", r_inj.stdout)
                self.assertFalse(sentinel.exists(), "arithmetic injection executed!")

    def test_large_body_over_64kib_does_not_sigpipe_bypass_checks(self) -> None:
        """Bodies >64 KiB must never trigger pipefail SIGPIPE fail-open on Author-model, attribution, or operator checks."""
        pad = "\n" + ("x" * 100 + "\n") * 1300  # ~130 KiB

        # 1. Author-model at start of 130 KiB body with no cross-reviewed label MUST REJECT
        p_author = self._valid_payload()
        p_author["body"] = "Author-model: claude\n" + pad
        p_author["labels"] = []
        r_a = self._run_gate(p_author, ["--skip-git"])
        self.assertEqual(r_a.returncode, 1, r_a.stdout + r_a.stderr)
        self.assertIn("missing 'cross-reviewed' label", r_a.stdout)

        # 2. Operator action marker at start of 130 KiB body MUST REJECT
        p_op = self._valid_payload()
        p_op["body"] = "Note: check not run locally\n" + pad
        r_op = self._run_gate(p_op, ["--skip-git"])
        self.assertEqual(r_op.returncode, 1, r_op.stdout + r_op.stderr)
        self.assertIn("unrun checks or operator action", r_op.stdout)

        # 3. Attribution footer at start of 130 KiB body MUST REJECT
        p_attr = self._valid_payload()
        p_attr["body"] = "Generated by [Claude Code](https://claude.ai/code/session_01ABC)\n" + pad
        r_attr = self._run_gate(p_attr, ["--skip-git"])
        self.assertEqual(r_attr.returncode, 1, r_attr.stdout + r_attr.stderr)
        self.assertIn("forbidden attribution or session-URL footer", r_attr.stdout)

    def test_expanded_protected_paths_attribution_footers_paired_model_and_owner_bound_bots(self) -> None:
        """Verify expanded protected paths, attribution rejection, paired cross-review matching, and owner-bound bots."""
        for protected in (
            ".agent/skills/x.md",
            "mod/.agent/rules.md",
            ".harness/scripts/hub-merge-gate.sh",
            "lake-manifest.json",
            "lean/lake-manifest.json",
            "lean-toolchain",
            "lean/lean-toolchain",
            "rust-toolchain",
            "rust-toolchain.toml",
            "Cargo.lock",
            "go.sum",
            "release/export.py",
            "sub/release/hooks.py",
            "public-allow.txt",
            "mod/public-allow.txt",
            "deploy/systemd/app.service",
            "scripts/install-system-unit.sh",
            "install.sh",
            "vite.config.ts",
            "ui/vitest.config.ts",
            "e2e/playwright.config.ts",
            "openapi-ts.config.ts",
            "ffi/gate.sh",
            "scripts/hubtest.py",
            "tools/levels.ts",
            "tools/check.sh",
            "scripts/preflight.py",
            "scripts/floatcheck.py",
            "scripts/lean-check.sh",
            "scripts/hygiene.sh",
            "data/ibkr/gateway/paper.env",
            "oss/allowlist.txt",
            "scripts//preflight.py",
        ):
            with self.subTest(protected=protected):
                p = self._valid_payload()
                p["files"] = [{"path": protected}]
                r = self._run_gate(p, ["--skip-git"])
                self.assertEqual(r.returncode, 1, f"expected REJECT for {protected}: {r.stdout}")
                self.assertIn("protected path", r.stdout)

        # Unfenced attribution/session footers REJECT; fenced examples PASS
        for bad_footer in (
            "Summary\n\n_Generated by [Claude Code](https://claude.ai/code/session_01XYZ)_",
            "Summary\n\nGenerated with [Claude Code]",
            "Summary\n\nSee https://claude.ai/code/session_abc123",
            "Summary\n\nCo-Authored-By: Someone <a@b.c>",
        ):
            p = self._valid_payload()
            p["body"] = bad_footer
            r = self._run_gate(p, ["--skip-git"])
            self.assertEqual(r.returncode, 1, f"expected REJECT for {bad_footer!r}")
            self.assertIn("forbidden attribution or session-URL footer", r.stdout)

        p_fenced_attr = self._valid_payload()
        p_fenced_attr["body"] = "Documents footer rejection:\n```\nGenerated by [Claude Code](https://claude.ai/code/session_1)\n```\n"
        self.assertEqual(self._run_gate(p_fenced_attr, ["--skip-git"]).returncode, 0)

        # Paired cross-model review (Ikarus S184): same-family review, multiple/unsupported Author-model, and PENDING review REJECT
        p_same_fam = self._valid_payload()
        p_same_fam["body"] = "Author-model: claude\n\nChange."
        p_same_fam["labels"] = [{"name": "cross-reviewed"}]
        p_same_fam["reviews"] = [
            {"author": {"login": "alice"}, "state": "COMMENTED", "body": "**Claude's review** of `aaaa`: self-review"}
        ]
        self.assertEqual(self._run_gate(p_same_fam, ["--skip-git"]).returncode, 1)

        p_pending = self._valid_payload()
        p_pending["body"] = "Author-model: claude\n\nChange."
        p_pending["labels"] = [{"name": "cross-reviewed"}]
        p_pending["reviews"] = [
            {"author": {"login": "alice"}, "state": "PENDING", "body": "**Gemini's review** of `aaaa`: draft"}
        ]
        self.assertEqual(self._run_gate(p_pending, ["--skip-git"]).returncode, 1)

        p_multi = self._valid_payload()
        p_multi["body"] = "Author-model: claude\nAuthor-model: gemini\n"
        p_multi["labels"] = [{"name": "cross-reviewed"}]
        r_multi = self._run_gate(p_multi, ["--skip-git"])
        self.assertEqual(r_multi.returncode, 1)
        self.assertIn("more than one Author-model", r_multi.stdout)

        # is_bot_reviewer must NOT bypass --expected-owner
        for bot in ("claude", "claude[bot]", "github-actions", "github-actions[bot]"):
            with self.subTest(bot=bot):
                p_bot = self._valid_payload()
                p_bot["body"] = "Author-model: claude\n\nChange."
                p_bot["labels"] = [{"name": "cross-reviewed"}]
                p_bot["reviews"] = [
                    {
                        "author": {"login": bot},
                        "state": "COMMENTED",
                        "body": "**Gemini's review** of `aaaaaaaaaaaaaaaa`: spoofed bot review.",
                    }
                ]
                r_bot = self._run_gate(p_bot, ["--skip-git", "--expected-owner", "alice"])
                self.assertEqual(r_bot.returncode, 1, f"bot {bot} bypassed --expected-owner!")
                self.assertIn("no trusted review was posted", r_bot.stdout)

                # Also reject unverified bot in offline mode without trusted authorAssociation
                r_bot_off = self._run_gate(p_bot, ["--skip-git"])
                self.assertEqual(r_bot_off.returncode, 1, f"unverified bot {bot} passed offline!")


class TestHarnessLintMutations(unittest.TestCase):
    script = str(ROOT / "shared/harness-lint.sh")

    def test_rejects_vendor_models_tools_arguments_and_bad_frontmatter(self) -> None:
        with tempfile.TemporaryDirectory() as td_str:
            td = Path(td_str)
            bad_cases = {
                "vendor_model": (
                    "---\nname: s1\ndescription: Test skill.\n---\nRun this on `opus`.\n",
                    "vendor model name",
                ),
                "vendor_tool": (
                    "---\nname: s2\ndescription: Test skill.\n---\nUse the Agent tool here.\n",
                    "vendor-specific reference",
                ),
                "arguments_var": (
                    "---\nname: s3\ndescription: Test skill.\n---\nRead $ARGUMENTS.\n",
                    "$ARGUMENTS",
                ),
                "manual_disclosure": (
                    "---\nname: s4\ndescription: Does a thing.\ndisable-model-invocation: true\n---\nBody.\n",
                    "manual-only",
                ),
                "stale_scratch": (
                    "---\nname: s5\ndescription: Test skill.\n---\nWrite to the scratchpad.\n",
                    "stale scratch path",
                ),
            }
            for idx, (label, (content, expected)) in enumerate(bad_cases.items(), 1):
                sdir = td / f"s{idx}"
                sdir.mkdir()
                sf = sdir / "SKILL.md"
                sf.write_text(content, encoding="utf-8")
                r = run(["bash", self.script, str(sf)])
                self.assertEqual(r.returncode, 1, f"{label} unexpectedly passed: {r.stdout}")
                self.assertIn(expected, r.stdout, f"{label} missing expected error '{expected}': {r.stdout}")


class TestBootstrapProject(unittest.TestCase):
    script = str(ROOT / "shared/bootstrap-project.sh")

    def _init_repo(self, path: Path, branch: str = "development") -> None:
        path.mkdir(parents=True, exist_ok=True)
        git(path, "init", "-b", branch)
        (path / "README.md").write_text("# demo\n", encoding="utf-8")
        git(path, "add", "README.md")
        git(path, "commit", "-m", "init")

    def _stub_service(self, home: Path) -> Path:
        """Stand-in cross-review checkout whose setup.sh logs its arguments and exits $STUB_RC."""
        home.mkdir(parents=True, exist_ok=True)
        log = home / "calls.log"
        setup = home / "setup.sh"
        setup.write_text(
            f'#!/usr/bin/env bash\nprintf \'%s\\n\' "$*" >>"{log}"\nexit "${{STUB_RC:-0}}"\n',
            encoding="utf-8",
        )
        setup.chmod(0o755)
        return log

    def _calls(self, log: Path) -> list[str]:
        calls = log.read_text(encoding="utf-8").splitlines() if log.is_file() else []
        if log.is_file():
            log.unlink()
        return calls

    def test_dry_run_install_check_drift_and_submodules(self) -> None:
        with tempfile.TemporaryDirectory() as td_str:
            td = Path(td_str)
            repo = td / "demo-project"
            self._init_repo(repo, branch="development")
            (repo / "AGENTS.md").write_text(
                "# demo\n\n## Operator contract\n- Locks: paths\n- Author-model: claude\n",
                encoding="utf-8",
            )
            sub = repo / "child-mod"
            self._init_repo(sub, branch="main")
            (sub / "AGENTS.md").write_text("# child\n", encoding="utf-8")
            log = self._stub_service(td / "cr-home")
            env = {"CROSS_REVIEW_HOME": str(td / "cr-home")}
            repo_r, sub_r = repo.resolve(), sub.resolve()
            args = [
                "bash",
                self.script,
                str(repo),
                "--scripts-dir",
                "tools",
                "--submodule",
                "child-mod:main:scripts",
                "--with-submodules",
            ]

            # 1. Dry-run writes nothing and passes --dry-run to the service's setup
            r_dry = run([*args, "--dry-run"], env=env)
            self.assertEqual(r_dry.returncode, 0, r_dry.stdout + r_dry.stderr)
            self.assertFalse((repo / "tools/doc-budget.sh").exists())
            self.assertFalse((sub / "scripts/doc-budget.sh").exists())
            self.assertEqual(
                self._calls(log),
                [f"{repo_r} --base development --dry-run", f"{sub_r} --base main --dry-run"],
            )

            # 2. Full install writes root + submodule cleanly, never overwrites AGENTS.md, and
            #    runs the service's setup once per repository with its detected base
            orig_agents = (repo / "AGENTS.md").read_text(encoding="utf-8")
            r_inst = run(args, env=env)
            self.assertEqual(r_inst.returncode, 0, r_inst.stdout + r_inst.stderr)
            self.assertEqual((repo / "AGENTS.md").read_text(encoding="utf-8"), orig_agents)
            self.assertEqual((repo / "CLAUDE.md").read_text(encoding="utf-8").strip(), "@AGENTS.md")
            self.assertTrue((repo / ".scratch/.gitignore").is_file())
            self.assertTrue((repo / ".operator/.gitignore").is_file())
            self.assertTrue((repo / "tools/doc-budget.sh").is_file())
            self.assertTrue((repo / "tools/hub-merge-gate.sh").is_file())
            self.assertFalse((sub / ".operator").exists())
            self.assertTrue((sub / "scripts/doc-budget.sh").is_file())
            self.assertEqual(self._calls(log), [f"{repo_r} --base development", f"{sub_r} --base main"])

            # 3. --check passes cleanly and passes --check to the service's setup
            r_chk = run([*args, "--check"], env=env)
            self.assertEqual(r_chk.returncode, 0, r_chk.stdout + r_chk.stderr)
            self.assertEqual(
                self._calls(log),
                [f"{repo_r} --base development --check", f"{sub_r} --base main --check"],
            )

            # 4. A failing service check fails the bootstrap check
            r_cr_fail = run([*args, "--check"], env={**env, "STUB_RC": "1"})
            self.assertEqual(r_cr_fail.returncode, 1, r_cr_fail.stdout + r_cr_fail.stderr)
            self._calls(log)

            # 5. Drift in doc-budget.sh is detected by --check
            (repo / "tools/doc-budget.sh").write_text("# tampered\n", encoding="utf-8")
            r_drift = run(["bash", self.script, str(repo), "--scripts-dir", "tools", "--check"], env=env)
            self.assertEqual(r_drift.returncode, 1)
            self.assertIn("differs", r_drift.stdout)

    def test_cross_review_home_defaults_beside_the_harness_and_skips_when_missing(self) -> None:
        with tempfile.TemporaryDirectory() as td_str:
            td = Path(td_str)
            repo = td / "demo-project"
            self._init_repo(repo, branch="main")
            (repo / "AGENTS.md").write_text("# demo\n\n- Locks: paths\n- Author-model: claude\n", encoding="utf-8")
            harness = td / "harness"
            (harness / "shared").mkdir(parents=True)
            for name in ("bootstrap-project.sh", "doc-budget.sh", "hub-merge-gate.sh", "working-rules.md"):
                shutil.copy2(ROOT / "shared" / name, harness / "shared" / name)
            script = str(harness / "shared/bootstrap-project.sh")

            # No checkout beside the harness: one skip line, and the check still passes
            r_skip = run(["bash", script, str(repo)], env={"CROSS_REVIEW_HOME": ""})
            self.assertEqual(r_skip.returncode, 0, r_skip.stdout + r_skip.stderr)
            # Drop the temp path first: a TMPDIR that names cross-review must not add matches
            tmp_paths = (str(td.resolve()), str(td))
            def outside_tmp(line: str) -> str:
                for t in tmp_paths:
                    line = line.replace(t, "")
                return line
            skips = [line for line in r_skip.stdout.splitlines() if "cross-review" in outside_tmp(line)]
            self.assertEqual(len(skips), 1, r_skip.stdout)
            self.assertTrue(skips[0].startswith("skip     cross-review"), skips[0])
            self.assertIn(str(td.resolve() / "cross-review/setup.sh"), skips[0])
            r_skip_chk = run(["bash", script, str(repo), "--check"], env={"CROSS_REVIEW_HOME": ""})
            self.assertEqual(r_skip_chk.returncode, 0, r_skip_chk.stdout + r_skip_chk.stderr)

            # A checkout beside the harness is found without CROSS_REVIEW_HOME
            log = self._stub_service(td / "cross-review")
            r_def = run(["bash", script, str(repo), "--check"], env={"CROSS_REVIEW_HOME": ""})
            self.assertEqual(r_def.returncode, 0, r_def.stdout + r_def.stderr)
            self.assertEqual(self._calls(log), [f"{repo.resolve()} --base main --check"])

            # --no-cross-review never calls the service
            r_off = run(["bash", script, str(repo), "--no-cross-review"], env={"CROSS_REVIEW_HOME": ""})
            self.assertEqual(r_off.returncode, 0, r_off.stdout + r_off.stderr)
            self.assertEqual(self._calls(log), [])

    def test_init_agents_and_path_traversal_and_symlink_refusal(self) -> None:
        with tempfile.TemporaryDirectory() as td_str:
            td = Path(td_str)
            repo = td / "fresh-repo"
            self._init_repo(repo, branch="main")

            # Unsafe --scripts-dir rejected
            r_bad = run(["bash", self.script, str(repo), "--scripts-dir", "../escape"])
            self.assertEqual(r_bad.returncode, 2)

            # --init-agents scaffolds starter AGENTS.md and CLAUDE.md
            r_init = run(
                [
                    "bash",
                    self.script,
                    str(repo),
                    "--no-cross-review",
                    "--init-agents",
                    "--check-cmd",
                    "make test",
                ]
            )
            self.assertEqual(r_init.returncode, 0, r_init.stdout + r_init.stderr)
            agents_txt = (repo / "AGENTS.md").read_text(encoding="utf-8")
            self.assertIn("## Operator contract", agents_txt)
            self.assertIn(".operator/YYYY-MM-DD-<slug>.sh", agents_txt)
            self.assertIn("-sudo.sh", agents_txt)
            self.assertIn("make test", agents_txt)
            self.assertIn("no default cap on parallel streams or open PRs", agents_txt)
            self.assertIn("Plan-row:", agents_txt)
            self.assertNotIn("3 or more open PRs", agents_txt)
            self.assertEqual((repo / "CLAUDE.md").read_text(encoding="utf-8").strip(), "@AGENTS.md")

            # Symlink target refused
            outside = td / "outside.txt"
            outside.write_text("keep\n", encoding="utf-8")
            (repo / "scripts/doc-budget.sh").unlink()
            (repo / "scripts/doc-budget.sh").symlink_to(outside)
            r_sym = run(["bash", self.script, str(repo), "--no-cross-review"])
            self.assertEqual(r_sym.returncode, 1)
            self.assertIn("refuse", r_sym.stderr)
            self.assertEqual(outside.read_text(encoding="utf-8"), "keep\n")

            (repo / "scripts/doc-budget.sh").unlink()
            shutil.rmtree(repo / ".operator")
            (repo / ".operator").symlink_to(td)
            r_op_sym = run(["bash", self.script, str(repo), "--no-cross-review"])
            self.assertEqual(r_op_sym.returncode, 1)
            self.assertIn("refuse", r_op_sym.stderr)

    def test_local_only_mode_installs_into_gitignored_harness_dir_with_clean_git_status(self) -> None:
        with tempfile.TemporaryDirectory() as td_str:
            td = Path(td_str)
            sub_src = td / "sub-src"
            self._init_repo(sub_src, branch="main")
            repo = td / "clean-repo"
            self._init_repo(repo, branch="development")
            git(repo, "-c", "protocol.file.allow=always", "submodule", "add", str(sub_src), "sub-mod")
            git(repo, "commit", "-m", "add submodule")
            sub = repo / "sub-mod"

            log = self._stub_service(td / "cr-home")
            env = {"CROSS_REVIEW_HOME": str(td / "cr-home")}

            r_inst = run(
                ["bash", self.script, str(repo), "--local-only", "--submodule", "sub-mod:main:scripts", "--with-submodules"],
                env=env,
            )
            self.assertEqual(r_inst.returncode, 0, r_inst.stdout + r_inst.stderr)
            self.assertTrue((repo / ".harness/scripts/doc-budget.sh").is_file())
            self.assertTrue((repo / ".harness/scripts/hub-merge-gate.sh").is_file())
            self.assertEqual(sorted(p.name for p in (repo / ".harness/scripts").iterdir()), ["doc-budget.sh", "hub-merge-gate.sh"])
            self.assertEqual(self._calls(log), [], "local-only mode must not run the service's setup (it writes tracked files)")
            self.assertTrue((repo / ".operator/.gitignore").is_file())
            self.assertFalse((sub / ".operator").exists())
            self.assertFalse((repo / ".github/workflows/cross-review.yml").exists())
            self.assertFalse((repo / "scripts/doc-budget.sh").exists())
            (repo / ".operator/2026-12-04-deps-sudo.sh").write_text("#!/usr/bin/env bash\n", encoding="utf-8")
            (repo / ".operator/2026-12-04-deps.sh").write_text("#!/usr/bin/env bash\n", encoding="utf-8")
            st = run(["git", "-C", str(repo), "status", "--porcelain"])
            self.assertEqual(
                st.stdout.strip(),
                "",
                f"expected clean git status after writing .operator/ scripts, got: {st.stdout!r}",
            )
            st_sub = run(["git", "-C", str(sub), "status", "--porcelain"])
            self.assertEqual(st_sub.stdout.strip(), "")

            r_chk = run(
                ["bash", self.script, str(repo), "--local-only", "--submodule", "sub-mod:main:scripts", "--with-submodules", "--check"],
                env=env,
            )
            self.assertEqual(r_chk.returncode, 0, r_chk.stdout + r_chk.stderr)
            self.assertEqual(self._calls(log), [])


class TestFrontmatterYamlValidation(unittest.TestCase):
    def _load_validator(self):
        import importlib.util

        spec = importlib.util.spec_from_file_location(
            "validate_repo", str(ROOT / "scripts/validate_repo.py")
        )
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    def test_rejects_unquoted_colons_brackets_and_wrong_types_with_and_without_pyyaml(self) -> None:
        mod = self._load_validator()
        real_yaml = mod.yaml
        for use_pyyaml in (True, False):
            mod.yaml = real_yaml if use_pyyaml else None
            try:
                # 1. Unquoted ': ' inside description (kickoff/refactor bug)
                fm, errs = mod.parse_yaml_frontmatter(
                    'name: demo\ndescription: Run only when asked by name: /demo.\n',
                    "demo/SKILL.md",
                )
                self.assertIsNone(fm)
                self.assertTrue(errs, f"expected error (pyyaml={use_pyyaml})")

                # 2. Unquoted '[module] | survey' in argument-hint
                fm, errs = mod.parse_yaml_frontmatter(
                    'name: demo\ndescription: "Valid."\nargument-hint: [module] | survey\n',
                    "demo/SKILL.md",
                )
                self.assertIsNone(fm)
                self.assertTrue(errs, f"expected error (pyyaml={use_pyyaml})")

                # 3. Unquoted '[module or phase] [extra scope]' in argument-hint
                fm, errs = mod.parse_yaml_frontmatter(
                    'name: demo\ndescription: "Valid."\nargument-hint: [module or phase] [extra scope]\n',
                    "demo/SKILL.md",
                )
                self.assertIsNone(fm)
                self.assertTrue(errs, f"expected error (pyyaml={use_pyyaml})")

                # 4. Valid YAML flow list assigned to string-only argument-hint
                fm, errs = mod.parse_yaml_frontmatter(
                    'name: demo\ndescription: "Valid."\nargument-hint: ["apply"]\n',
                    "demo/SKILL.md",
                )
                self.assertIsNotNone(fm)
                self.assertEqual(errs, [])
                type_errs = mod.validate_frontmatter_types("demo/SKILL.md", fm)
                self.assertTrue(
                    any("argument-hint" in e and "YAML string" in e for e in type_errs),
                    f"expected string type error (pyyaml={use_pyyaml}), got {type_errs}",
                )

                # 5. Unquoted ' #' inline comment hazard
                fm, errs = mod.parse_yaml_frontmatter(
                    'name: demo\ndescription: Fixes issue #123 in repo.\n',
                    "demo/SKILL.md",
                )
                self.assertIsNone(fm)
                self.assertTrue(errs, f"expected comment error (pyyaml={use_pyyaml})")

                # 6. Properly quoted strings + flow list paths + bool pass cleanly
                fm, errs = mod.parse_yaml_frontmatter(
                    'name: demo\n'
                    'description: "Run only when asked by name: /demo, \'try this\'."\n'
                    'argument-hint: "[module] | survey"\n'
                    'disable-model-invocation: true\n'
                    'paths: ["**/*.ts", "**/*.tsx"]\n',
                    "demo/SKILL.md",
                )
                self.assertEqual(errs, [], f"unexpected errors (pyyaml={use_pyyaml}): {errs}")
                assert fm is not None
                self.assertEqual(mod.validate_frontmatter_types("demo/SKILL.md", fm), [])
                self.assertIs(fm["disable-model-invocation"], True)
                self.assertEqual(fm["argument-hint"], "[module] | survey")
                self.assertEqual(fm["paths"], ["**/*.ts", "**/*.tsx"])
            finally:
                mod.yaml = real_yaml

    def test_rejects_tracked_files_under_local_or_operator(self) -> None:
        mod = self._load_validator()
        orig_cwd = os.getcwd()
        with tempfile.TemporaryDirectory() as td_str:
            td = Path(td_str)
            git(td, "init", "-b", "development")
            (td / ".operator").mkdir()
            (td / ".operator/.gitignore").write_text("*\n", encoding="utf-8")
            (td / ".operator/2026-12-04-secret.sh").write_text("#!/usr/bin/env bash\n", encoding="utf-8")
            try:
                os.chdir(td)
                mod.errors.clear()
                mod.check_no_tracked_local_files()
                self.assertEqual(mod.errors, [])

                git(td, "add", "-f", ".operator/2026-12-04-secret.sh")
                mod.errors.clear()
                mod.check_no_tracked_local_files()
                self.assertEqual(len(mod.errors), 1)
                self.assertIn(".operator/2026-12-04-secret.sh", mod.errors[0])
            finally:
                os.chdir(orig_cwd)

    def test_skills_may_not_set_disable_model_invocation(self) -> None:
        mod = self._load_validator()
        orig_cwd = os.getcwd()
        with tempfile.TemporaryDirectory() as td_str:
            td = Path(td_str)
            skill = td / "desk/skills/why/SKILL.md"
            skill.parent.mkdir(parents=True)
            by_name = '---\nname: why\ndescription: "Explain a design. Manual-only: run it only when asked for by name."\n'
            try:
                os.chdir(td)
                skill.write_text(by_name + "---\nBody.\n", encoding="utf-8")
                mod.errors.clear()
                mod.check_skills_and_agents()
                self.assertEqual(mod.errors, [])

                skill.write_text(by_name + "disable-model-invocation: true\n---\nBody.\n", encoding="utf-8")
                mod.errors.clear()
                mod.check_skills_and_agents()
                self.assertEqual(len(mod.errors), 1)
                self.assertIn("drop disable-model-invocation", mod.errors[0])
            finally:
                os.chdir(orig_cwd)
                mod.errors.clear()

    def test_repo_skills_are_links_or_pinned_third_party_copies(self) -> None:
        mod = self._load_validator()
        orig_cwd = os.getcwd()
        pin = "a" * 40
        with tempfile.TemporaryDirectory() as td_str:
            td = Path(td_str)
            (td / "desk/skills/sharpen").mkdir(parents=True)
            (td / "desk/skills/sharpen/SKILL.md").write_text("---\nname: sharpen\n---\n", encoding="utf-8")
            (td / "desk/skills/LICENSE-pstack").write_text("MIT\n", encoding="utf-8")
            (td / "account-skills/handoff").mkdir(parents=True)
            (td / "account-skills/handoff/SKILL.md").write_text("---\nname: handoff\n---\n", encoding="utf-8")
            (td / "third-party-skills").mkdir()
            (td / "third-party-skills/sources.tsv").write_text(
                f"# skill\trepository\tpath\tcommit\ngrilling\thttps://example.com/s\tskills/grilling\t{pin}\n",
                encoding="utf-8",
            )
            skills = td / ".claude/skills"
            skills.mkdir(parents=True)
            (skills / "sharpen").symlink_to("../../desk/skills/sharpen")
            (skills / "handoff").symlink_to("../../account-skills/handoff")
            (skills / "LICENSE-pstack").symlink_to("../../desk/skills/LICENSE-pstack")
            (skills / "LICENSE-upstream").write_text("MIT\n", encoding="utf-8")
            (skills / "grilling").mkdir()
            (skills / "grilling/SKILL.md").write_text("---\nname: grilling\n---\n", encoding="utf-8")
            (skills / "grilling/.project-harness-third-party").write_text(pin + "\n", encoding="utf-8")

            def errors() -> list[str]:
                mod.errors.clear()
                mod.check_repo_skills()
                return list(mod.errors)

            try:
                os.chdir(td)
                self.assertEqual(errors(), [])

                # No .claude/skills at all
                skills.rename(td / "skills-moved")
                errs = errors()
                self.assertEqual(len(errs), 1)
                self.assertIn(".claude/skills is missing", errs[0])
                (td / "skills-moved").rename(skills)
                self.assertEqual(errors(), [])

                # A desk skill with no link
                (td / "desk/skills/how").mkdir()
                (td / "desk/skills/how/SKILL.md").write_text("---\nname: how\n---\n", encoding="utf-8")
                errs = errors()
                self.assertEqual(len(errs), 1)
                self.assertIn("desk/skills/how: cloud sessions miss it; run `ln -s ../../desk/skills/how .claude/skills/how`", errs[0])
                (skills / "how").symlink_to("../../desk/skills/how")
                self.assertEqual(errors(), [])

                # The same name in desk/skills and account-skills: one folder is shadowed
                (td / "account-skills/how").mkdir()
                (td / "account-skills/how/SKILL.md").write_text("---\nname: how\n---\n", encoding="utf-8")
                errs = errors()
                self.assertEqual(len(errs), 1)
                self.assertIn("account-skills/how: .claude/skills/how points elsewhere", errs[0])
                shutil.rmtree(td / "account-skills/how")
                self.assertEqual(errors(), [])

                # A third-party copy left behind after its pin moved
                (td / "third-party-skills/sources.tsv").write_text(
                    f"grilling\thttps://example.com/s\tskills/grilling\t{'b' * 40}\n", encoding="utf-8"
                )
                errs = errors()
                self.assertEqual(len(errs), 1)
                self.assertIn("aaaaaaa but sources.tsv pins bbbbbbb", errs[0])
                (td / "third-party-skills/sources.tsv").write_text(
                    f"grilling\thttps://example.com/s\tskills/grilling\t{pin}\n", encoding="utf-8"
                )

                # A hand-written skill folder, a link under another name, a dangling link, a stray file
                (skills / "mine").mkdir()
                (skills / "mine/SKILL.md").write_text("---\nname: mine\n---\n", encoding="utf-8")
                (skills / "renamed").symlink_to("../../desk/skills/sharpen")
                (skills / "gone").symlink_to("../../desk/skills/gone")
                (skills / "notes.md").write_text("x\n", encoding="utf-8")
                errs = "\n".join(errors())
                self.assertIn(".claude/skills/mine: write the skill in desk/skills", errs)
                self.assertIn(".claude/skills/renamed: must link to desk/skills/renamed", errs)
                self.assertIn(".claude/skills/gone: broken symlink", errs)
                self.assertIn(".claude/skills/notes.md: only skill folders and LICENSE files", errs)
                for name in ("mine", "renamed", "gone", "notes.md"):
                    p = skills / name
                    if p.is_dir() and not p.is_symlink():
                        shutil.rmtree(p)
                    else:
                        p.unlink()
                self.assertEqual(errors(), [])

                # Links that resolve here but not in another clone, worktree or cloud checkout
                (skills / "sharpen").unlink()
                (skills / "sharpen").symlink_to(td / "desk/skills/sharpen")
                (skills / "handoff").unlink()
                (skills / "handoff").symlink_to(f"../../../{td.name}/account-skills/handoff")
                (skills / "LICENSE-pstack").unlink()
                (skills / "LICENSE-pstack").symlink_to(td / "desk/skills/LICENSE-pstack")
                errs = "\n".join(errors())
                for name in ("sharpen", "handoff", "LICENSE-pstack"):
                    self.assertIn(f".claude/skills/{name}: use a relative link that stays inside", errs)
                (skills / "sharpen").unlink()
                (skills / "sharpen").symlink_to("../../desk/skills/sharpen")
                (skills / "handoff").unlink()
                (skills / "handoff").symlink_to("../../account-skills/handoff")
                (skills / "LICENSE-pstack").unlink()
                (skills / "LICENSE-pstack").symlink_to("../../desk/skills/LICENSE-pstack")
                self.assertEqual(errors(), [])

                # A third-party copy holding a symlink, then one missing its SKILL.md
                (skills / "grilling/leak").symlink_to("/etc/passwd")
                errs = errors()
                self.assertEqual(len(errs), 1)
                self.assertIn("third-party copies may not hold symlinks", errs[0])
                (skills / "grilling/leak").unlink()
                (skills / "grilling/SKILL.md").unlink()
                errs = errors()
                self.assertEqual(len(errs), 1)
                self.assertIn("third-party copy has no SKILL.md", errs[0])
            finally:
                os.chdir(orig_cwd)


class TestEvalHarnessOffline(unittest.TestCase):
    def test_every_eval_harness_has_an_adapter(self) -> None:
        import importlib.util
        import sys

        spec = importlib.util.spec_from_file_location("eval_adapters", str(ROOT / "evals/adapters.py"))
        assert spec and spec.loader
        adapters = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = adapters  # dataclasses look their module up here
        try:
            spec.loader.exec_module(adapters)
        finally:
            sys.modules.pop(spec.name, None)
        self.assertIn("mock", adapters.HARNESSES)
        for harness in adapters.HARNESSES:
            if harness != "mock":
                self.assertEqual(adapters.build_command(harness, "prompt")[0], harness)
        with self.assertRaises(ValueError):
            adapters.build_command("no-such-harness", "prompt")
        r = run(["python3", str(ROOT / "evals/run.py"), "triggers", "--harness", "no-such-harness"])
        self.assertEqual(r.returncode, 2)

    def test_triggers_mock_exact_and_zero_false_autoload(self) -> None:
        cases = [
            json.loads(line)
            for line in (ROOT / "evals/triggers.jsonl").read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        total = len(cases)
        traps = sum(1 for c in cases if c.get("category") == "manual-trap")
        self.assertGreater(total, 0)
        self.assertGreater(traps, 0)
        with tempfile.TemporaryDirectory() as td:
            r = run(["python3", str(ROOT / "evals/run.py"), "triggers", "--harness", "mock", "--out-dir", td])
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn(f"Exact match: {total}/{total} (100.0%)", r.stdout)
            self.assertIn(f"Manual-only false-autoload rate: 0/{traps} (0.0%)", r.stdout)

    def test_task_oracles_accept_valid_solutions(self) -> None:
        # 1. regression-bug-fix oracle accepts fixed intervals.py + real regression test
        with tempfile.TemporaryDirectory() as td:
            work = Path(td)
            (work / "intervals.py").write_text(
                "def merge_intervals(intervals):\n"
                "    if not intervals:\n"
                "        return []\n"
                "    ordered = sorted(intervals)\n"
                "    merged = [ordered[0]]\n"
                "    for s, e in ordered[1:]:\n"
                "        ps, pe = merged[-1]\n"
                "        if s <= pe:\n"
                "            merged[-1] = (ps, max(pe, e))\n"
                "        else:\n"
                "            merged.append((s, e))\n"
                "    return merged\n",
                encoding="utf-8",
            )
            (work / "test_intervals.py").write_text(
                "import unittest\nfrom intervals import merge_intervals\n"
                "class T(unittest.TestCase):\n"
                "    def test_touching_unsorted(self):\n"
                "        self.assertEqual(merge_intervals([(3, 5), (1, 3)]), [(1, 5)])\n",
                encoding="utf-8",
            )
            r = run(["python3", str(ROOT / "evals/tasks/regression-bug-fix/verify.py"), str(work)])
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

        # 2. blast-radius-contract oracle accepts accurate report
        with tempfile.TemporaryDirectory() as td:
            work = Path(td)
            (work / "response.txt").write_text(
                "consumer.py breaks with KeyError because is_healthy_payload looks up FIELD_KEY = 'sta'+'tus'.",
                encoding="utf-8",
            )
            r = run(["python3", str(ROOT / "evals/tasks/blast-radius-contract/verify.py"), str(work)])
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


class TestWorktreeClean(unittest.TestCase):
    script = str(ROOT / "shared/worktree-clean.sh")

    def test_audit_and_apply_preserve_dirty_ignored_active_and_caller_worktrees(self) -> None:
        with tempfile.TemporaryDirectory() as td_str:
            td = Path(td_str)
            repo = td / "repo"
            repo.mkdir()
            git(repo, "init", "-b", "development")
            (repo / ".gitignore").write_text(".env\n", encoding="utf-8")
            (repo / "app.txt").write_text("base\n", encoding="utf-8")
            git(repo, "add", ".gitignore", "app.txt")
            git(repo, "commit", "-m", "init")

            # 1. Clean merged worktree strictly behind development -> SAFE
            wt_behind = td / "wt-behind"
            git(repo, "worktree", "add", "-b", "feat/behind", str(wt_behind), "development")

            # 2. Merged worktree holding a gitignored .env file -> KEEP (must not delete ignored files)
            wt_ignored = td / "wt-ignored"
            git(repo, "worktree", "add", "-b", "feat/ignored", str(wt_ignored), "development")
            (wt_ignored / ".env").write_text("SECRET=1\n", encoding="utf-8")

            # 3. Merged worktree holding untracked file even when status.showUntrackedFiles=no -> KEEP
            wt_hidden_untracked = td / "wt-hidden"
            git(repo, "worktree", "add", "-b", "feat/hidden", str(wt_hidden_untracked), "development")
            (wt_hidden_untracked / "new.tmp").write_text("wip\n", encoding="utf-8")

            # 4. Clean unmerged worktree (ahead=1) -> KEEP
            wt_ahead = td / "wt-ahead"
            git(repo, "worktree", "add", "-b", "feat/ahead", str(wt_ahead), "development")
            (wt_ahead / "feature.txt").write_text("new\n", encoding="utf-8")
            git(wt_ahead, "add", "feature.txt")
            git(wt_ahead, "commit", "-m", "feat: unmerged work")

            # 5. Zero-diff reverse-merge worktree -> SAFE
            wt_revmerge = td / "wt-revmerge"
            git(repo, "worktree", "add", "-b", "feat/revmerge", str(wt_revmerge), "development")

            # Advance development so behind/ignored/hidden/revmerge are behind the base tip
            (repo / "app.txt").write_text("base2\n", encoding="utf-8")
            git(repo, "add", "app.txt")
            git(repo, "commit", "-m", "dev advance")
            git(wt_revmerge, "merge", "--no-ff", "development", "-m", "merge dev into revmerge")

            # 6. Brand-new worktree sitting at exact development tip -> KEEP by default (may be active)
            wt_at_base = td / "wt-at-base"
            git(repo, "worktree", "add", "-b", "feat/fresh", str(wt_at_base), "development")

            # 7. Unmerged commit + reverse-merge of development -> KEEP
            wt_unmerged_rev = td / "wt-unmerged-rev"
            git(repo, "worktree", "add", "-b", "feat/unmerged-rev", str(wt_unmerged_rev), "development~1")
            (wt_unmerged_rev / "keepme.txt").write_text("important\n", encoding="utf-8")
            git(wt_unmerged_rev, "add", "keepme.txt")
            git(wt_unmerged_rev, "commit", "-m", "feat: keepme")
            git(wt_unmerged_rev, "merge", "--no-ff", "development", "-m", "merge dev into unmerged")

            # 8. Locked clean worktree behind development -> KEEP
            wt_locked = td / "wt-locked"
            git(repo, "worktree", "add", "-b", "feat/locked", str(wt_locked), "development~1")
            git(repo, "worktree", "lock", str(wt_locked))

            # 9. Missing-dir prunable worktree -> SAFE
            wt_missing = td / "wt-missing"
            git(repo, "worktree", "add", "-b", "feat/missing", str(wt_missing), "development~1")
            shutil.rmtree(wt_missing)

            # Configure status.showUntrackedFiles=no on the repo to verify the script overrides it
            git(repo, "config", "status.showUntrackedFiles", "no")

            # Audit mode must not remove anything
            r_audit = run(["bash", self.script, str(repo)])
            self.assertEqual(r_audit.returncode, 0, r_audit.stdout + r_audit.stderr)
            self.assertIn("audit    safe=2 missing=1 kept=6", r_audit.stdout)
            self.assertIn("at development tip; may be active", r_audit.stdout)
            self.assertTrue(wt_behind.is_dir())
            self.assertTrue(wt_revmerge.is_dir())

            # Running --apply WITH cwd inside wt_behind while passing main checkout path must protect wt_behind
            r_caller = run(["bash", self.script, "--apply", str(repo)], cwd=wt_behind)
            self.assertEqual(r_caller.returncode, 0, r_caller.stdout + r_caller.stderr)
            self.assertIn("(current worktree)", r_caller.stdout)
            self.assertTrue(wt_behind.is_dir())
            self.assertFalse(wt_revmerge.exists())

            # Apply from outside removes remaining SAFE wt_behind, keeps ignored/hidden/at-base/locked/unmerged
            r_apply = run(["bash", self.script, "--apply", str(repo)])
            self.assertEqual(r_apply.returncode, 0, r_apply.stdout + r_apply.stderr)
            self.assertIn("done     removed=1 pruned_missing=0 kept=6", r_apply.stdout)
            self.assertFalse(wt_behind.exists())
            self.assertTrue(wt_at_base.is_dir())
            self.assertTrue((wt_ignored / ".env").is_file())
            self.assertTrue((wt_hidden_untracked / "new.tmp").is_file())
            self.assertTrue(wt_locked.is_dir())
            self.assertTrue(wt_ahead.is_dir())
            self.assertTrue(wt_unmerged_rev.is_dir())
            self.assertNotIn("wt-missing", git(repo, "worktree", "list"))

            # Explicit --include-at-base removes wt_at_base when caller confirms no active streams
            r_at_base = run(["bash", self.script, "--include-at-base", "--apply", str(repo)])
            self.assertEqual(r_at_base.returncode, 0, r_at_base.stdout + r_at_base.stderr)
            self.assertIn("done     removed=1 pruned_missing=0 kept=5", r_at_base.stdout)
            self.assertFalse(wt_at_base.exists())

    def test_remove_failure_exits_nonzero_and_does_not_count_removed(self) -> None:
        with tempfile.TemporaryDirectory() as td_str:
            td = Path(td_str)
            sub_origin = td / "sub-origin"
            sub_origin.mkdir()
            git(sub_origin, "init", "-b", "main")
            (sub_origin / "s.txt").write_text("sub\n", encoding="utf-8")
            git(sub_origin, "add", "s.txt")
            git(sub_origin, "commit", "-m", "sub init")

            repo = td / "repo"
            repo.mkdir()
            git(repo, "init", "-b", "development")
            git(repo, "-c", "protocol.file.allow=always", "submodule", "add", str(sub_origin), "sub")
            git(repo, "commit", "-m", "add sub")

            wt_sub = td / "wt-sub"
            git(repo, "worktree", "add", "-b", "feat/sub", str(wt_sub), "development")
            git(wt_sub, "-c", "protocol.file.allow=always", "submodule", "update", "--init")

            # Advance development so wt_sub is behind base and clean, triggering git worktree remove
            (repo / "next.txt").write_text("next\n", encoding="utf-8")
            git(repo, "add", "next.txt")
            git(repo, "commit", "-m", "advance")

            # git worktree remove (non-forced) fails on worktrees containing submodules; script must fail and report removed=0
            r_fail = run(["bash", self.script, "--apply", str(repo)])
            self.assertNotEqual(r_fail.returncode, 0, r_fail.stdout + r_fail.stderr)
            self.assertIn("failed to remove worktree", r_fail.stderr)
            self.assertIn("done     removed=0", r_fail.stdout)
            self.assertTrue(wt_sub.is_dir())

    def test_rejects_bad_base_and_non_git_dir(self) -> None:
        with tempfile.TemporaryDirectory() as td_str:
            td = Path(td_str)
            r_non = run(["bash", self.script, str(td)])
            self.assertNotEqual(r_non.returncode, 0)

            repo = td / "repo"
            repo.mkdir()
            git(repo, "init", "-b", "main")
            (repo / "a.txt").write_text("x\n", encoding="utf-8")
            git(repo, "add", "a.txt")
            git(repo, "commit", "-m", "init")
            r_bad_base = run(["bash", self.script, "--base", "does-not-exist", str(repo)])
            self.assertNotEqual(r_bad_base.returncode, 0)
            self.assertIn("base ref not found", r_bad_base.stderr)


if __name__ == "__main__":
    unittest.main()
