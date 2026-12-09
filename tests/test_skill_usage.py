"""Tests for account-skills/analyze-workflow/scripts/skill_usage.py on synthetic transcripts."""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "account-skills/analyze-workflow/scripts/skill_usage.py"
NOW = datetime(2026, 12, 8, tzinfo=timezone.utc)

_spec = importlib.util.spec_from_file_location("skill_usage", SCRIPT)
su = importlib.util.module_from_spec(_spec)
sys.modules["skill_usage"] = su
_spec.loader.exec_module(su)


def ago(days: int) -> str:
    return (NOW - timedelta(days=days)).isoformat().replace("+00:00", "Z")


def write_jsonl(path: Path, records: list[dict], compact: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    sep = (",", ":") if compact else None
    path.write_text("".join(json.dumps(r, separators=sep) + "\n" for r in records), encoding="utf-8")
    os.utime(path, (NOW.timestamp(), NOW.timestamp()))


def make_skill(folder: Path, name: str) -> Path:
    (folder / name).mkdir(parents=True, exist_ok=True)
    (folder / name / "SKILL.md").write_text(f"---\nname: {name}\ndescription: {name}\n---\n", encoding="utf-8")
    return folder / name


def run(home: Path, *extra: str) -> tuple[str, dict[str, list[str]]]:
    r = subprocess.run(
        [sys.executable, "-I", str(SCRIPT), "--home", str(home), "--now", NOW.isoformat(), "--days", "90", *extra],
        capture_output=True, text=True,
    )
    if r.returncode != 0:
        raise AssertionError(r.stdout + r.stderr)
    rows = {}
    for line in r.stdout.splitlines():
        if line.startswith("| ") and not line.startswith("| skill"):
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            rows[cells[0]] = cells  # skill, sources, invoked, read, service, last use, idle days
    return r.stdout, rows


class TestHarnessFolders(unittest.TestCase):
    """Two harnesses, a linked skill, a review service session and a short Claude Code history."""

    def setUp(self) -> None:
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        home = Path(td.name)
        for name in ("alpha", "beta", "gamma"):
            src = make_skill(home / "src", name)
            (home / ".claude/skills").mkdir(parents=True, exist_ok=True)
            (home / ".claude/skills" / name).symlink_to(src)
        (home / ".gemini/antigravity/skills").mkdir(parents=True)
        (home / ".gemini/antigravity/skills/alpha").symlink_to(home / "src/alpha")
        write_jsonl(home / ".claude/projects/p/s.jsonl", [
            {"type": "user", "uuid": "u1", "cwd": "/w", "timestamp": ago(20),
             "message": {"role": "user", "content": "<command-name>/alpha</command-name>"}},
        ], compact=True)
        logs = home / ".gemini/antigravity/brain/c1/.system_generated/logs"
        write_jsonl(logs / "transcript.jsonl", [{"type": "USER_INPUT", "created_at": ago(80), "content": "hello"}])
        write_jsonl(logs / "transcript_full.jsonl", [{"type": "USER_INPUT", "created_at": ago(5), "content": "/gamma"}])
        checkout = "/home/u/.cache/project-harness-cross-review/r/pr-1"
        write_jsonl(home / ".gemini/antigravity-cli/brain/c2/.system_generated/logs/transcript.jsonl", [
            {"type": "USER_INPUT", "created_at": ago(3), "content": f"Review the checkout at `{checkout}`."},
            {"type": "PLANNER_RESPONSE", "created_at": ago(3),
             "tool_calls": [{"name": "view_file", "args": {"AbsolutePath": f"{checkout}/skills/beta/SKILL.md"}}]},
        ])
        self.out, self.rows = run(home)

    def test_linked_skill_lists_every_harness_it_is_in(self) -> None:
        self.assertEqual(self.rows["alpha"][1], "antigravity, claude")
        self.assertEqual(self.rows["alpha"][2], "1")

    def test_reads_only_transcript_jsonl_in_both_antigravity_folders(self) -> None:
        self.assertIn("- History: antigravity, 2 transcript files", self.out)
        self.assertEqual(self.rows["gamma"][5], "—")

    def test_session_opened_on_a_review_checkout_counts_as_service(self) -> None:
        self.assertEqual(self.rows["beta"][2:5], ["0", "0", "1"])

    def test_shortest_history_bounds_the_unused_claim(self) -> None:
        self.assertIn("reach back 20 of 90 days (claude history is the shortest)", self.out)
        self.assertEqual(self.rows["gamma"][6], ">20")


class TestOtherLog(unittest.TestCase):
    """A --transcripts log in spaced JSON with tool calls in two shapes."""

    def test_uses_counted_from_tool_calls_and_user_prompts(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            for name in ("alpha", "beta", "gamma", "delta", "epsilon", "zeta"):
                make_skill(home / ".claude/skills", name)
            log = home / "other.jsonl"
            calls = lambda *c: {"role": "assistant", "timestamp": ago(2), "tool_calls": list(c)}  # noqa: E731
            write_jsonl(log, [
                {"role": "user", "timestamp": ago(2), "content": "hello"},
                {"role": "user", "timestamp": ago(2), "content": " /alpha go"},
                {"role": "user", "timestamp": ago(2), "content": "/beta/notes.md holds it"},
                {"role": "assistant", "timestamp": ago(2), "content": "I will read skills/gamma/SKILL.md",
                 "tool_calls": [{"name": "run_command", "args": {"CommandLine": "git status"},
                                 "output": "M skills/gamma/SKILL.md"}]},
                calls({"name": "write_to_file",
                       "args": {"TargetFile": "/w/skills/delta/SKILL.md", "CodeContent": "see skills/gamma/SKILL.md"}}),
                calls({"name": "view_file", "args": {"AbsolutePath": "/w/skills/delta/SKILL.md"}}),
                calls({"function": {"name": "read_file", "arguments": json.dumps({"path": "/w/skills/epsilon/SKILL.md"})}}),
                calls({"name": "invoke_subagent", "args": {"Prompt": "follow skills/zeta/SKILL.md"}}),
            ])
            _, rows = run(home, "--transcripts", str(log))
        counts = {name: rows[name][2:5] for name in rows}
        self.assertEqual(counts, {
            "alpha": ["1", "0", "0"],
            "beta": ["0", "0", "0"],
            "gamma": ["0", "0", "0"],
            "delta": ["0", "0", "0"],
            "epsilon": ["0", "1", "0"],
            "zeta": ["0", "0", "0"],
        })


class TestReadFiltering(unittest.TestCase):
    """Non-read tools and in-repo inspections do not inflate read counts; service hits do not hide them."""

    def test_ignores_bash_structured_output_and_in_project_reads(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            proj = (home / "repo").resolve()
            for name in ("alpha", "beta", "gamma", "delta"):
                src = make_skill(proj / "skills", name)
                (home / ".gemini/config/skills").mkdir(parents=True, exist_ok=True)
                (home / ".gemini/config/skills" / name).symlink_to(src)
            write_jsonl(home / ".claude/projects/repo/s1.jsonl", [
                {"type": "assistant", "uuid": "a1", "cwd": str(proj), "timestamp": ago(1),
                 "message": {"role": "assistant", "content": [
                     {"type": "tool_use", "id": "t1", "name": "Bash",
                      "input": {"command": f"ls {proj}/skills/alpha/SKILL.md"}},
                     {"type": "tool_use", "id": "t2", "name": "StructuredOutput",
                      "input": {"files": [f"{proj}/skills/alpha/SKILL.md"]}},
                     {"type": "tool_use", "id": "t3", "name": "Read",
                      "input": {"file_path": f"{proj}/skills/beta/SKILL.md"}},
                 ]}},
            ])
            write_jsonl(home / ".claude/projects/repo-other/s3.jsonl", [
                {"type": "assistant", "uuid": "a3", "cwd": f"{proj}-other", "timestamp": ago(1),
                 "message": {"role": "assistant", "content": [
                     {"type": "tool_use", "id": "t6", "name": "Read",
                      "input": {"file_path": f"{proj}/skills/gamma/SKILL.md"}},
                 ]}},
            ])
            write_jsonl(home / ".gemini/antigravity/brain/c1/.system_generated/logs/transcript.jsonl", [
                {"type": "USER_INPUT", "created_at": ago(1), "content": "Work on /other/project"},
                {"type": "PLANNER_RESPONSE", "created_at": ago(1),
                 "tool_calls": [
                     {"name": "read_file", "args": {"Path": str(home / ".gemini/config/skills/gamma/SKILL.md")}},
                     {"name": "run_command", "args": {"CommandLine": "cat skills/alpha/SKILL.md"}},
                 ]},
            ])
            checkout = "/home/u/.cache/project-harness-cross-review/r/pr-2"
            write_jsonl(home / ".claude/projects/svc/s2.jsonl", [
                {"type": "assistant", "uuid": "a2", "cwd": checkout, "timestamp": ago(1),
                 "message": {"role": "assistant", "content": [
                     {"type": "tool_use", "id": "t4", "name": "Read",
                      "input": {"file_path": f"{checkout}/skills/gamma/SKILL.md"}},
                     {"type": "tool_use", "id": "t5", "name": "Read",
                      "input": {"file_path": f"{checkout}/skills/delta/SKILL.md"}},
                 ]}},
            ])
            out, rows = run(home, "--project", str(proj))
        self.assertEqual(rows["alpha"][2:5], ["0", "0", "0"])
        self.assertEqual(rows["beta"][2:5], ["0", "0", "0"])
        self.assertEqual(rows["gamma"][2:5], ["0", "2", "1"])
        self.assertEqual(rows["delta"][2:5], ["0", "0", "1"])
        self.assertIn("Read but never invoked (check each read was a real use): gamma", out)
        self.assertIn("Service-only (check whether service-driven or unused interactively): delta", out)


class TestParsers(unittest.TestCase):
    def test_slash_command_ends_at_whitespace(self) -> None:
        self.assertEqual(su.SLASH_RE.match("/desk:how explain").group(1), "desk:how")
        self.assertEqual(su.SLASH_RE.match("/kickoff").group(1), "kickoff")
        self.assertIsNone(su.SLASH_RE.match("/decisions/2026.md"))
        self.assertIsNone(su.SLASH_RE.match("/refactor.ts"))

    def test_parse_time_scales_and_bad_values(self) -> None:
        expected = datetime(2023, 11, 14, 22, 13, 20, tzinfo=timezone.utc)
        for value in (1_700_000_000, 1.7e12, 1.7e15, 1.7e18, {"seconds": "1700000000"}, "1700000000"):
            self.assertEqual(su.parse_time(value), expected, value)
        for value in (float("inf"), float("nan"), 10**40, 10**400, "9" * 5000, "2026-13-99", True, None):
            self.assertIsNone(su.parse_time(value), value)


if __name__ == "__main__":
    unittest.main()
