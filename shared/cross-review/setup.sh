#!/usr/bin/env bash
# Install or verify the cross-model PR review mechanism in any GitHub repository.
# Usage:
#   setup.sh <target-repo> [--base <branch>] [--gemini-runner <label1,label2>]
#            [--claude-model <model>] [--claude-effort <level>]
#            [--gemini-model <model>] [--extra-rule-file <relpath>]...
#            [--create-labels] [--check] [--dry-run]
#
# Installs:
#   <target>/scripts/crossreview.py
#   <target>/.github/workflows/cross-review.yml
#   <target>/.github/cross-review.json
set -euo pipefail
shopt -s inherit_errexit 2>/dev/null || true

src_dir="$(cd "$(dirname "$0")" && pwd -P)"

usage() {
  sed -n '2,11s/^# \{0,1\}//p' "$0" >&2
  exit 2
}

base="development"
gemini_runner_csv="self-hosted,cross-review"
claude_model="claude-opus-5-5"
claude_effort="xhigh"
gemini_model="gemini-4-neon-xhigh"
extra_rule_files=()
create_labels=0
check=0
dry_run=0
target=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    --base)
      [[ $# -ge 2 ]] || usage
      base="$2"
      shift 2
      ;;
    --gemini-runner)
      [[ $# -ge 2 ]] || usage
      gemini_runner_csv="$2"
      shift 2
      ;;
    --claude-model)
      [[ $# -ge 2 ]] || usage
      claude_model="$2"
      shift 2
      ;;
    --claude-effort)
      [[ $# -ge 2 ]] || usage
      claude_effort="$2"
      shift 2
      ;;
    --gemini-model)
      [[ $# -ge 2 ]] || usage
      gemini_model="$2"
      shift 2
      ;;
    --extra-rule-file)
      [[ $# -ge 2 ]] || usage
      extra_rule_files+=("$2")
      shift 2
      ;;
    --create-labels)
      create_labels=1
      shift
      ;;
    --check)
      check=1
      shift
      ;;
    --dry-run)
      dry_run=1
      shift
      ;;
    -h | --help)
      usage
      ;;
    -*)
      usage
      ;;
    *)
      [[ -z "$target" ]] || usage
      target="$1"
      shift
      ;;
  esac
done

[[ -n "$target" ]] || usage
[[ -d "$target" ]] || { echo "error: target directory does not exist: $target" >&2; exit 1; }
target="$(cd "$target" && pwd -P)"

# Format comma-separated runner labels into YAML inline array: [self-hosted, cross-review]
format_runner_yaml() {
  local csv="$1" out="" item
  local IFS=,
  for item in $csv; do
    item="${item#"${item%%[![:space:]]*}"}"
    item="${item%"${item##*[![:space:]]}"}"
    [[ -n "$item" ]] || continue
    if [[ -n "$out" ]]; then
      out="$out, $item"
    else
      out="$item"
    fi
  done
  [[ -n "$out" ]] || { echo "error: empty --gemini-runner" >&2; exit 2; }
  echo "[$out]"
}

gemini_runner_yaml="$(format_runner_yaml "$gemini_runner_csv")"

tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

# Render workflow from template (using python3 so special characters never break sed)
python3 - "$src_dir/cross-review.yml.tmpl" "$tmp/cross-review.yml" \
  "$base" "$claude_model" "$claude_effort" "$gemini_runner_yaml" "$gemini_model" "scripts/crossreview.py" <<'PY'
import sys
from pathlib import Path

tmpl_path, out_path, base, c_model, c_effort, g_runner, g_model, script_path = sys.argv[1:]
text = Path(tmpl_path).read_text(encoding="utf-8")
replacements = {
    "__BASE_BRANCH__": base,
    "__CLAUDE_MODEL__": c_model,
    "__CLAUDE_EFFORT__": c_effort,
    "__GEMINI_RUNNER__": g_runner,
    "__GEMINI_MODEL__": g_model,
    "__SCRIPT_PATH__": script_path,
}
for k, v in replacements.items():
    text = text.replace(k, v)
Path(out_path).write_text(text, encoding="utf-8")
PY

python3 - "$tmp/cross-review.json" "$base" "$gemini_model" "${extra_rule_files[@]+"${extra_rule_files[@]}"}" <<'PY'
import json, sys
from pathlib import Path

out_path, base, g_model = sys.argv[1:4]
extra_rules = [x for x in sys.argv[4:] if x]
cfg = {
    "base": base,
    "review_map": {
        "claude": "gemini",
        "gemini": "claude"
    },
    "gemini_model": g_model
}
if extra_rules:
    cfg["extra_rule_files"] = extra_rules
Path(out_path).write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
PY

script_dest="$target/scripts/crossreview.py"
workflow_dest="$target/.github/workflows/cross-review.yml"
config_dest="$target/.github/cross-review.json"

if ((check)); then
  failed=0
  for pair in "$src_dir/crossreview.py:$script_dest" "$tmp/cross-review.yml:$workflow_dest" "$tmp/cross-review.json:$config_dest"; do
    s="${pair%%:*}"
    d="${pair#*:}"
    if [[ ! -f "$d" ]]; then
      echo "missing  $d"
      failed=1
    elif diff -q "$s" "$d" >/dev/null; then
      echo "ok       $d"
    else
      echo "differs  $d"
      failed=1
    fi
  done
  exit "$failed"
fi

if ((dry_run)); then
  echo "dry-run  would write $script_dest"
  echo "dry-run  would write $workflow_dest (base=$base, runner=$gemini_runner_yaml)"
  echo "dry-run  would write $config_dest"
  exit 0
fi

mkdir -p "$target/scripts" "$target/.github/workflows"
cp "$src_dir/crossreview.py" "$script_dest"
chmod +x "$script_dest"
cp "$tmp/cross-review.yml" "$workflow_dest"
cp "$tmp/cross-review.json" "$config_dest"

echo "installed $script_dest"
echo "installed $workflow_dest"
echo "installed $config_dest"

if ((create_labels)); then
  command -v gh >/dev/null 2>&1 || { echo "error: gh CLI required for --create-labels" >&2; exit 1; }
  (
    cd "$target"
    gh label create cross-reviewed --color "0E8A16" --description "One cross-model PR review completed" --force
    gh label create cross-review-failed --color "D93F0B" --description "Automated cross-model PR review failed; remove label to retry once" --force
    gh label create cross-remediated --color "1D76DB" --description "One automated author remediation pass completed" --force
    gh label create cross-remediation-failed --color "B60205" --description "Automated author remediation escalated; remove label to retry once" --force
  )
fi

cat <<EOF

Next one-time repository checks:
1. Ensure GitHub Actions secret CLAUDE_CODE_OAUTH_TOKEN is set (from \`claude setup-token\`).
2. Ensure a self-hosted runner with labels $gemini_runner_yaml has \`agy\` signed in on PATH.
3. Optional: create .github/cross-review-prompt.md for repository-specific hard-line rules.
4. Add to AGENTS.md:
   - Include \`Author-model: claude\` or \`Author-model: gemini\` on its own line in PR bodies.
   - Where \`watch.py\` runs, author sessions stop once the ready PR is opened; otherwise run
     \`python3 -I scripts/crossreview.py remediate-pr <PR>\` (or answer findings and run
     \`python3 -I scripts/crossreview.py resolve-threads <PR>\`).
EOF
