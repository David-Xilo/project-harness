#!/usr/bin/env bash
# Install or verify project-harness guard scripts, scratch setup, and AGENTS.md / CLAUDE.md
# conventions in a target git repository, and run the cross-review service's setup there
# when the service is installed.
#
# Usage:
#   bootstrap-project.sh [target-repo] [options]
#
# Options (CLI flags override environment variables of the same role):
#   --base <branch>                Target PR base branch (env: BASE_BRANCH; default: auto-detect development/main)
#   --scripts-dir <relpath>        Folder for doc-budget.sh & hub-merge-gate.sh (env: SCRIPTS_DIR; default: scripts)
#   --check-cmd <cmd>              Project check command for starter AGENTS.md (env: CHECK_CMD)
#   --plan-path <relpath>          Plan path for starter AGENTS.md (env: PLAN_PATH; default: plan.md)
#   --working-rules <path>         Path to working-rules.md for starter AGENTS.md (env: WORKING_RULES_PATH)
#   --doc-budget | --no-doc-budget           Install/check doc-budget.sh (env: ENABLE_DOC_BUDGET; default: 1)
#   --hub-merge-gate | --no-hub-merge-gate   Install/check hub-merge-gate.sh (env: ENABLE_HUB_MERGE_GATE; default: 1)
#   --cross-review | --no-cross-review       Run the cross-review service's setup (env: ENABLE_CROSS_REVIEW; default: 1)
#   --init-agents                  Scaffold starter AGENTS.md (+ CLAUDE.md pointer) when AGENTS.md is missing
#   --claude-pointer | --no-claude-pointer   Ensure 1-line CLAUDE.md -> @AGENTS.md when AGENTS.md exists (default: 1)
#   --install-skills               Run project-harness install.sh --link account desk before bootstrapping
#   --submodule <rel[:base[:dir]]> Register a child git repo (repeatable; env: PROJECT_SUBMODULES)
#   --with-submodules              Also apply/check registered submodules (env: INCLUDE_SUBMODULES=1)
#   --local-only                   Install into gitignored .harness/ + .git/info/exclude (zero tracked files; env: LOCAL_ONLY=1)
#   --check                        Read-only drift & completeness check; exit 1 if anything enabled is missing/differs
#   --dry-run                      Print every planned action without modifying files
#   -h, --help                     Show this help
#
# Cross-review is a separate service (the David-Xilo/cross-review repository). When
# $CROSS_REVIEW_HOME/setup.sh exists (default: the cross-review folder beside this harness
# checkout), each repository gets `setup.sh <repo> --base <branch>`, plus --check or
# --dry-run; otherwise the bootstrap says it skipped cross-review. Pass reviewer models,
# runner labels or --create-labels to the service's setup.sh directly.
set -euo pipefail
shopt -s inherit_errexit 2>/dev/null || true

harness_root="$(cd "$(dirname "$0")/.." && pwd -P)"

usage() {
  sed -n '2,32s/^# \{0,1\}//p' "$0" >&2
  exit 2
}

target_repo="${TARGET_REPO:-}"
base_branch="${BASE_BRANCH:-}"
scripts_dir="${SCRIPTS_DIR:-scripts}"
check_cmd="${CHECK_CMD:-}"
plan_path="${PLAN_PATH:-plan.md}"
working_rules_path="${WORKING_RULES_PATH:-$harness_root/shared/working-rules.md}"
enable_doc_budget="${ENABLE_DOC_BUDGET:-1}"
enable_hub_merge_gate="${ENABLE_HUB_MERGE_GATE:-1}"
enable_cross_review="${ENABLE_CROSS_REVIEW:-1}"
cross_review_home="${CROSS_REVIEW_HOME:-$(dirname "$harness_root")/cross-review}"
init_agents="${INIT_AGENTS:-0}"
sync_claude_pointer="${SYNC_CLAUDE_POINTER:-1}"
install_skills="${INSTALL_SKILLS:-0}"
include_submodules="${INCLUDE_SUBMODULES:-0}"
local_only="${LOCAL_ONLY:-0}"
check_only=0
dry_run=0

submodules=()
if [[ -n "${PROJECT_SUBMODULES:-}" ]]; then
  while IFS= read -r _sm; do
    [[ -n "$_sm" ]] && submodules+=("$_sm")
  done < <(printf '%s\n' "$PROJECT_SUBMODULES" | tr ' \t' '\n\n')
fi

while [[ $# -gt 0 ]]; do
  case "$1" in
    --base)
      [[ $# -ge 2 ]] || usage
      base_branch="$2"
      shift 2
      ;;
    --scripts-dir)
      [[ $# -ge 2 ]] || usage
      scripts_dir="$2"
      shift 2
      ;;
    --check-cmd)
      [[ $# -ge 2 ]] || usage
      check_cmd="$2"
      shift 2
      ;;
    --plan-path)
      [[ $# -ge 2 ]] || usage
      plan_path="$2"
      shift 2
      ;;
    --working-rules)
      [[ $# -ge 2 ]] || usage
      working_rules_path="$2"
      shift 2
      ;;
    --doc-budget)
      enable_doc_budget=1
      shift
      ;;
    --no-doc-budget)
      enable_doc_budget=0
      shift
      ;;
    --hub-merge-gate)
      enable_hub_merge_gate=1
      shift
      ;;
    --no-hub-merge-gate)
      enable_hub_merge_gate=0
      shift
      ;;
    --cross-review)
      enable_cross_review=1
      shift
      ;;
    --no-cross-review)
      enable_cross_review=0
      shift
      ;;
    --init-agents)
      init_agents=1
      shift
      ;;
    --claude-pointer)
      sync_claude_pointer=1
      shift
      ;;
    --no-claude-pointer)
      sync_claude_pointer=0
      shift
      ;;
    --install-skills)
      install_skills=1
      shift
      ;;
    --submodule)
      [[ $# -ge 2 ]] || usage
      submodules+=("$2")
      shift 2
      ;;
    --with-submodules)
      include_submodules=1
      shift
      ;;
    --local-only)
      local_only=1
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
    -*)
      echo "unknown option: $1" >&2
      usage
      ;;
    *)
      if [[ -z "$target_repo" ]]; then
        target_repo="$1"
        shift
      else
        echo "unexpected argument: $1" >&2
        usage
      fi
      ;;
  esac
done

[[ -n "$target_repo" ]] || {
  echo "error: target repository path is required (positional arg or TARGET_REPO)" >&2
  usage
}

validate_relpath() {
  local label="$1" rel="$2"
  if [[ -z "$rel" || "$rel" == /* || "$rel" == -* ]]; then
    echo "error: $label must be a safe relative path, got: $rel" >&2
    exit 2
  fi
  case "/$rel/" in
    */../* | */./*)
      echo "error: $label must not contain '..' or '.' segments: $rel" >&2
      exit 2
      ;;
  esac
}

validate_relpath "--scripts-dir" "$scripts_dir"
validate_relpath "--plan-path" "$plan_path"

failed=0

detect_base_branch() {
  local repo="$1" explicit="$2"
  if [[ -n "$explicit" ]]; then
    echo "$explicit"
    return
  fi
  if git -C "$repo" show-ref --verify --quiet refs/heads/development \
    || git -C "$repo" show-ref --verify --quiet refs/remotes/origin/development; then
    echo "development"
  else
    echo "main"
  fi
}

sync_file() {
  local src="$1" dest="$2" mode="$3"
  if [[ -L "$dest" ]]; then
    echo "refuse   $dest (symlink; replace manually if intended)" >&2
    failed=1
    return
  fi
  if ((check_only)); then
    if [[ ! -f "$dest" ]]; then
      echo "missing  $dest"
      failed=1
    elif cmp -s "$src" "$dest"; then
      echo "ok       $dest"
    else
      echo "differs  $dest"
      failed=1
    fi
    return
  fi
  if ((dry_run)); then
    if [[ -f "$dest" ]] && cmp -s "$src" "$dest"; then
      echo "ok       $dest (unchanged)"
    else
      echo "dry-run  would write $dest"
    fi
    return
  fi
  mkdir -p "$(dirname "$dest")"
  cp "$src" "$dest"
  chmod "$mode" "$dest"
  echo "wrote    $dest"
}

ensure_git_exclude_entries() {
  local repo="$1"
  shift
  local exclude_rel exclude_path entry
  exclude_rel="$(git -C "$repo" rev-parse --git-path info/exclude)"
  if [[ "$exclude_rel" == /* ]]; then
    exclude_path="$exclude_rel"
  else
    exclude_path="$repo/$exclude_rel"
  fi
  for entry in "$@"; do
    if [[ -f "$exclude_path" ]] && grep -Fqx "$entry" "$exclude_path"; then
      echo "ok       $exclude_path excludes $entry"
      continue
    fi
    if ((check_only)); then
      echo "missing  $entry in $exclude_path"
      failed=1
    elif ((dry_run)); then
      echo "dry-run  would append $entry to $exclude_path"
    else
      mkdir -p "$(dirname "$exclude_path")"
      printf '%s\n' "$entry" >>"$exclude_path"
      echo "excluded $entry in $exclude_path"
    fi
  done
}


ensure_ignored_dir() {
  local repo="$1" rel_dir="$2"
  local dir="$repo/$rel_dir"
  local dest="$dir/.gitignore"
  if [[ -L "$dir" || -L "$dest" ]]; then
    echo "refuse   $dest (symlink)" >&2
    failed=1
    return
  fi
  if ((check_only)); then
    if [[ -f "$dest" ]] && grep -qx '\*' "$dest"; then
      echo "ok       $dest"
    else
      echo "missing  $dest"
      failed=1
    fi
    return
  fi
  if ((dry_run)); then
    if [[ -f "$dest" ]] && grep -qx '\*' "$dest"; then
      echo "ok       $dest (unchanged)"
    else
      echo "dry-run  would write $dest"
    fi
    return
  fi
  mkdir -p "$dir"
  printf '*\n' >"$dest"
  echo "wrote    $dest"
}

audit_or_init_agents() {
  local repo="$1" base="$2" sdir="$3"
  local agents_file="$repo/AGENTS.md"
  local claude_file="$repo/CLAUDE.md"
  local repo_name
  repo_name="$(basename "$repo")"

  if [[ ! -f "$agents_file" ]]; then
    if ((init_agents)) && ((!check_only)); then
      if ((dry_run)); then
        echo "dry-run  would scaffold $agents_file"
      else
        local check_line="${check_cmd:-./$sdir/doc-budget.sh $plan_path}"
        cat >"$agents_file" <<EOF
# $repo_name

Shared working rules: \`$working_rules_path\`.

## Operator contract

- **Base branch:** \`$base\`.
- **Plan:** \`$plan_path\`.
- **Check:** \`$check_line\`.
- **Parallelism:** Keep written paths disjoint across parallel streams and list written paths on a \`Locks:\` line (and \`Plan-row: <ID>\` for parallel plan lanes) in each PR body; no default cap on parallel streams or open PRs.
- **Git & PR rules:** Branch from \`$base\`, open pull requests against \`$base\`, write plain commit subjects with no \`Co-Authored-By:\` or session attribution trailers, and never force-push or rewrite published history.
- **Cross-model PR review:** Include \`Author-model: claude\` or \`Author-model: gemini\` on its own line in every PR body. Background \`cross-review\` handles review, bounded remediation/unblock, and Stage-4 auto-merge (blocking protected paths and \`hold-merge\` PRs); when handling findings manually, resolve addressed threads with \`cross-review-resolve <PR>\` (adding \`--ack-off-diff "<summary>"\` or commenting \`Off-diff-ack: <summary>\` for off-diff findings) and stop for the operator to merge.
- **Operator scripts:** Put multi-command, setup, or \`sudo\` steps for the operator in gitignored \`.operator/YYYY-MM-DD-<slug>.sh\` at the main checkout root (or the superproject's main checkout for a submodule, splitting root commands into \`-sudo.sh\`); commit reusable project tools in \`$sdir/\`.
- **Scratch files:** Put throwaway scripts, logs, and fixtures in \`.scratch/<task>/\` at the repository root and delete them once work is pushed.
EOF
        echo "wrote    $agents_file (starter contract — review and customize)"
      fi
    else
      echo "note     $agents_file missing (pass --init-agents to scaffold a starter AGENTS.md / CLAUDE.md)"
      if ((check_only)); then
        failed=1
      fi
    fi
  else
    echo "ok       $agents_file (existing; left untouched)"
    if ! grep -q '^## Operator contract' "$agents_file"; then
      echo "note     $agents_file has no '## Operator contract' section"
    fi
    if ((enable_cross_review)) && ! grep -q 'Author-model:' "$agents_file"; then
      echo "note     $agents_file does not mention 'Author-model:' for cross-model PR review"
    fi
    if ! grep -q 'Locks:' "$agents_file"; then
      echo "note     $agents_file does not mention 'Locks:' for parallel PRs"
    fi
  fi

  # Maintain 1-line CLAUDE.md pointer to AGENTS.md when AGENTS.md is present and CLAUDE.md is absent.
  if ((sync_claude_pointer)) && { [[ -f "$agents_file" ]] || ((init_agents)); }; then
    if [[ -L "$claude_file" ]]; then
      echo "ok       $claude_file (symlink to AGENTS.md)"
    elif [[ -f "$claude_file" ]]; then
      echo "ok       $claude_file (existing; left untouched)"
    elif ((check_only)); then
      echo "missing  $claude_file (expected '@AGENTS.md' pointer beside AGENTS.md)"
      failed=1
    elif ((dry_run)); then
      echo "dry-run  would write $claude_file ('@AGENTS.md' pointer beside AGENTS.md)"
    else
      printf '@AGENTS.md\n' >"$claude_file"
      echo "wrote    $claude_file ('@AGENTS.md' pointer beside AGENTS.md)"
    fi
  fi
}

run_cross_review_setup() {
  local repo="$1" base="$2"
  local cr_setup="$cross_review_home/setup.sh"
  if [[ ! -f "$cr_setup" ]]; then
    echo "skip     cross-review for $repo: $cr_setup not found (clone David-Xilo/cross-review there or set CROSS_REVIEW_HOME)"
    return
  fi
  local cr_args=("$repo" "--base" "$base")
  if ((check_only)); then
    cr_args+=("--check")
  elif ((dry_run)); then
    cr_args+=("--dry-run")
  fi
  if ! bash "$cr_setup" "${cr_args[@]}"; then
    failed=1
  fi
}

bootstrap_one_repo() {
  local repo_arg="$1" explicit_base="$2" sdir="$3" is_sub="${4:-0}"
  if [[ ! -d "$repo_arg" ]]; then
    echo "error: repository directory does not exist: $repo_arg" >&2
    failed=1
    return
  fi
  local repo
  repo="$(cd "$repo_arg" && pwd -P)"
  if ! git -C "$repo" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
    echo "error: not a git repository: $repo" >&2
    failed=1
    return
  fi
  if [[ -n "$(git -C "$repo" rev-parse --show-superproject-working-tree 2>/dev/null || true)" ]]; then
    is_sub=1
  fi

  local base effective_sdir="$sdir"
  base="$(detect_base_branch "$repo" "$explicit_base")"
  if ((local_only)); then
    effective_sdir=".harness/scripts"
    echo "==> $repo (base: $base, mode: local-only -> $effective_sdir)"
    if ((is_sub)); then
      ensure_git_exclude_entries "$repo" "/.harness/" "/.scratch/"
    else
      ensure_git_exclude_entries "$repo" "/.harness/" "/.scratch/" "/.operator/"
    fi
  else
    echo "==> $repo (base: $base, scripts: $effective_sdir)"
  fi

  ensure_ignored_dir "$repo" ".scratch"
  if ((!is_sub)); then
    ensure_ignored_dir "$repo" ".operator"
  fi

  if ((enable_doc_budget)); then
    sync_file "$harness_root/shared/doc-budget.sh" "$repo/$effective_sdir/doc-budget.sh" 0755
  fi

  if ((enable_hub_merge_gate)); then
    sync_file "$harness_root/shared/hub-merge-gate.sh" "$repo/$effective_sdir/hub-merge-gate.sh" 0755
  fi

  if ((local_only)); then
    echo "note     --local-only: zero files added to git; cross-review, when used, runs from the David-Xilo/cross-review watcher"
    return
  fi

  if ((enable_cross_review)); then
    run_cross_review_setup "$repo" "$base"
  else
    echo "skip     cross-review disabled for $repo"
  fi

  audit_or_init_agents "$repo" "$base" "$sdir"
}

if ((install_skills)); then
  if ((check_only)); then
    echo "==> Checking local harness skill installs"
    bash "$harness_root/install.sh" --check account desk || failed=1
  elif ((dry_run)); then
    echo "dry-run  would run $harness_root/install.sh --link account desk"
  else
    echo "==> Syncing local harness skill installs"
    bash "$harness_root/install.sh" --link account desk || failed=1
  fi
fi

bootstrap_one_repo "$target_repo" "$base_branch" "$scripts_dir"

if ((${#submodules[@]} > 0)); then
  if ((include_submodules)); then
    root_abs="$(cd "$target_repo" && pwd -P)"
    for entry in "${submodules[@]}"; do
      sm_rel="${entry%%:*}"
      sm_rest=""
      sm_base=""
      sm_sdir="scripts"
      if [[ "$entry" == *:* ]]; then
        sm_rest="${entry#*:}"
        sm_base="${sm_rest%%:*}"
        if [[ "$sm_rest" == *:* ]]; then
          sm_sdir="${sm_rest#*:}"
        fi
      fi
      validate_relpath "--submodule" "$sm_rel"
      validate_relpath "--submodule scripts dir" "$sm_sdir"
      bootstrap_one_repo "$root_abs/$sm_rel" "$sm_base" "$sm_sdir" 1
    done
  else
    echo "note     ${#submodules[@]} submodule(s) configured; pass --with-submodules to include them"
  fi
fi

if ((failed)); then
  echo "FAIL     one or more checks or install steps failed" >&2
  exit 1
fi

if ((check_only)); then
  echo "PASS     project harness installation is up to date"
elif ((dry_run)); then
  echo "OK       dry-run complete (no files changed)"
else
  echo "OK       project harness bootstrap complete (review 'git status' and commit in target repo)"
fi
