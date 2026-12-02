#!/usr/bin/env python3
"""Deterministic static validator for project-harness.

Validates:
  1. JSON plugin/marketplace/settings manifests and plugin paths.
  2. SKILL.md and agent frontmatter schemas and description budgets.
  3. Offline relative markdown links across all tracked markdown files (ignoring fenced code).
  4. desk:<name> cross-references against actual desk skills and agents.
  5. Documentation parity: README.md, desk/skills/rigor/references/help.md, account-skills/README.md.
  6. third-party-skills/sources.tsv schema (4 columns, kebab name, safe path, 40-hex SHA, unique names).
"""
from __future__ import annotations

import glob
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.chdir(ROOT)

errors: list[str] = []


def fail(msg: str) -> None:
    errors.append(msg)


def strip_fenced_code(text: str) -> str:
    out = []
    in_fence = False
    for line in text.splitlines():
        if re.match(r"^\s*(```|~~~)", line):
            in_fence = not in_fence
            out.append("")
            continue
        out.append("" if in_fence else line)
    return "\n".join(out)


def check_manifests() -> None:
    for rel in (
        ".claude-plugin/marketplace.json",
        "desk/.claude-plugin/plugin.json",
        ".claude/settings.json",
    ):
        if not os.path.isfile(rel):
            fail(f"missing manifest: {rel}")
            continue
        try:
            data = json.load(open(rel, encoding="utf-8"))
        except json.JSONDecodeError as exc:
            fail(f"invalid JSON in {rel}: {exc}")
            continue
        if rel == ".claude-plugin/marketplace.json":
            for key in ("name", "description", "owner", "plugins"):
                if key not in data:
                    fail(f"{rel}: missing required key '{key}'")
            for entry in data.get("plugins", []):
                src = entry.get("source", "")
                if not src or not os.path.isdir(os.path.normpath(src)):
                    fail(f"{rel}: plugin source does not exist: {src!r}")
        elif rel == "desk/.claude-plugin/plugin.json":
            for key in ("name", "version", "description", "author"):
                if key not in data:
                    fail(f"{rel}: missing required key '{key}'")
            ver = str(data.get("version", ""))
            if not re.match(r"^\d+\.\d+\.\d+$", ver):
                fail(f"{rel}: version '{ver}' is not semver X.Y.Z")


def parse_frontmatter(path: str) -> tuple[dict[str, str], str] | tuple[None, str]:
    text = open(path, encoding="utf-8").read()
    m = re.match(r"^---\n(.*?)\n---\n(.*)$", text, re.S)
    if not m:
        return None, text
    fm: dict[str, str] = {}
    for line in m.group(1).splitlines():
        if not line.strip() or line.startswith("#") or line.startswith(" "):
            continue
        if ":" not in line:
            fail(f"{path}: malformed frontmatter line: {line!r}")
            continue
        k, v = line.split(":", 1)
        fm[k.strip()] = v.strip().strip('"').strip("'")
    return fm, m.group(2)


def check_skills_and_agents() -> tuple[set[str], set[str], set[str]]:
    desk_skills: set[str] = set()
    account_skills: set[str] = set()
    desk_agents: set[str] = set()

    allowed_skill_keys = {
        "name",
        "description",
        "argument-hint",
        "disable-model-invocation",
        "effort",
        "paths",
        "license",
        "metadata",
        "allowed-tools",
        "compatibility",
    }
    max_desc_chars = 600

    for rel in sorted(glob.glob("desk/skills/*/SKILL.md") + glob.glob("account-skills/*/SKILL.md")):
        folder = os.path.basename(os.path.dirname(rel))
        fm, _ = parse_frontmatter(rel)
        if fm is None:
            fail(f"{rel}: missing YAML frontmatter")
            continue
        for k in fm:
            if k not in allowed_skill_keys:
                fail(f"{rel}: unsupported frontmatter key '{k}'")
        if fm.get("name") != folder:
            fail(f"{rel}: frontmatter name {fm.get('name')!r} != folder {folder!r}")
        desc = fm.get("description", "")
        if not desc:
            fail(f"{rel}: missing description")
        elif len(desc) > max_desc_chars:
            fail(f"{rel}: description is {len(desc)} chars (max {max_desc_chars})")
        if fm.get("disable-model-invocation") == "true":
            if not re.search(r"only when .*by name", desc, re.I):
                fail(f"{rel}: manual-only skill must state 'only when ... by name' in description")
        if rel.startswith("desk/skills/"):
            desk_skills.add(folder)
        else:
            account_skills.add(folder)

    for rel in sorted(glob.glob("desk/agents/*.md")):
        stem = os.path.splitext(os.path.basename(rel))[0]
        fm, _ = parse_frontmatter(rel)
        if fm is None:
            fail(f"{rel}: agent missing YAML frontmatter")
            continue
        if fm.get("name") != stem:
            fail(f"{rel}: agent name {fm.get('name')!r} != filename {stem!r}")
        if not fm.get("description"):
            fail(f"{rel}: agent missing description")
        desk_agents.add(stem)

    return desk_skills, desk_agents, account_skills


def check_links_and_refs(desk_skills: set[str], desk_agents: set[str]) -> None:
    link_re = re.compile(r"(?<!!)\[[^\]]+\]\(([^)\s]+)\)")
    desk_ref_re = re.compile(r"\bdesk:([a-z0-9-]+)\b")
    valid_desk = desk_skills | desk_agents

    md_files = sorted(
        p
        for p in glob.glob("**/*.md", recursive=True)
        if not p.startswith((".git/", ".scratch/", "evals/"))
    )
    for rel in md_files:
        raw = open(rel, encoding="utf-8").read()
        clean = strip_fenced_code(raw)
        base_dir = os.path.dirname(rel)
        for target in link_re.findall(clean):
            if target.startswith(("http://", "https://", "mailto:", "#")):
                continue
            path_part = target.split("#", 1)[0]
            if not path_part:
                continue
            resolved = os.path.normpath(os.path.join(base_dir, path_part))
            if not os.path.exists(resolved):
                fail(f"{rel}: broken relative link '{target}' (resolved '{resolved}')")

        # CHANGELOG documents historical retired desk:* skills; enforce strictly everywhere else.
        if rel != "CHANGELOG.md":
            for ref in desk_ref_re.findall(clean):
                if ref not in valid_desk:
                    fail(f"{rel}: unknown desk reference 'desk:{ref}'")


def check_doc_parity(
    desk_skills: set[str], account_skills: set[str]
) -> None:
    readme = open("README.md", encoding="utf-8").read()
    help_md = open("desk/skills/rigor/references/help.md", encoding="utf-8").read()
    acct_readme = open("account-skills/README.md", encoding="utf-8").read()

    for s in sorted(desk_skills):
        if f"/desk:{s}" not in readme:
            fail(f"README.md: missing desk skill '/desk:{s}'")
        if f"/desk:{s}" not in help_md:
            fail(f"desk/skills/rigor/references/help.md: missing desk skill '/desk:{s}'")

    for s in sorted(account_skills):
        if f"`/{s}`" not in acct_readme:
            fail(f"account-skills/README.md: missing account skill '`/{s}`'")
        if f"`{s}`" not in readme:
            fail(f"README.md: missing account skill '`{s}`'")


def check_sources_tsv() -> None:
    rel = "third-party-skills/sources.tsv"
    seen: set[str] = set()
    for lineno, line in enumerate(open(rel, encoding="utf-8").read().splitlines(), 1):
        if not line.strip() or line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) != 4:
            fail(f"{rel}:{lineno}: expected 4 tab-separated columns, got {len(parts)}")
            continue
        name, url, path, commit = parts
        if not re.match(r"^[a-z0-9][a-z0-9-]*$", name):
            fail(f"{rel}:{lineno}: invalid skill name {name!r}")
        if name in seen:
            fail(f"{rel}:{lineno}: duplicate skill name {name!r}")
        seen.add(name)
        if not url.startswith(("https://", "ssh://", "git@")):
            fail(f"{rel}:{lineno}: unexpected repository URL {url!r}")
        if not path or path.startswith(("/", "-")) or ".." in path.split("/"):
            fail(f"{rel}:{lineno}: unsafe relative path {path!r}")
        if not re.match(r"^[0-9a-f]{40}$", commit):
            fail(f"{rel}:{lineno}: commit must be a 40-char lowercase hex SHA, got {commit!r}")


def main() -> int:
    check_manifests()
    desk_skills, desk_agents, account_skills = check_skills_and_agents()
    check_links_and_refs(desk_skills, desk_agents)
    check_doc_parity(desk_skills, account_skills)
    check_sources_tsv()

    if errors:
        for e in errors:
            print(f"ERROR    {e}", file=sys.stderr)
        print(f"FAIL     {len(errors)} validation error(s)", file=sys.stderr)
        return 1

    print(
        f"ok       manifests, {len(desk_skills)} desk skills, {len(desk_agents)} agent, "
        f"{len(account_skills)} account skills, links, doc parity, and sources.tsv"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
