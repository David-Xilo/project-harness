#!/usr/bin/env bash
# Install or verify project-harness guard scripts, cross-model PR review, scratch setup,
# and AGENTS.md / CLAUDE.md conventions in a target git repository.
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
#   --cross-review | --no-cross-review       Install/check cross-review workflow (env: ENABLE_CROSS_REVIEW; default: 1)
#   --gemini-runner <csv>          Self-hosted runner labels for Gemini review (env: CROSS_REVIEW_GEMINI_RUNNER)
#   --claude-model <id>            Override Claude reviewer model (env: CROSS_REVIEW_CLAUDE_MODEL)
#   --claude-effort <level>        Override Claude reviewer effort (env: CROSS_REVIEW_CLAUDE_EFFORT)
#   --gemini-model <id>            Override Gemini reviewer model (env: CROSS_REVIEW_GEMINI_MODEL)
#   --cross-review-prompt <file>   Copy/check project-specific .github/cross-review-prompt.md (env: CROSS_REVIEW_PROMPT)
#   --extra-rule-file <relpath>    Extra repo rule file listed in cross-review.json (repeatable; env: CROSS_REVIEW_EXTRA_RULE_FILES)
#   --create-labels                Create cross-review and remediation GitHub labels (env: CREATE_LABELS=1)
#   --init-agents                  Scaffold starter AGENTS.md (+ CLAUDE.md pointer) when AGENTS.md is missing
#   --claude-pointer | --no-claude-pointer   Ensure 1-line CLAUDE.md -> @AGENTS.md when AGENTS.md exists (default: 1)
#   --install-skills               Run project-harness install.sh --link account desk before bootstrapping
#   --submodule <rel[:base[:dir]]> Register a child git repo (repeatable; env: PROJECT_SUBMODULES)
#   --with-submodules              Also apply/check registered submodules (env: INCLUDE_SUBMODULES=1)
#   --local-only                   Install into gitignored .harness/ + .git/info/exclude (zero tracked files; env: LOCAL_ONLY=1)
#   --verify-github                Read-only gh check for labels, reviewer secret, and runner registration
#   --check                        Read-only drift & completeness check; exit 1 if anything enabled is missing/differs
#   --dry-run                      Print every planned action without modifying files or GitHub
#   -h, --help                     Show this help
set -euo pipefail
shopt -s inherit_errexit 2>/dev/null || true

harness_root="$(cd "$(dirname "$0")/.." && pwd -P)"

usage() {
  sed -n '2,33s/^# \{0,1\}//p' "$0" >&2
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
gemini_runner="${CROSS_REVIEW_GEMINI_RUNNER:-}"
claude_model="${CROSS_REVIEW_CLAUDE_MODEL:-}"
claude_effort="${CROSS_REVIEW_CLAUDE_EFFORT:-}"
gemini_model="${CROSS_REVIEW_GEMINI_MODEL:-}"
cross_review_prompt="${CROSS_REVIEW_PROMPT:-}"
create_labels="${CREATE_LABELS:-0}"
init_agents="${INIT_AGENTS:-0}"
sync_claude_pointer="${SYNC_CLAUDE_POINTER:-1}"
install_skills="${INSTALL_SKILLS:-0}"
include_submodules="${INCLUDE_SUBMODULES:-0}"
local_only="${LOCAL_ONLY:-0}"
verify_github="${VERIFY_GITHUB:-0}"
check_only=0
dry_run=0

submodules=()
if [[ -n "${PROJECT_SUBMODULES:-}" ]]; then
  while IFS= read -r _sm; do
    [[ -n "$_sm" ]] && submodules+=("$_sm")
  done < <(printf '%s\n' "$PROJECT_SUBMODULES" | tr ' \t' '\n\n')
fi

extra_rule_files=()
if [[ -n "${CROSS_REVIEW_EXTRA_RULE_FILES:-}" ]]; then
  while IFS= read -r _rf; do
    [[ -n "$_rf" ]] && extra_rule_files+=("$_rf")
  done < <(printf '%s\n' "$CROSS_REVIEW_EXTRA_RULE_FILES" | tr ' \t' '\n\n')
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
    --gemini-runner)
      [[ $# -ge 2 ]] || usage
      gemini_runner="$2"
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
    --cross-review-prompt)
      [[ $# -ge 2 ]] || usage
      cross_review_prompt="$2"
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
    --verify-github)
      verify_github=1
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

if [[ -n "$cross_review_prompt" && ! -f "$cross_review_prompt" ]]; then
  echo "error: --cross-review-prompt file not found: $cross_review_prompt" >&2
  exit 1
fi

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
- **Parallelism & queue caps:** Keep written paths disjoint across parallel streams and list written paths on a \`Locks:\` line in each PR body; pause new waves when 3 or more open PRs wait on the operator.
- **Git & PR rules:** Branch from \`$base\`, open pull requests against \`$base\`, write plain commit subjects with no \`Co-Authored-By:\` or session attribution trailers, and never force-push or rewrite published history.
- **Cross-model PR review:** Include \`Author-model: claude\` or \`Author-model: gemini\` on its own line in every PR body. On repositories watched by \`watch.py\`, stop once the ready PR is opened (the watcher runs one cross-model review and one automated author remediation pass); otherwise answer every finding once, resolve addressed threads (\`python3 -I scripts/crossreview.py resolve-threads <PR>\`), and stop for the operator to merge.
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

github_slug_from_remote() {
  local url="$1"
  url="${url%.git}"
  case "$url" in
    git@github.com:*)
      echo "${url#git@github.com:}"
      ;;
    https://github.com/*)
      echo "${url#https://github.com/}"
      ;;
    ssh://git@github.com/*)
      echo "${url#ssh://git@github.com/}"
      ;;
    *)
      echo ""
      ;;
  esac
}

verify_github_state() {
  local repo="$1" runner_csv="$2"
  if ! command -v gh >/dev/null 2>&1; then
    echo "note     gh CLI not installed; skipping GitHub verification"
    return
  fi
  local remote_url slug
  remote_url="$(git -C "$repo" remote get-url origin 2>/dev/null || true)"
  slug="$(github_slug_from_remote "$remote_url")"
  if [[ -z "$slug" ]]; then
    echo "note     $repo has no GitHub origin remote; skipping GitHub verification"
    return
  fi
  echo "github   checking $slug"

  local labels_out
  if labels_out="$(gh label list --repo "$slug" --limit 100 --json name --jq '.[].name' 2>/dev/null)"; then
    local lbl
    for lbl in cross-reviewed cross-review-failed cross-remediated cross-remediation-failed; do
      if grep -qx "$lbl" <<<"$labels_out"; then
        echo "ok       github label '$lbl' on $slug"
      else
        echo "missing  github label '$lbl' on $slug (re-run with --create-labels)"
        failed=1
      fi
    done
  else
    echo "note     could not read labels on $slug (check 'gh auth status')"
  fi

  local secrets_out
  if ((local_only)); then
    return
  fi
  if secrets_out="$(gh secret list --repo "$slug" 2>/dev/null)"; then
    if awk '{print $1}' <<<"$secrets_out" | grep -qx 'CLAUDE_CODE_OAUTH_TOKEN'; then
      echo "ok       github secret CLAUDE_CODE_OAUTH_TOKEN set on $slug"
    else
      echo "missing  github secret CLAUDE_CODE_OAUTH_TOKEN on $slug (needed for Gemini PR -> Claude review)"
      failed=1
    fi
  else
    echo "note     could not list Actions secrets on $slug"
  fi

  local effective_runner="${runner_csv:-self-hosted,cross-review}"
  local runners_json
  if runners_json="$(gh api "repos/$slug/actions/runners" 2>/dev/null)"; then
    local runner_check
    runner_check="$(python3 -c '
import json, sys
want = {x.strip().lower() for x in sys.argv[1].split(",") if x.strip()}
data = json.loads(sys.stdin.read())
matched = []
for r in data.get("runners", []):
    have = {l.get("name", "").lower() for l in r.get("labels", [])}
    if want.issubset(have):
        rname = r.get("name")
        rstatus = r.get("status")
        matched.append(f"{rname} ({rstatus})")
if matched:
    print("OK:" + ", ".join(matched))
else:
    print("MISSING")
' "$effective_runner" <<<"$runners_json")"
    if [[ "$runner_check" == OK:* ]]; then
      echo "ok       github runner matching [$effective_runner] on $slug: ${runner_check#OK:}"
    else
      echo "missing  github self-hosted runner with labels [$effective_runner] on $slug (needed for Claude PR -> Gemini review)"
      failed=1
    fi
  else
    echo "note     could not query Actions runners on $slug (requires repo admin scope)"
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
    sync_file "$harness_root/shared/cross-review/crossreview.py" "$repo/$effective_sdir/crossreview.py" 0755
    if ((create_labels)) && ((!check_only)) && ((!dry_run)); then
      if command -v gh >/dev/null 2>&1; then
        local remote_url slug
        remote_url="$(git -C "$repo" remote get-url origin 2>/dev/null || true)"
        slug="$(github_slug_from_remote "$remote_url")"
        if [[ -n "$slug" ]]; then
          gh label create cross-reviewed --repo "$slug" --color "0E8A16" --description "One cross-model PR review completed" --force
          gh label create cross-review-failed --repo "$slug" --color "D93F0B" --description "Automated cross-model PR review failed; remove label to retry once" --force
          gh label create cross-remediated --repo "$slug" --color "1D76DB" --description "One automated author remediation pass completed" --force
          gh label create cross-remediation-failed --repo "$slug" --color "B60205" --description "Automated author remediation escalated; remove label to retry once" --force
        fi
      fi
    fi
    echo "note     --local-only: zero files added to git; cross-review runs via shared/cross-review/watch.py"
    if ((verify_github)) && ((!dry_run)); then
      verify_github_state "$repo" "$gemini_runner"
    fi
    return
  fi

  if ((enable_cross_review)); then
    local cr_args=("$repo" "--base" "$base")
    [[ -n "$gemini_runner" ]] && cr_args+=("--gemini-runner" "$gemini_runner")
    [[ -n "$claude_model" ]] && cr_args+=("--claude-model" "$claude_model")
    [[ -n "$claude_effort" ]] && cr_args+=("--claude-effort" "$claude_effort")
    [[ -n "$gemini_model" ]] && cr_args+=("--gemini-model" "$gemini_model")
    if ((${#extra_rule_files[@]} > 0)); then
      local rf
      for rf in "${extra_rule_files[@]}"; do
        validate_relpath "--extra-rule-file" "$rf"
        cr_args+=("--extra-rule-file" "$rf")
      done
    fi
    ((create_labels)) && ((!check_only)) && ((!dry_run)) && cr_args+=("--create-labels")
    ((check_only)) && cr_args+=("--check")
    ((dry_run)) && cr_args+=("--dry-run")

    if ! bash "$harness_root/shared/cross-review/setup.sh" "${cr_args[@]}"; then
      failed=1
    fi

    if [[ -n "$cross_review_prompt" ]]; then
      sync_file "$cross_review_prompt" "$repo/.github/cross-review-prompt.md" 0644
    fi
  else
    echo "skip     cross-review disabled for $repo"
  fi

  audit_or_init_agents "$repo" "$base" "$sdir"

  if ((verify_github)) && ((enable_cross_review)) && ((!dry_run)); then
    verify_github_state "$repo" "$gemini_runner"
  fi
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
