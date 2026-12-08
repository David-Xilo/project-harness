#!/usr/bin/env bash
# Audit and safely clean merged git worktrees without touching dirty, active, or unmerged work.
# Usage: worktree-clean.sh [--base <ref>] [--include-at-base] [--apply] [repo...]
#   --base <ref>       Base branch or ref to compare against (default: auto-detect development/main/master).
#   --include-at-base  Also treat clean worktrees at the exact <base> tip as SAFE (use only when no streams are active).
#   --apply            Remove ONLY SAFE worktrees (never uses --force) and prune missing records.
#                      Without --apply, runs read-only and prints SAFE vs KEEP worktrees.
set -euo pipefail
shopt -s inherit_errexit 2>/dev/null || true

usage() {
  sed -n '2,7s/^# \{0,1\}//p' "$0" >&2
  exit 2
}

base_override=""
include_at_base=0
apply=0
repos=()
while [[ $# -gt 0 ]]; do
  case "$1" in
    --base)
      [[ $# -ge 2 ]] || usage
      base_override="$2"
      shift 2
      ;;
    --include-at-base)
      include_at_base=1
      shift
      ;;
    --apply)
      apply=1
      shift
      ;;
    -h | --help)
      usage
      ;;
    --)
      shift
      while [[ $# -gt 0 ]]; do
        repos+=("$1")
        shift
      done
      ;;
    -*)
      usage
      ;;
    *)
      repos+=("$1")
      shift
      ;;
  esac
done

[[ ${#repos[@]} -gt 0 ]] || repos=(.)
caller_pwd="$(pwd -P)"

resolve_base() {
  local repo="$1" ref sym short
  if [[ -n "$base_override" ]]; then
    if git -C "$repo" rev-parse --verify --quiet "${base_override}^{commit}" >/dev/null 2>&1; then
      printf '%s\n' "$base_override"
      return 0
    fi
    echo "error    $repo: base ref not found: $base_override" >&2
    return 1
  fi

  for ref in refs/heads/development refs/remotes/origin/development; do
    if git -C "$repo" show-ref --verify --quiet "$ref"; then
      short="${ref#refs/heads/}"
      printf '%s\n' "${short#refs/remotes/}"
      return 0
    fi
  done

  sym="$(git -C "$repo" symbolic-ref --short refs/remotes/origin/HEAD 2>/dev/null || true)"
  if [[ -n "$sym" ]] && git -C "$repo" rev-parse --verify --quiet "${sym}^{commit}" >/dev/null 2>&1; then
    printf '%s\n' "$sym"
    return 0
  fi

  for ref in refs/heads/main refs/heads/master refs/remotes/origin/main refs/remotes/origin/master; do
    if git -C "$repo" show-ref --verify --quiet "$ref"; then
      short="${ref#refs/heads/}"
      printf '%s\n' "${short#refs/remotes/}"
      return 0
    fi
  done

  echo "error    $repo: could not determine base branch (pass --base <ref>)" >&2
  return 1
}

clean_repo() {
  local raw_repo="$1" repo base base_oid
  if [[ ! -d "$raw_repo" ]]; then
    echo "error    not a directory: $raw_repo" >&2
    return 1
  fi
  repo="$(git -C "$raw_repo" rev-parse --show-toplevel 2>/dev/null || true)"
  if [[ -z "$repo" ]]; then
    echo "error    not a git repository: $raw_repo" >&2
    return 1
  fi
  base="$(resolve_base "$repo")" || return 1
  base_oid="$(git -C "$repo" rev-parse --verify --quiet "${base}^{commit}" 2>/dev/null || true)"
  if [[ -z "$base_oid" ]]; then
    echo "error    $repo: could not resolve commit for base ref: $base" >&2
    return 1
  fi

  local wt_paths=() wt_heads=() wt_branches=() wt_locked=()
  local cur_path="" cur_head="" cur_branch="" cur_locked=0 line
  while IFS= read -r line || [[ -n "$cur_path" ]]; do
    if [[ -z "$line" ]]; then
      if [[ -n "$cur_path" ]]; then
        wt_paths+=("$cur_path")
        wt_heads+=("$cur_head")
        wt_branches+=("${cur_branch:-(detached)}")
        wt_locked+=("$cur_locked")
        cur_path=""
        cur_head=""
        cur_branch=""
        cur_locked=0
      fi
      continue
    fi
    case "$line" in
      "worktree "*) cur_path="${line#worktree }" ;;
      "HEAD "*) cur_head="${line#HEAD }" ;;
      "branch "*) cur_branch="${line#branch refs/heads/}" ;;
      "detached") cur_branch="(detached)" ;;
      "locked"*) cur_locked=1 ;;
    esac
  done < <(git -C "$repo" worktree list --porcelain; printf '\n')

  local invoked_real=""
  invoked_real="$(cd "$repo" && pwd -P)"

  local extra_count=$(( ${#wt_paths[@]} - 1 ))
  echo "=== $repo (base: $base, extra worktrees: $extra_count) ==="
  if (( extra_count <= 0 )); then
    echo "ok       no extra worktrees"
    return 0
  fi

  local safe_existing=() safe_missing=0 kept=0 removed=0 rc=0
  local i wt_p wt_h wt_b wt_l wt_real status_out dirty ahead
  for (( i = 1; i < ${#wt_paths[@]}; i++ )); do
    wt_p="${wt_paths[$i]}"
    wt_h="${wt_heads[$i]}"
    wt_b="${wt_branches[$i]}"
    wt_l="${wt_locked[$i]}"

    if [[ "$wt_l" == "1" ]]; then
      echo "KEEP     $wt_p [$wt_b] (locked)"
      kept=$(( kept + 1 ))
      continue
    fi
    if [[ ! -d "$wt_p" ]]; then
      echo "SAFE     $wt_p [$wt_b] (missing-dir, prunable)"
      safe_missing=$(( safe_missing + 1 ))
      continue
    fi
    wt_real="$(cd "$wt_p" && pwd -P)"
    if [[ "$wt_real" == "$invoked_real" || "$caller_pwd" == "$wt_real" || "$caller_pwd" == "$wt_real"/* ]]; then
      echo "KEEP     $wt_p [$wt_b] (current worktree)"
      kept=$(( kept + 1 ))
      continue
    fi
    if [[ -z "$wt_h" ]]; then
      echo "KEEP     $wt_p [$wt_b] (unborn or missing HEAD)"
      kept=$(( kept + 1 ))
      continue
    fi

    # Always include untracked and ignored files regardless of user git config so non-forced
    # removal cannot wipe ignored local files (e.g. .env, local settings) or hidden untracked work.
    if status_out="$(git -C "$wt_p" -c status.showUntrackedFiles=all status --porcelain --untracked-files=all --ignored 2>/dev/null)"; then
      if [[ -z "$status_out" ]]; then
        dirty=0
      else
        dirty="$(printf '%s\n' "$status_out" | wc -l | tr -d '[:space:]')"
      fi
    else
      dirty=1
    fi
    ahead="$(git -C "$repo" rev-list --count "${base}..${wt_h}" 2>/dev/null || echo "-1")"

    if [[ "$dirty" != "0" ]]; then
      echo "KEEP     $wt_p [$wt_b] (dirty=$dirty, ahead=$ahead)"
      kept=$(( kept + 1 ))
    elif [[ "$wt_h" == "$base_oid" && "$include_at_base" == "0" ]]; then
      echo "KEEP     $wt_p [$wt_b] (at $base tip; may be active — pass --include-at-base when idle)"
      kept=$(( kept + 1 ))
    elif [[ "$ahead" == "0" ]]; then
      echo "SAFE     $wt_p [$wt_b] (clean & merged into $base)"
      safe_existing+=("$wt_p")
    elif [[ "$ahead" != "-1" ]] && git -C "$repo" diff --quiet "${base}...${wt_h}" 2>/dev/null; then
      echo "SAFE     $wt_p [$wt_b] (clean & zero diff vs $base)"
      safe_existing+=("$wt_p")
    else
      echo "KEEP     $wt_p [$wt_b] (dirty=$dirty, ahead=$ahead)"
      kept=$(( kept + 1 ))
    fi
  done

  if (( apply )); then
    for wt_p in "${safe_existing[@]+"${safe_existing[@]}"}"; do
      if git -C "$repo" worktree remove -- "$wt_p"; then
        removed=$(( removed + 1 ))
      else
        echo "error    failed to remove worktree: $wt_p" >&2
        kept=$(( kept + 1 ))
        rc=1
      fi
    done
    if (( removed > 0 || safe_missing > 0 )); then
      if ! git -C "$repo" worktree prune; then
        echo "error    git worktree prune failed for $repo" >&2
        rc=1
      fi
    fi
    echo "done     removed=$removed pruned_missing=$safe_missing kept=$kept"
    return "$rc"
  else
    echo "audit    safe=${#safe_existing[@]} missing=$safe_missing kept=$kept (pass --apply to remove SAFE worktrees)"
  fi
}

failed=0
for r in "${repos[@]}"; do
  clean_repo "$r" || failed=1
done
exit "$failed"
