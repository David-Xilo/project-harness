#!/usr/bin/env python3
"""List every installed skill and when session transcripts last show it in use.

Reads the skill folders Claude Code and Antigravity load, every SKILL.md under each
--project folder, and the JSONL transcripts both harnesses keep on this machine. Prints a
markdown table, skills with no use in the window first, and how many days of history each
harness still holds. Read-only; prints skill names, counts and dates, never prompt text.

A use is a slash command naming the skill, a skill-tool call, or a tool call that reads
its SKILL.md. A read in a session that also writes into that skill's folder is authoring,
not use. Sessions whose working folder contains a --service string count apart.

Usage: python3 -I skill_usage.py [--days 90] [--project DIR]... [--skills DIR]...
           [--transcripts DIR]... [--service TEXT]... [--home DIR] [--now ISO-TIME]
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import re
import sys
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterator

SKIP_DIRS = {".git", "node_modules", ".scratch", ".operator", ".worktrees", "worktrees", ".venv", "__pycache__"}
WRITE_TOOLS = {"Write", "Edit", "MultiEdit", "NotebookEdit"}
DELEGATE_TOOLS = {"Agent", "Task", "SendMessage"}
SERVICE_DEFAULT = "project-harness-cross-review"
COMMAND_RE = re.compile(r"<command-name>/?([^<\s]+)</command-name>")
SKILL_MD_RE = re.compile(r"skills/([A-Za-z0-9_.:-]+)/SKILL\.md")
SKILL_DIR_RE = re.compile(r"skills/([A-Za-z0-9_.:-]+)/")
SLASH_RE = re.compile(r"/([a-z0-9][a-z0-9_-]*(?::[a-z0-9][a-z0-9_-]*)?)\b")
QUICK = ("command-name", "skills/", '"Skill"', "USER_INPUT", '"content":"/', '"text":"/')
NAME_RE = re.compile(r"^name:\s*[\"']?([^\"'\n]+?)[\"']?\s*$", re.M)
DEFAULT_RETENTION_DAYS = 30


def bare(name: str) -> str:
    """`desk:how` and `how` are the same skill."""
    return name.strip().strip("/").rsplit(":", 1)[-1]


@dataclass
class Skill:
    shown: str
    sources: set[str] = field(default_factory=set)
    invoked: int = 0
    read: int = 0
    service: int = 0
    last: datetime | None = None


@dataclass
class History:
    files: int = 0
    earliest: datetime | None = None


def skill_name(skill_md: Path) -> str:
    try:
        head = skill_md.read_text(encoding="utf-8", errors="replace")[:2000]
    except OSError:
        return skill_md.parent.name
    m = NAME_RE.search(head.split("\n---", 1)[0])
    return m.group(1).strip() if m else skill_md.parent.name


def plugin_name(skills_root: Path) -> str | None:
    """A plugin's skills sit in <plugin>/skills/; its manifest names the plugin."""
    manifest = skills_root.parent / ".claude-plugin" / "plugin.json"
    try:
        return json.loads(manifest.read_text(encoding="utf-8")).get("name") or None
    except (OSError, ValueError, AttributeError):
        return None


class Inventory:
    def __init__(self) -> None:
        self.skills: dict[str, Skill] = {}
        self._seen: set[str] = set()

    def add_folder(self, skills_root: Path, source: str, plugin: str | None = None) -> None:
        for md in sorted(skills_root.glob("*/SKILL.md")):
            self.add(md, source, plugin)

    def add(self, md: Path, source: str, plugin: str | None) -> None:
        real = os.path.realpath(md)
        if real in self._seen:
            return
        self._seen.add(real)
        name = skill_name(md)
        shown = f"{plugin}:{name}" if plugin else name
        entry = self.skills.setdefault(bare(name), Skill(shown))
        entry.sources.add(source)

    def add_project(self, root: Path) -> None:
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
            if "SKILL.md" in filenames:
                md = Path(dirpath) / "SKILL.md"
                skills_root = md.parent.parent
                rel = os.path.relpath(skills_root, root)
                plugin = plugin_name(skills_root) if skills_root.name == "skills" else None
                self.add(md, f"project:{rel}", plugin)


def claude_config(home: Path, home_given: bool) -> Path:
    env = os.environ.get("CLAUDE_CONFIG_DIR")
    return Path(env) if env and not home_given else home / ".claude"


def plugin_roots(config: Path) -> Iterator[tuple[Path, str]]:
    """Skill folders of installed plugins, from the install record, else the plugin cache."""
    record = config / "plugins" / "installed_plugins.json"
    found = False
    try:
        plugins = json.loads(record.read_text(encoding="utf-8")).get("plugins", {})
    except (OSError, ValueError, AttributeError):
        plugins = {}
    for key, installs in plugins.items() if isinstance(plugins, dict) else []:
        for install in installs if isinstance(installs, list) else [installs]:
            path = install.get("installPath") if isinstance(install, dict) else None
            if path and (Path(path) / "skills").is_dir():
                found = True
                yield Path(path) / "skills", key.split("@", 1)[0]
    if not found:
        for skills in sorted(glob.glob(str(config / "plugins" / "cache" / "*" / "*" / "*" / "skills"))):
            yield Path(skills), Path(skills).parent.parent.name


def parse_time(value: object) -> datetime | None:
    if isinstance(value, dict) and "seconds" in value:
        value = value["seconds"]
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        seconds = value / 1000 if value > 1e12 else value
        return datetime.fromtimestamp(seconds, timezone.utc)
    if isinstance(value, str) and value[:4].isdigit():
        try:
            t = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
        return t if t.tzinfo else t.replace(tzinfo=timezone.utc)
    return None


def record_time(rec: dict) -> datetime | None:
    for key in ("timestamp", "created_at", "createdAt", "create_time"):
        t = parse_time(rec.get(key))
        if t:
            return t
    return None


def strings(obj: object) -> Iterator[str]:
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, dict):
        for v in obj.values():
            yield from strings(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from strings(v)


def is_claude(rec: dict) -> bool:
    return rec.get("type") in ("user", "assistant", "system") and isinstance(rec.get("message"), (dict, str, type(None)))


def claude_events(rec: dict) -> Iterator[tuple[str, str]]:
    """(kind, name) pairs from one Claude Code record; kind is invoked, read or wrote."""
    if rec.get("isMeta") or rec.get("isCompactSummary"):
        return
    message = rec.get("message")
    content = message.get("content") if isinstance(message, dict) else message
    blocks = [{"type": "text", "text": content}] if isinstance(content, str) else content or []
    for block in blocks:
        if not isinstance(block, dict):
            continue
        if rec["type"] == "user" and block.get("type") == "text":
            text = block.get("text") or ""
            commands = COMMAND_RE.findall(text)
            if not commands and (m := SLASH_RE.match(text.lstrip())):
                commands = [m.group(1)]
            for name in commands:
                yield "invoked", name
        elif rec["type"] == "assistant" and block.get("type") == "tool_use":
            tool, args = block.get("name"), block.get("input")
            if not isinstance(args, dict) or tool in DELEGATE_TOOLS:
                continue
            if tool == "Skill":
                name = args.get("skill") or args.get("command")
                if isinstance(name, str):
                    yield "invoked", name
            elif tool in WRITE_TOOLS:
                target = args.get("file_path") or args.get("notebook_path")
                for m in SKILL_DIR_RE.finditer(target if isinstance(target, str) else ""):
                    yield "wrote", m.group(1)
            else:
                for m in SKILL_MD_RE.finditer(json.dumps(args)):
                    yield "read", m.group(1)


def generic_events(rec: dict) -> Iterator[tuple[str, str]]:
    """Schema-tolerant scan for Antigravity steps and other JSONL logs."""
    if rec.get("role") in ("user", "human") or any(v == "USER_INPUT" for v in strings(rec)):
        for s in strings(rec):
            m = SLASH_RE.match(s.lstrip())
            if m:
                yield "invoked", m.group(1)
        return
    for s in strings(rec):
        for m in SKILL_MD_RE.finditer(s):
            yield "read", m.group(1)


class Scanner:
    def __init__(self, inventory: Inventory, since: datetime, services: list[str]) -> None:
        self.inv = inventory
        self.since = since
        self.services = services
        self.uuids: set[str] = set()
        self.history: dict[str, History] = {}

    def scan(self, path: Path, harness: str) -> None:
        hist = self.history.setdefault(harness, History())
        hist.files += 1
        try:
            mtime = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
        except OSError:
            return
        recent = mtime >= self.since
        events: list[tuple[str, str, datetime]] = []
        wrote: set[str] = set()
        first: datetime | None = None
        cwd: str | None = None
        try:
            with path.open(encoding="utf-8", errors="replace") as f:
                for lineno, line in enumerate(f):
                    # Until the first dated record and the first working folder are found,
                    # parse every line; after that only lines that can name a skill.
                    if lineno >= 50:
                        first, cwd = first or mtime, cwd or ""
                    if first is not None and not recent:
                        break
                    quick = recent and any(k in line for k in QUICK)
                    if not quick and first is not None and cwd is not None:
                        continue
                    try:
                        rec = json.loads(line)
                    except ValueError:
                        continue
                    if not isinstance(rec, dict):
                        continue
                    t = record_time(rec)
                    first = first or t
                    if cwd is None and isinstance(rec.get("cwd"), str):
                        cwd = rec["cwd"]
                    if not quick:
                        continue
                    uid = rec.get("uuid")
                    if isinstance(uid, str):
                        if uid in self.uuids:
                            continue
                        self.uuids.add(uid)
                    when = t or mtime
                    for kind, name in claude_events(rec) if is_claude(rec) else generic_events(rec):
                        if kind == "wrote":
                            wrote.add(bare(name))
                        elif when >= self.since:
                            events.append((kind, bare(name), when))
        except OSError:
            return
        first = first or mtime
        if hist.earliest is None or first < hist.earliest:
            hist.earliest = first
        service = bool(cwd) and any(s in cwd for s in self.services)
        for kind, name, when in events:
            skill = self.inv.skills.get(name)
            if skill is None or (kind == "read" and name in wrote):
                continue
            if service:
                skill.service += 1
            elif kind == "invoked":
                skill.invoked += 1
            else:
                skill.read += 1
            if skill.last is None or when > skill.last:
                skill.last = when


def jsonl_files(root: Path) -> list[Path]:
    if root.is_file():
        return [root]
    return sorted(p for p in root.rglob("*.jsonl") if p.is_file())


def retention(config: Path) -> tuple[int, str]:
    settings = config / "settings.json"
    try:
        value = json.loads(settings.read_text(encoding="utf-8")).get("cleanupPeriodDays")
    except FileNotFoundError:
        return DEFAULT_RETENTION_DAYS, "no settings file, default"
    except (OSError, ValueError, AttributeError):
        return DEFAULT_RETENTION_DAYS, "settings unreadable, default assumed"
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value, "cleanupPeriodDays"
    return DEFAULT_RETENTION_DAYS, "cleanupPeriodDays unset, default"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--days", type=int, default=90, help="window in days (default 90)")
    ap.add_argument("--project", action="append", default=[], help="folder whose SKILL.md files count as skills")
    ap.add_argument("--skills", action="append", default=[], help="extra folder holding <name>/SKILL.md")
    ap.add_argument("--transcripts", action="append", default=[], help="extra JSONL transcript file or folder")
    ap.add_argument("--service", action="append", default=None, help=f"working-folder text that marks an automated session (default: {SERVICE_DEFAULT})")
    ap.add_argument("--home", help="home folder to read (for tests; default: the user's home)")
    ap.add_argument("--now", help="ISO time to measure back from (for tests)")
    args = ap.parse_args()

    now = parse_time(args.now) if args.now else datetime.now(timezone.utc)
    if now is None:
        ap.error("--now must be an ISO time")
    since = now - timedelta(days=args.days)
    home = Path(args.home).expanduser() if args.home else Path.home()
    config = claude_config(home, bool(args.home))
    gemini = home / ".gemini"

    inv = Inventory()
    inv.add_folder(config / "skills", "claude")
    for root, plugin in plugin_roots(config):
        inv.add_folder(root, f"plugin:{plugin}", plugin)
    for sub in ("config/skills", "antigravity/skills", "antigravity-cli/skills", "skills"):
        inv.add_folder(gemini / sub, "antigravity")
    for extra in args.skills:
        inv.add_folder(Path(extra).expanduser(), f"folder:{extra}")
    for project in args.project:
        inv.add_project(Path(project).expanduser().resolve())
    if not inv.skills:
        print("No skills found in the harness skill folders or the named projects.")
        return 1

    scanner = Scanner(inv, since, args.service if args.service is not None else [SERVICE_DEFAULT])
    sources = [
        ("claude", sorted(p for p in (config / "projects").rglob("*.jsonl") if p.is_file()) if (config / "projects").is_dir() else []),
        ("antigravity", sorted(Path(p) for p in glob.glob(str(gemini / "antigravity" / "brain" / "*" / ".system_generated" / "logs" / "*.jsonl")))),
    ]
    for extra in args.transcripts:
        sources.append((f"other:{extra}", jsonl_files(Path(extra).expanduser())))
    for harness, files in sources:
        for path in files:
            scanner.scan(path, harness)

    print(f"# Skill use over the last {args.days} days ({since:%Y-%m-%d} to {now:%Y-%m-%d})\n")
    covered = 0
    for harness, hist in scanner.history.items():
        start = f"from {hist.earliest:%Y-%m-%d}" if hist.earliest else "with no dated record"
        print(f"- History: {harness}, {hist.files} transcript file{'s' if hist.files != 1 else ''} {start}")
        if hist.earliest:
            covered = max(covered, min(args.days, (now - hist.earliest).days))
    if not scanner.history:
        print("- History: no transcripts found on this machine")
    keep, why = retention(config)
    if "claude" in scanner.history and keep < args.days:
        print(f"- Retention: Claude Code deletes transcripts after {keep} days ({why}); uses older than that are gone.")
    if covered < args.days:
        print(f"- Short history: transcripts reach back {covered} of {args.days} days, so a skill below with no use is unused for at least {covered} days, not proven unused for {args.days}.")
    print()
    print("| skill | sources | invoked | read | service | last use | idle days |")
    print("|---|---|---|---|---|---|---|")
    rows = sorted(inv.skills.values(), key=lambda s: (s.last is not None, s.last or now, s.shown))
    for s in rows:
        last = f"{s.last:%Y-%m-%d}" if s.last else "—"
        idle = str((now - s.last).days) if s.last else f">{covered}"
        print(f"| {s.shown} | {', '.join(sorted(s.sources))} | {s.invoked} | {s.read} | {s.service} | {last} | {idle} |")
    unused = [s.shown for s in rows if s.last is None]
    read_only = [s.shown for s in rows if s.last is not None and s.invoked == 0 and s.service == 0]
    print(f"\nUnused in the window: {len(unused)} of {len(rows)}" + (f": {', '.join(unused)}" if unused else ""))
    if read_only:
        print(f"Read but never invoked (check each read was a real use): {', '.join(read_only)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
