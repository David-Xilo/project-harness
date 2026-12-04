#!/usr/bin/env bash
# Enforce native GitHub `required_review_thread_resolution` (cannot merge PRs with
# unresolved review comments) via active Repository Rulesets across one or more repos.
#
# Preserves all existing rules on matching active branch rulesets (such as `deletion`,
# `non_fast_forward`, `required_signatures`, and `bypass_actors`).
#
# Safety for direct-push repositories: GitHub only offers `required_review_thread_resolution`
# inside a `pull_request` ruleset rule, which blocks direct pushes to the target branch.
# By default this script ONLY updates active rulesets that already have a `pull_request`
# rule, skipping direct-push repos rather than silently blocking pushes. Pass `--require-pr`
# to add/create a `pull_request` rule, and `--bypass-admin` to allow repository admins to
# bypass when needed.
#
# Usage:
#   enforce-branch-protection.sh --config <watch-repos.json> [options]
#   enforce-branch-protection.sh --repo <owner/repo[:base]>... [options]
#
# Options:
#   --require-pr             Add/create a `pull_request` rule if missing (blocks direct pushes)
#   --bypass-admin           Add Repository Admin bypass actor when adding/creating a ruleset
#   --require-status-check   Also require the `cross-review/threads` status check
#   --check                  Read-only check; exit 1 if any eligible repo is not actively enforced
#   --dry-run                Print planned changes without modifying GitHub
#   -h, --help               Show this help
set -euo pipefail
shopt -s inherit_errexit 2>/dev/null || true

usage() {
  sed -n '2,25s/^# \{0,1\}//p' "$0" >&2
  exit 2
}

config=""
require_pr=0
bypass_admin=0
require_status_check=0
check_only=0
dry_run=0
repos=()

while [[ $# -gt 0 ]]; do
  case "$1" in
    --config)
      [[ $# -ge 2 ]] || usage
      config="$2"
      shift 2
      ;;
    --repo)
      [[ $# -ge 2 ]] || usage
      repos+=("$2")
      shift 2
      ;;
    --require-pr)
      require_pr=1
      shift
      ;;
    --bypass-admin)
      bypass_admin=1
      shift
      ;;
    --require-status-check)
      require_status_check=1
      shift
      ;;
    --check)
      check_only=1
      shift
      ;;
    --dry-run)
      dry_run=1
      shift
      ;;
    -h | --help)
      usage
      ;;
    *)
      echo "unknown option: $1" >&2
      usage
      ;;
  esac
done

if [[ -z "$config" && ${#repos[@]} -eq 0 ]]; then
  echo "error: provide --config <watch-repos.json> or at least one --repo <owner/repo[:base]>" >&2
  usage
fi

command -v gh >/dev/null 2>&1 || { echo "error: gh CLI is required" >&2; exit 2; }
command -v python3 >/dev/null 2>&1 || { echo "error: python3 is required" >&2; exit 2; }

python3 - "$config" "$check_only" "$dry_run" "$require_pr" "$bypass_admin" "$require_status_check" "${repos[@]+"${repos[@]}"}" <<'PY'
from __future__ import annotations

import fnmatch
import json
import subprocess
import sys
from pathlib import Path

config_path = sys.argv[1]
check_only = sys.argv[2] == "1"
dry_run = sys.argv[3] == "1"
require_pr = sys.argv[4] == "1"
bypass_admin = sys.argv[5] == "1"
require_status_check = sys.argv[6] == "1"
cli_repos = sys.argv[7:]

targets: list[tuple[str, str]] = []
seen: set[tuple[str, str]] = set()

if config_path:
    raw = json.loads(Path(config_path).read_text(encoding="utf-8"))
    for entry in raw.get("repos") or []:
        if isinstance(entry, str):
            slug, base = entry, "development"
        else:
            slug = str(entry.get("repo") or "").strip()
            base = str(entry.get("base") or "development").strip()
        if slug and (slug.lower(), base) not in seen:
            seen.add((slug.lower(), base))
            targets.append((slug, base))

for spec in cli_repos:
    if ":" in spec:
        slug, base = spec.split(":", 1)
    else:
        slug, base = spec, "development"
    slug, base = slug.strip(), base.strip() or "development"
    if slug and (slug.lower(), base) not in seen:
        seen.add((slug.lower(), base))
        targets.append((slug, base))

if not targets:
    print("error: no repositories specified", file=sys.stderr)
    sys.exit(2)


def gh_api(*args: str, stdin: str | None = None) -> tuple[int, str, str]:
    res = subprocess.run(
        ["gh", "api", *args],
        input=stdin,
        capture_output=True,
        text=True,
        check=False,
    )
    return res.returncode, res.stdout, res.stderr


DEFAULT_PR_PARAMS = {
    "required_approving_review_count": 0,
    "dismiss_stale_reviews_on_push": False,
    "require_code_owner_review": False,
    "require_last_push_approval": False,
    "required_review_thread_resolution": True,
}

THREAD_STATUS_CONTEXT = "cross-review/threads"
ADMIN_BYPASS_ACTOR = {
    "actor_id": 5,
    "actor_type": "RepositoryRole",
    "bypass_mode": "always",
}


def is_free_plan_error(combined: str) -> bool:
    return (
        "Upgrade to GitHub Pro" in combined
        or "make this repository public to enable this feature" in combined
    )


def ref_pattern_matches(pattern: str, target_ref: str, base: str, default_branch: str) -> bool:
    if pattern == "~ALL":
        return True
    if pattern == "~DEFAULT_BRANCH":
        return bool(default_branch) and base == default_branch
    return fnmatch.fnmatchcase(target_ref, pattern)


def conditions_cover_ref(
    conditions: dict | None, target_ref: str, base: str, default_branch: str
) -> bool:
    ref_name = (conditions or {}).get("ref_name") or {}
    includes = ref_name.get("include") or []
    excludes = ref_name.get("exclude") or []
    if not any(ref_pattern_matches(p, target_ref, base, default_branch) for p in includes):
        return False
    if any(ref_pattern_matches(p, target_ref, base, default_branch) for p in excludes):
        return False
    return True


def has_pr_rule(rules: list[dict]) -> bool:
    return any(r.get("type") == "pull_request" for r in rules)


def has_thread_resolution(rules: list[dict]) -> bool:
    return any(
        r.get("type") == "pull_request"
        and (r.get("parameters") or {}).get("required_review_thread_resolution") is True
        for r in rules
    )


def has_required_thread_status(rules: list[dict]) -> bool:
    for r in rules:
        if r.get("type") != "required_status_checks":
            continue
        checks = (r.get("parameters") or {}).get("required_status_checks") or []
        if any(c.get("context") == THREAD_STATUS_CONTEXT for c in checks):
            return True
    return False


def has_admin_bypass(bypass_actors: list[dict]) -> bool:
    return any(
        a.get("actor_type") == "RepositoryRole" and a.get("actor_id") == 5
        for a in bypass_actors
    )


def merge_rules(existing_rules: list[dict], *, add_status_check: bool) -> list[dict]:
    out: list[dict] = []
    found_pr = False
    found_checks = False
    for rule in existing_rules:
        rtype = rule.get("type")
        if rtype == "pull_request":
            found_pr = True
            params = dict(DEFAULT_PR_PARAMS)
            params.update(rule.get("parameters") or {})
            params["required_review_thread_resolution"] = True
            out.append({"type": "pull_request", "parameters": params})
        elif rtype == "required_status_checks" and add_status_check:
            found_checks = True
            params = dict(rule.get("parameters") or {})
            checks = list(params.get("required_status_checks") or [])
            if not any(c.get("context") == THREAD_STATUS_CONTEXT for c in checks):
                checks.append({"context": THREAD_STATUS_CONTEXT})
            params.setdefault("strict_required_status_checks_policy", False)
            params["required_status_checks"] = checks
            out.append({"type": "required_status_checks", "parameters": params})
        else:
            out.append(rule)
    if not found_pr:
        out.append({"type": "pull_request", "parameters": dict(DEFAULT_PR_PARAMS)})
    if add_status_check and not found_checks:
        out.append(
            {
                "type": "required_status_checks",
                "parameters": {
                    "strict_required_status_checks_policy": False,
                    "required_status_checks": [{"context": THREAD_STATUS_CONTEXT}],
                },
            }
        )
    return out


def merge_bypass_actors(existing: list[dict], *, include_admin: bool) -> list[dict]:
    out = list(existing)
    if include_admin and not any(
        a.get("actor_type") == "RepositoryRole" and a.get("actor_id") == 5 for a in out
    ):
        out.append(dict(ADMIN_BYPASS_ACTOR))
    return out


failed = 0
enforced = 0
skipped_plan = 0
skipped_no_pr = 0

for slug, base in targets:
    rc, out, err = gh_api(f"repos/{slug}/rulesets")
    if rc != 0:
        combined = f"{out} {err}"
        if is_free_plan_error(combined):
            print(f"skip     {slug} ({base}): private repo on GitHub Free (requires GitHub Pro for native rulesets)")
            skipped_plan += 1
            continue
        print(f"ERROR    {slug} ({base}): could not list rulesets: {err.strip() or out.strip()}", file=sys.stderr)
        failed = 1
        continue

    rulesets = json.loads(out) if out.strip() else []
    target_ref = f"refs/heads/{base}"
    default_branch: str | None = None
    repo_error = False

    details: list[dict] = []
    for rs in rulesets:
        if rs.get("target") != "branch":
            continue
        rc_d, out_d, err_d = gh_api(f"repos/{slug}/rulesets/{rs['id']}")
        if rc_d != 0:
            print(
                f"ERROR    {slug} ({base}): could not read ruleset #{rs['id']}: {err_d.strip() or out_d.strip()}",
                file=sys.stderr,
            )
            repo_error = True
            break
        details.append(json.loads(out_d))

    if repo_error:
        failed = 1
        continue

    needs_default = any(
        "~DEFAULT_BRANCH" in (((d.get("conditions") or {}).get("ref_name") or {}).get("include") or [])
        or "~DEFAULT_BRANCH" in (((d.get("conditions") or {}).get("ref_name") or {}).get("exclude") or [])
        for d in details
    )
    if needs_default:
        rc_r, out_r, err_r = gh_api(f"repos/{slug}")
        if rc_r != 0:
            print(
                f"ERROR    {slug} ({base}): could not fetch default_branch: {err_r.strip() or out_r.strip()}",
                file=sys.stderr,
            )
            failed = 1
            continue
        default_branch = str(json.loads(out_r).get("default_branch") or "")

    active_matches: list[dict] = []
    inactive_matches: list[dict] = []
    for detail in details:
        if not conditions_cover_ref(detail.get("conditions"), target_ref, base, default_branch or ""):
            continue
        if detail.get("enforcement") == "active":
            active_matches.append(detail)
        else:
            inactive_matches.append(detail)

    already_threads = any(has_thread_resolution(d.get("rules") or []) for d in active_matches)
    already_status = (not require_status_check) or any(
        has_required_thread_status(d.get("rules") or []) for d in active_matches
    )
    already_bypass = (not bypass_admin) or any(
        has_admin_bypass(d.get("bypass_actors") or []) for d in active_matches
    )
    if already_threads and already_status and already_bypass:
        extra = f" + required check {THREAD_STATUS_CONTEXT}" if require_status_check else ""
        byp = " + admin bypass" if bypass_admin else ""
        print(f"ok       {slug} ({base}): active ruleset enforces required_review_thread_resolution{extra}{byp}")
        enforced += 1
        continue

    if check_only:
        missing_parts: list[str] = []
        if not already_threads:
            missing_parts.append("required_review_thread_resolution")
        if not already_status:
            missing_parts.append(f"required check {THREAD_STATUS_CONTEXT}")
        if not already_bypass:
            missing_parts.append("admin bypass actor")
        note = ""
        if inactive_matches:
            states = ", ".join(f"#{d['id']}={d.get('enforcement')}" for d in inactive_matches)
            note = f" (inactive matching rulesets ignored: {states})"
        print(f"missing  {slug} ({base}): not actively enforced: {', '.join(missing_parts)}{note}")
        failed = 1
        continue

    active_with_pr = next((d for d in active_matches if has_pr_rule(d.get("rules") or [])), None)
    active_without_pr = next((d for d in active_matches if not has_pr_rule(d.get("rules") or [])), None)

    if active_with_pr is not None:
        rs_id = active_with_pr["id"]
        new_rules = merge_rules(
            active_with_pr.get("rules") or [], add_status_check=require_status_check
        )
        payload = {
            "name": active_with_pr["name"],
            "target": "branch",
            "enforcement": "active",
            "conditions": active_with_pr["conditions"],
            "rules": new_rules,
            "bypass_actors": merge_bypass_actors(
                active_with_pr.get("bypass_actors") or [], include_admin=bypass_admin
            ),
        }
        if dry_run:
            print(f"dry-run  would update active ruleset #{rs_id} ({payload['name']}) on {slug} ({base})")
            enforced += 1
            continue
        rc_u, out_u, err_u = gh_api(
            f"repos/{slug}/rulesets/{rs_id}",
            "--method",
            "PUT",
            "--input",
            "-",
            stdin=json.dumps(payload),
        )
        if rc_u != 0:
            print(f"ERROR    {slug} ({base}): failed to update ruleset #{rs_id}: {err_u.strip() or out_u.strip()}", file=sys.stderr)
            failed = 1
            continue
        print(f"updated  {slug} ({base}): enabled required_review_thread_resolution on active ruleset #{rs_id}")
        enforced += 1
        continue

    if not require_pr:
        print(
            f"skip     {slug} ({base}): no active pull_request rule "
            f"(direct-push repo untouched; re-run with --require-pr to require PRs + resolved threads)"
        )
        skipped_no_pr += 1
        continue

    bypass_note = (
        "with Repository Admin bypass"
        if bypass_admin
        else "blocks direct pushes to base; pass --bypass-admin to allow admin bypass"
    )

    if active_without_pr is not None:
        rs_id = active_without_pr["id"]
        new_rules = merge_rules(
            active_without_pr.get("rules") or [], add_status_check=require_status_check
        )
        bypasses = merge_bypass_actors(
            active_without_pr.get("bypass_actors") or [], include_admin=bypass_admin
        )
        payload = {
            "name": active_without_pr["name"],
            "target": "branch",
            "enforcement": "active",
            "conditions": active_without_pr["conditions"],
            "rules": new_rules,
            "bypass_actors": bypasses,
        }
        if dry_run:
            print(
                f"dry-run  would add pull_request + required_review_thread_resolution to active ruleset #{rs_id} "
                f"({payload['name']}) on {slug} ({base}) [{bypass_note}]"
            )
            enforced += 1
            continue
        rc_u, out_u, err_u = gh_api(
            f"repos/{slug}/rulesets/{rs_id}",
            "--method",
            "PUT",
            "--input",
            "-",
            stdin=json.dumps(payload),
        )
        if rc_u != 0:
            print(f"ERROR    {slug} ({base}): failed to update ruleset #{rs_id}: {err_u.strip() or out_u.strip()}", file=sys.stderr)
            failed = 1
            continue
        print(
            f"updated  {slug} ({base}): added pull_request + required_review_thread_resolution to ruleset #{rs_id} "
            f"[{bypass_note}]"
        )
        enforced += 1
    else:
        payload = {
            "name": f"{base}-resolved-threads",
            "target": "branch",
            "enforcement": "active",
            "conditions": {"ref_name": {"include": [target_ref], "exclude": []}},
            "rules": merge_rules([], add_status_check=require_status_check),
            "bypass_actors": merge_bypass_actors([], include_admin=bypass_admin),
        }
        if dry_run:
            print(
                f"dry-run  would create active ruleset '{payload['name']}' on {slug} ({base}) [{bypass_note}]"
            )
            enforced += 1
            continue
        rc_c, out_c, err_c = gh_api(
            f"repos/{slug}/rulesets",
            "--method",
            "POST",
            "--input",
            "-",
            stdin=json.dumps(payload),
        )
        if rc_c != 0:
            print(f"ERROR    {slug} ({base}): failed to create ruleset: {err_c.strip() or out_c.strip()}", file=sys.stderr)
            failed = 1
            continue
        print(
            f"created  {slug} ({base}): created active ruleset '{payload['name']}' with pull_request + "
            f"required_review_thread_resolution [{bypass_note}]"
        )
        enforced += 1

print(
    f"summary  enforced={enforced} skipped_free_private={skipped_plan} "
    f"skipped_no_pr={skipped_no_pr} failed={failed}"
)
sys.exit(failed)
PY
