#!/usr/bin/env bash
# Enforce native GitHub `required_review_thread_resolution` (cannot merge PRs with
# unresolved review comments) via Repository Rulesets across one or more repositories.
#
# Preserves all existing rules on matching branch rulesets (such as `deletion`,
# `non_fast_forward`, `required_signatures`, and `bypass_actors`). Gracefully skips
# private repositories on GitHub Free (HTTP 403) while enforcing every eligible repo.
#
# Usage:
#   enforce-branch-protection.sh --config <watch-repos.json> [--check] [--dry-run]
#   enforce-branch-protection.sh --repo <owner/repo[:base]>... [--check] [--dry-run]
set -euo pipefail
shopt -s inherit_errexit 2>/dev/null || true

usage() {
  sed -n '2,12s/^# \{0,1\}//p' "$0" >&2
  exit 2
}

config=""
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

python3 - "$config" "$check_only" "$dry_run" "${repos[@]+"${repos[@]}"}" <<'PY'
import json
import subprocess
import sys
from pathlib import Path

config_path = sys.argv[1]
check_only = sys.argv[2] == "1"
dry_run = sys.argv[3] == "1"
cli_repos = sys.argv[4:]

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


def merge_pr_rule(existing_rules: list[dict]) -> tuple[list[dict], bool]:
    """Return (updated_rules, changed) ensuring required_review_thread_resolution=True."""
    out: list[dict] = []
    found = False
    changed = False
    for rule in existing_rules:
        if rule.get("type") == "pull_request":
            found = True
            params = dict(DEFAULT_PR_PARAMS)
            params.update(rule.get("parameters") or {})
            if params.get("required_review_thread_resolution") is not True:
                changed = True
            params["required_review_thread_resolution"] = True
            out.append({"type": "pull_request", "parameters": params})
        else:
            out.append(rule)
    if not found:
        out.append({"type": "pull_request", "parameters": dict(DEFAULT_PR_PARAMS)})
        changed = True
    return out, changed


failed = 0
enforced = 0
skipped_plan = 0

for slug, base in targets:
    rc, out, err = gh_api(f"repos/{slug}/rulesets")
    if rc != 0:
        combined = f"{out} {err}"
        if "Upgrade to GitHub Pro" in combined or "HTTP 403" in combined:
            print(f"skip     {slug} ({base}): private repo on GitHub Free (requires GitHub Pro for native rulesets)")
            skipped_plan += 1
            continue
        print(f"ERROR    {slug} ({base}): could not list rulesets: {err.strip() or out.strip()}", file=sys.stderr)
        failed = 1
        continue

    rulesets = json.loads(out) if out.strip() else []
    target_ref = f"refs/heads/{base}"
    matched_detail = None
    already_enabled = False

    for rs in rulesets:
        if rs.get("target") != "branch":
            continue
        rc_d, out_d, _ = gh_api(f"repos/{slug}/rulesets/{rs['id']}")
        if rc_d != 0:
            continue
        detail = json.loads(out_d)
        includes = ((detail.get("conditions") or {}).get("ref_name") or {}).get("include") or []
        if target_ref in includes or (rs.get("name") == base and includes):
            matched_detail = detail
            for rule in detail.get("rules") or []:
                if rule.get("type") == "pull_request" and (rule.get("parameters") or {}).get(
                    "required_review_thread_resolution"
                ) is True:
                    already_enabled = True
                    break
            if already_enabled:
                break

    if already_enabled:
        print(f"ok       {slug} ({base}): required_review_thread_resolution enabled")
        enforced += 1
        continue

    if check_only:
        print(f"missing  {slug} ({base}): required_review_thread_resolution not enabled")
        failed = 1
        continue

    if matched_detail is not None:
        rs_id = matched_detail["id"]
        new_rules, _ = merge_pr_rule(matched_detail.get("rules") or [])
        payload = {
            "name": matched_detail["name"],
            "target": "branch",
            "enforcement": matched_detail.get("enforcement") or "active",
            "conditions": matched_detail.get("conditions")
            or {"ref_name": {"include": [target_ref], "exclude": []}},
            "rules": new_rules,
            "bypass_actors": matched_detail.get("bypass_actors") or [],
        }
        if dry_run:
            print(f"dry-run  would update ruleset #{rs_id} ({payload['name']}) on {slug} ({base})")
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
        print(f"updated  {slug} ({base}): enabled required_review_thread_resolution on ruleset #{rs_id}")
        enforced += 1
    else:
        payload = {
            "name": f"{base}-resolved-threads",
            "target": "branch",
            "enforcement": "active",
            "conditions": {"ref_name": {"include": [target_ref], "exclude": []}},
            "rules": [{"type": "pull_request", "parameters": dict(DEFAULT_PR_PARAMS)}],
            "bypass_actors": [],
        }
        if dry_run:
            print(f"dry-run  would create ruleset '{payload['name']}' on {slug} ({base})")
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
        print(f"created  {slug} ({base}): created ruleset '{payload['name']}' with required_review_thread_resolution")
        enforced += 1

print(f"summary  enforced={enforced} skipped_free_private={skipped_plan} failed={failed}")
sys.exit(failed)
PY
