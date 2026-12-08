#!/usr/bin/env python3
"""Deterministic static validator for project-harness.

Validates:
  1. JSON plugin/marketplace/settings manifests and plugin paths.
  2. SKILL.md and agent frontmatter schemas and description budgets.
  3. Offline relative markdown links across all tracked markdown files (ignoring fenced code).
  4. desk:<name> cross-references against actual desk skills and agents.
  5. Documentation parity: README.md, desk/skills/rigor/references/help.md, account-skills/README.md.
  6. third-party-skills/sources.tsv schema (4 columns, kebab name, safe path, 40-hex SHA, unique names).
  7. .claude/skills links every desk/account skill and holds only those links and third-party copies at their pins.
"""
from __future__ import annotations

import glob
import json
import os
import re
import subprocess
import sys

from typing import Any

try:
    import yaml  # type: ignore[import-untyped]
except ImportError:
    yaml = None

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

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


YAML_UNSAFE_START = tuple("{}],&*!|>%@`?")
YAML_AMBIGUOUS_SCALARS = {"null", "~", "yes", "no", "on", "off", "true", "false"}


def _parse_yaml_scalar_stdlib(raw_val: str, path: str, lineno: int, key: str) -> tuple[Any, list[str]]:
    """Strict stdlib YAML value parser for single-line frontmatter values.

    Catches unquoted colons, inline comments, flow-sequence/mapping hazards,
    and malformed quotes even when PyYAML is not installed.
    """
    val = raw_val.strip()
    if not val:
        return "", [f"{path}:{lineno}: empty value for frontmatter key '{key}'"]
    if val.startswith('"'):
        try:
            parsed = json.loads(val)
        except json.JSONDecodeError as exc:
            return None, [f"{path}:{lineno}: invalid double-quoted YAML string for '{key}': {exc}"]
        if not isinstance(parsed, str):
            return None, [f"{path}:{lineno}: expected string for '{key}'"]
        return parsed, []
    if val.startswith("'"):
        if len(val) < 2 or not val.endswith("'"):
            return None, [f"{path}:{lineno}: unterminated single-quoted YAML string for '{key}'"]
        inner = val[1:-1]
        if "'" in inner.replace("''", ""):
            return None, [f"{path}:{lineno}: unescaped single quote inside single-quoted YAML string for '{key}'"]
        return inner.replace("''", "'"), []
    if val.startswith("["):
        try:
            parsed = json.loads(val)
        except json.JSONDecodeError as exc:
            return None, [
                f"{path}:{lineno}: unquoted '[' in '{key}' is not a valid YAML flow sequence "
                f"(quote the value if it is a string): {exc}"
            ]
        return parsed, []
    if val == "true":
        return True, []
    if val == "false":
        return False, []
    if val[0] in YAML_UNSAFE_START or val.startswith(("- ", ": ")) or val in ("-", ":"):
        return None, [
            f"{path}:{lineno}: unquoted YAML indicator in '{key}' ({val!r}); quote the value"
        ]
    if ": " in val or ":\t" in val or val.endswith(":"):
        return None, [
            f"{path}:{lineno}: unquoted ':' in YAML scalar for '{key}'; quote the value"
        ]
    if " #" in val or "\t#" in val:
        return None, [
            f"{path}:{lineno}: unquoted ' #' starts a YAML comment in '{key}'; quote the value"
        ]
    if val.lower() in YAML_AMBIGUOUS_SCALARS:
        return None, [
            f"{path}:{lineno}: ambiguous unquoted YAML scalar {val!r} for '{key}'; quote it or use lowercase true/false"
        ]
    return val, []


def parse_yaml_frontmatter(raw: str, path: str = "<frontmatter>") -> tuple[dict[str, Any] | None, list[str]]:
    """Parse and strictly validate a YAML frontmatter block."""
    fm_errors: list[str] = []
    fm: dict[str, Any] = {}

    for lineno, line in enumerate(raw.splitlines(), 2):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if line[0] in (" ", "\t"):
            fm_errors.append(
                f"{path}:{lineno}: unexpected indented frontmatter line (use single-line quoted strings or flow sequences): {line!r}"
            )
            continue
        if ":" not in line:
            fm_errors.append(f"{path}:{lineno}: malformed frontmatter line: {line!r}")
            continue
        k, v = line.split(":", 1)
        key = k.strip()
        if not re.match(r"^[A-Za-z0-9_-]+$", key):
            fm_errors.append(f"{path}:{lineno}: invalid frontmatter key {key!r}")
            continue
        if key in fm:
            fm_errors.append(f"{path}:{lineno}: duplicate frontmatter key '{key}'")
            continue
        parsed_val, val_errs = _parse_yaml_scalar_stdlib(v, path, lineno, key)
        if val_errs:
            fm_errors.extend(val_errs)
            continue
        fm[key] = parsed_val

    if yaml is not None:
        try:
            pyyaml_data = yaml.safe_load(raw)
        except yaml.YAMLError as exc:
            fm_errors.append(f"{path}: PyYAML failed to parse frontmatter: {exc}")
        else:
            if not isinstance(pyyaml_data, dict):
                fm_errors.append(f"{path}: frontmatter must parse as a YAML mapping, got {type(pyyaml_data).__name__}")
            elif not fm_errors:
                for k, v in pyyaml_data.items():
                    if fm.get(k) != v or type(fm.get(k)) is not type(v):
                        fm_errors.append(
                            f"{path}: frontmatter key '{k}' parsed differently under PyYAML ({v!r}) vs strict parser ({fm.get(k)!r})"
                        )

    return (None if fm_errors else fm), fm_errors


def parse_frontmatter(path: str) -> tuple[dict[str, Any] | None, str]:
    text = open(path, encoding="utf-8").read()
    m = re.match(r"^---\n(.*?)\n---\n(.*)$", text, re.S)
    if not m:
        return None, text
    fm, fm_errors = parse_yaml_frontmatter(m.group(1), path)
    for err in fm_errors:
        fail(err)
    return fm, m.group(2)


def validate_frontmatter_types(rel: str, fm: dict[str, Any]) -> list[str]:
    """Ensure every frontmatter key has the portable YAML type expected by all harnesses."""
    type_errors: list[str] = []
    string_keys = ("name", "description", "argument-hint", "effort", "license", "compatibility", "tools")
    for k in string_keys:
        if k in fm and not isinstance(fm[k], str):
            type_errors.append(
                f"{rel}: frontmatter key '{k}' must be a YAML string, got {type(fm[k]).__name__} ({fm[k]!r})"
            )
    if "disable-model-invocation" in fm and not isinstance(fm["disable-model-invocation"], bool):
        type_errors.append(
            f"{rel}: frontmatter key 'disable-model-invocation' must be a YAML boolean, got {type(fm['disable-model-invocation']).__name__}"
        )
    if "paths" in fm:
        val = fm["paths"]
        if not isinstance(val, list) or not val or not all(isinstance(x, str) and x for x in val):
            type_errors.append(
                f"{rel}: frontmatter key 'paths' must be a non-empty list of strings, got {val!r}"
            )
    return type_errors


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
        raw_text = open(rel, encoding="utf-8").read()
        if not re.match(r"^---\n(.*?)\n---\n", raw_text, re.S):
            fail(f"{rel}: missing YAML frontmatter")
            continue
        fm, _ = parse_frontmatter(rel)
        if fm is None:
            continue
        for k in fm:
            if k not in allowed_skill_keys:
                fail(f"{rel}: unsupported frontmatter key '{k}'")
        for err in validate_frontmatter_types(rel, fm):
            fail(err)
        if fm.get("name") != folder:
            fail(f"{rel}: frontmatter name {fm.get('name')!r} != folder {folder!r}")
        desc = fm.get("description") if isinstance(fm.get("description"), str) else ""
        if not desc:
            fail(f"{rel}: missing description")
        elif len(desc) > max_desc_chars:
            fail(f"{rel}: description is {len(desc)} chars (max {max_desc_chars})")
        if fm.get("disable-model-invocation") is True:
            fail(
                f"{rel}: drop disable-model-invocation; a claude.ai project thread refuses to load "
                "such a skill, so a manual-only skill says 'run it only when asked for by name' "
                "in its description instead"
            )
        if rel.startswith("desk/skills/"):
            desk_skills.add(folder)
        else:
            account_skills.add(folder)

    for rel in sorted(glob.glob("desk/agents/*.md")):
        stem = os.path.splitext(os.path.basename(rel))[0]
        raw_text = open(rel, encoding="utf-8").read()
        if not re.match(r"^---\n(.*?)\n---\n", raw_text, re.S):
            fail(f"{rel}: agent missing YAML frontmatter")
            continue
        fm, _ = parse_frontmatter(rel)
        if fm is None:
            continue
        for err in validate_frontmatter_types(rel, fm):
            fail(err)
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
        if not p.startswith((".git/", ".scratch/", ".operator/", "evals/", "local/"))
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


REPO_SKILLS = ".claude/skills"
THIRD_PARTY_MARKER = ".project-harness-third-party"
LINKABLE_SKILL_ROOTS = ("desk/skills", "account-skills")


def check_repo_skills() -> None:
    """Keep .claude/skills, the skills cloud sessions load from this repository, single-sourced.

    Each entry is a symlink to a desk or account skill folder of the same name (or to a
    LICENSE file), a LICENSE file, or a third-party copy that sync.sh installed at the
    commit third-party-skills/sources.tsv pins. Every desk and account skill has its link.
    """
    if not os.path.isdir(REPO_SKILLS):
        fail(f"{REPO_SKILLS} is missing; cloud sessions load no skills from this repository")
        return
    for skill_md in sorted(glob.glob("desk/skills/*/SKILL.md") + glob.glob("account-skills/*/SKILL.md")):
        folder = os.path.dirname(skill_md)
        name = os.path.basename(folder)
        link = f"{REPO_SKILLS}/{name}"
        if not os.path.islink(link):
            fail(f"{folder}: cloud sessions miss it; run `ln -s ../../{folder} {link}`")
        elif os.path.normpath(os.path.join(REPO_SKILLS, os.readlink(link))) != folder:
            # Also catches one name in both desk/skills and account-skills: one of them is shadowed.
            fail(f"{folder}: {link} points elsewhere, so cloud sessions load a different skill under this name")
    pins: dict[str, str] = {}
    with open("third-party-skills/sources.tsv", encoding="utf-8") as f:
        lines = f.read().splitlines()
    for line in lines:
        parts = line.split("\t")
        if line.strip() and not line.startswith("#") and len(parts) == 4:
            pins[parts[0]] = parts[3]
    root = os.path.realpath(".")
    refresh = "cd third-party-skills && ./sync.sh --to ../.claude/skills --install"
    for entry in sorted(os.listdir(REPO_SKILLS)):
        rel = f"{REPO_SKILLS}/{entry}"
        is_license = entry.startswith("LICENSE")
        if os.path.islink(rel):
            # Judge the link text, not only where it resolves on this machine: an absolute link,
            # or one that leaves and re-enters through the checkout's folder name, breaks in
            # other clones, worktrees and cloud sessions.
            raw = os.readlink(rel)
            lexical = os.path.normpath(os.path.join(REPO_SKILLS, raw))
            target = os.path.realpath(rel)
            inside = os.path.relpath(target, root)
            if os.path.isabs(raw) or lexical.startswith(".."):
                fail(f"{rel}: use a relative link that stays inside this repository, not {raw}")
            elif not os.path.exists(target):
                fail(f"{rel}: broken symlink")
            elif is_license:
                if not os.path.isfile(target) or inside != lexical:
                    fail(f"{rel}: a LICENSE link must point at a file in this repository")
            elif lexical not in {f"{r}/{entry}" for r in LINKABLE_SKILL_ROOTS} or inside != lexical:
                fail(f"{rel}: must link to desk/skills/{entry} or account-skills/{entry}, not {raw}")
            elif not os.path.isfile(os.path.join(target, "SKILL.md")):
                fail(f"{rel}: linked folder has no SKILL.md")
            continue
        if is_license and os.path.isfile(rel):
            continue
        if not os.path.isdir(rel):
            fail(f"{rel}: only skill folders and LICENSE files belong in {REPO_SKILLS}")
            continue
        # sync.sh refuses upstream symlinks; refuse them here too, the marker included.
        nested_links = sorted(
            os.path.join(d, n) for d, dirs, files in os.walk(rel) for n in dirs + files if os.path.islink(os.path.join(d, n))
        )
        if nested_links:
            fail(f"{rel}: third-party copies may not hold symlinks: {', '.join(nested_links)}")
            continue
        marker = os.path.join(rel, THIRD_PARTY_MARKER)
        if entry not in pins or not os.path.isfile(marker):
            fail(
                f"{rel}: write the skill in desk/skills or account-skills and symlink it here, "
                f"or pin it in third-party-skills/sources.tsv and run `{refresh}`"
            )
            continue
        with open(marker, encoding="utf-8") as f:
            installed = f.read().strip()
        if installed != pins[entry]:
            fail(f"{rel}: copy is at {installed[:7]} but sources.tsv pins {pins[entry][:7]}; run `{refresh}`")
        elif not os.path.isfile(os.path.join(rel, "SKILL.md")):
            fail(f"{rel}: third-party copy has no SKILL.md; run `{refresh}`")


def check_no_tracked_local_files() -> None:
    """Refuse tracked files under local/ or .operator/ so machine-local scripts can never be pushed."""
    if not os.path.exists(".git"):
        return
    res = subprocess.run(
        ["git", "ls-files", "--", "local", ".operator"],
        capture_output=True,
        text=True,
        check=False,
    )
    if res.returncode != 0:
        return
    tracked = [line for line in res.stdout.splitlines() if line.strip()]
    if tracked:
        fail(
            f"local/ and .operator/ must stay gitignored and untracked; found tracked file(s): {', '.join(tracked)}"
        )


def main() -> int:
    os.chdir(ROOT)
    errors.clear()
    check_manifests()
    desk_skills, desk_agents, account_skills = check_skills_and_agents()
    check_links_and_refs(desk_skills, desk_agents)
    check_doc_parity(desk_skills, account_skills)
    check_sources_tsv()
    check_repo_skills()
    check_no_tracked_local_files()

    if errors:
        for e in errors:
            print(f"ERROR    {e}", file=sys.stderr)
        print(f"FAIL     {len(errors)} validation error(s)", file=sys.stderr)
        return 1

    print(
        f"ok       manifests, {len(desk_skills)} desk skills, {len(desk_agents)} agent, "
        f"{len(account_skills)} account skills, links, doc parity, sources.tsv, and .claude/skills"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
