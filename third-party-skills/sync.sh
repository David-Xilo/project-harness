#!/usr/bin/env bash
# Keep the third-party skills in each agent harness's skill folder equal to the commits pinned
# in sources.tsv.
# Usage: sync.sh [--force] [--to <harness|folder>]... --check | --install | --prune | --diff [skill] | --accept [skill[@sha]...]
# Without --to: $SKILLS_DEST when set, else every harness found on this machine.
set -euo pipefail
shopt -s inherit_errexit 2>/dev/null || true
cd "$(dirname "$0")"

# shellcheck source=../shared/harnesses.sh
source ../shared/harnesses.sh

list=sources.tsv
marker=.project-harness-third-party
cache="${XDG_CACHE_HOME:-$HOME/.cache}/third-party-skills"
reviewed_file="$cache/.last-diff.tsv"
export GIT_TERMINAL_PROMPT=0 GIT_SSH_COMMAND="ssh -oBatchMode=yes"

usage() {
  echo "usage: sync.sh [--force] [--to <harness|folder>]... --check | --install | --prune | --diff [skill] | --accept [skill[@sha]...]" >&2
  exit 2
}

tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

# Deterministic, collision-free cache key derived from the full repository URL.
repo_cache_key() {
  local url="$1" stripped slug hash
  stripped="${url%.git}"
  stripped="${stripped%/}"
  slug="$(printf '%s' "$stripped" | awk -F'[/:]' '{
    if (NF >= 2 && $(NF-1) != "") print $(NF-1) "--" $NF
    else print $NF
  }' | tr -c 'A-Za-z0-9._-' '_')"
  hash="$(printf '%s' "$url" | cksum | awk '{print $1}')"
  echo "${slug}-${hash}"
}

# Print the path of a clone of <url>: matching clone in $SKILL_CLONES if present, else a cached clone.
clone_of() {
  local url="$1" base key existing_url
  base="$(basename "$url" .git)"
  if [[ -n "${SKILL_CLONES:-}" && -d "$SKILL_CLONES/$base/.git" ]]; then
    existing_url="$(git -C "$SKILL_CLONES/$base" remote get-url origin 2>/dev/null || true)"
    if [[ -z "$existing_url" || "${existing_url%.git}" == "${url%.git}" ]]; then
      echo "$SKILL_CLONES/$base"
      return
    fi
  fi
  key="$(repo_cache_key "$url")"
  if [[ ! -d "$cache/$key/.git" ]]; then
    mkdir -p "$cache"
    git clone --quiet "$url" "$cache/$key" >&2
  fi
  echo "$cache/$key"
}

validate_row() {
  local name="$1" url="$2" path="$3" commit="$4"
  [[ "$name" =~ ^[a-z0-9][a-z0-9-]*$ ]] || { echo "bad skill name in $list: $name" >&2; return 1; }
  [[ -n "$url" ]] || { echo "empty repository url in $list for $name" >&2; return 1; }
  case "$url" in
    https://* | http://* | ssh://* | git@* | file://* | /*) ;;
    *) echo "unsupported repository url in $list for $name: $url" >&2; return 1 ;;
  esac
  if [[ -z "$path" || "$path" == /* || "$path" == -* || "$path" == ".." || "$path" == ../* || "$path" == */.. || "$path" == */../* ]]; then
    echo "unsafe skill path in $list for $name: $path" >&2
    return 1
  fi
  [[ "$commit" =~ ^[0-9a-f]{40}$ ]] || { echo "commit must be a 40-char hex SHA in $list for $name: $commit" >&2; return 1; }
}

check_no_symlinks() {
  local repo="$1" commit="$2" path="$3" links
  links="$(git -C "$repo" ls-tree -r "$commit" -- "$path" | awk '$1 == "120000" { print $4 }')"
  if [[ -n "$links" ]]; then
    echo "refusing $path at ${commit:0:7}: contains symlink(s):" >&2
    printf '%s\n' "$links" >&2
    return 1
  fi
}

# Export <path> at <commit> from <repo> and print the folder that holds it.
export_at() {
  local repo="$1" commit="$2" path="$3" out
  git -C "$repo" cat-file -e "$commit^{commit}" 2>/dev/null || git -C "$repo" fetch --quiet origin
  check_no_symlinks "$repo" "$commit" "$path"
  out="$tmp/$(basename "$repo")-$commit"
  mkdir -p "$out"
  if ! git -C "$repo" archive "$commit" -- "$path" 2>/dev/null | tar -x -C "$out" 2>/dev/null || [[ ! -d "$out/$path" ]]; then
    echo "$path is not in $(basename "$repo") at ${commit:0:7}" >&2
    return 1
  fi
  if [[ -n "$(find "$out/$path" -type l 2>/dev/null)" ]]; then
    echo "refusing $path at ${commit:0:7}: extracted symlink detected" >&2
    return 1
  fi
  echo "$out/$path"
}

# The newest upstream commit the clone knows about.
tip_of() {
  git -C "$1" rev-parse --verify --quiet origin/HEAD || git -C "$1" rev-parse HEAD
}

wanted() {
  local name="$1"
  shift
  [[ $# -eq 0 ]] && return 0
  local s
  for s in "$@"; do
    [[ "${s%%@*}" == "$name" ]] && return 0
  done
  return 1
}

explicit_sha_for() {
  local name="$1"
  shift
  local s
  for s in "$@"; do
    if [[ "$s" == "$name@"* ]]; then
      echo "${s#*@}"
      return 0
    fi
  done
  return 1
}

reviewed_sha_for() {
  local name="$1"
  [[ -f "$reviewed_file" ]] || return 1
  awk -F'\t' -v n="$name" '$1 == n { sha = $2 } END { if (sha != "") print sha }' "$reviewed_file"
}

record_reviewed_sha() {
  local name="$1" sha="$2"
  mkdir -p "$cache"
  touch "$reviewed_file"
  awk -F'\t' -v OFS='\t' -v n="$name" -v s="$sha" '
    $1 == n { $2 = s; found = 1 }
    { print }
    END { if (!found) print n, s }
  ' "$reviewed_file" >"$tmp/reviewed"
  cat "$tmp/reviewed" >"$reviewed_file"
}

install_one() {
  local name="$1" src="$2" commit="$3" dest target
  [[ -d "$src" ]] || return 1
  for dest in "${dests[@]}"; do
    target="${dest:?}/$name"
    if [[ -e "$target" || -L "$target" ]] && [[ ! -f "$target/$marker" ]] && ((!force)); then
      echo "kept     $target (not installed by sync.sh; pass --force to replace)" >&2
      failed=1
      continue
    fi
    rm -rf "$target"
    mkdir -p "$dest"
    cp -r "$src" "$target"
    printf '%s\n' "$commit" >"$target/$marker"
    echo "installed $name @ ${commit:0:7} in $dest"
  done
}

force=0
to=()
while [[ $# -gt 0 ]]; do
  case "$1" in
    --force)
      force=1
      shift
      ;;
    --to)
      [[ $# -ge 2 ]] || usage
      to+=("$2")
      shift 2
      ;;
    --check | --install | --prune | --diff | --accept)
      break
      ;;
    *)
      usage
      ;;
  esac
done

dests=()
while IFS= read -r line; do
  [[ -n "$line" ]] && dests+=("$line")
done < <(skill_dests "${to[@]}")
[[ ${#dests[@]} -gt 0 ]] || { echo "no harness found on this machine; name one with --to" >&2; exit 1; }

mode="${1:-}"
[[ -n "$mode" ]] && shift
case "$mode" in --check | --install | --prune | --diff | --accept) ;; *) usage ;; esac

listed=" "
while IFS=$'\t' read -r name url path commit; do
  validate_row "$name" "$url" "$path" "$commit" || exit 1
  listed+="$name "
done < <(grep -v -e '^#' -e '^$' "$list")

prune_or_check_stale() {
  local action="$1" dest entry base
  for dest in "${dests[@]}"; do
    [[ -d "$dest" ]] || continue
    for entry in "$dest"/*; do
      [[ -d "$entry" && ! -L "$entry" && -f "$entry/$marker" ]] || continue
      base="$(basename "$entry")"
      if [[ "$listed" != *" $base "* ]]; then
        if [[ "$action" == "prune" ]]; then
          rm -rf -- "$entry"
          echo "pruned   $entry (removed from $list)"
        else
          echo "extra    $entry (installed by sync.sh, no longer in $list; run --prune)"
          failed=1
        fi
      fi
    done
  done
}

failed=0
if [[ "$mode" == "--prune" ]]; then
  prune_or_check_stale prune
  exit "$failed"
fi

fetched=" "
while IFS=$'\t' read -r name url path commit; do
  validate_row "$name" "$url" "$path" "$commit" || exit 1
  repo="$(clone_of "$url")"
  case "$mode" in
    --check)
      src="$(export_at "$repo" "$commit" "$path")"
      for dest in "${dests[@]}"; do
        if [[ ! -d "$dest/$name" ]]; then
          echo "missing  $dest/$name"
          failed=1
        elif diff -rq -x "$marker" "$src" "$dest/$name" >/dev/null; then
          echo "ok       $dest/$name @ ${commit:0:7}"
        else
          echo "differs  $dest/$name (installed copy is not ${commit:0:7})"
          failed=1
        fi
      done
      ;;
    --install)
      src="$(export_at "$repo" "$commit" "$path")"
      install_one "$name" "$src" "$commit"
      ;;
    --diff)
      if [[ "$fetched" != *" $repo "* ]]; then
        git -C "$repo" fetch --quiet origin || echo "could not fetch $url; comparing with what the clone has" >&2
        fetched+="$repo "
      fi
      tip="$(tip_of "$repo")"
      check_no_symlinks "$repo" "$tip" "$path" || { failed=1; continue; }
      record_reviewed_sha "$name" "$tip"
      if git -C "$repo" diff --quiet "$commit" "$tip" -- "$path"; then
        echo "unchanged  $name"
      elif [[ $# -gt 0 ]] && wanted "$name" "$@"; then
        git -C "$repo" --no-pager diff "$commit" "$tip" -- "$path"
      else
        echo "changed    $name (${commit:0:7} -> ${tip:0:7})"
        git -C "$repo" --no-pager diff --stat "$commit" "$tip" -- "$path"
      fi
      ;;
    --accept)
      wanted "$name" "$@" || continue
      target_sha="$(explicit_sha_for "$name" "$@" || true)"
      if [[ -z "$target_sha" ]]; then
        reviewed="$(reviewed_sha_for "$name" || true)"
        tip="$(tip_of "$repo")"
        if [[ -z "$reviewed" ]]; then
          echo "refusing $name: run --diff first (or pass $name@<40-char-sha>)" >&2
          failed=1
          continue
        fi
        if [[ "$reviewed" != "$tip" ]]; then
          echo "refusing $name: upstream moved since last --diff (${reviewed:0:7} -> ${tip:0:7}); re-run --diff" >&2
          failed=1
          continue
        fi
        target_sha="$reviewed"
      else
        [[ "$target_sha" =~ ^[0-9a-f]{40}$ ]] || { echo "bad commit SHA for $name: $target_sha" >&2; exit 1; }
      fi
      if git -C "$repo" diff --quiet "$commit" "$target_sha" -- "$path"; then
        echo "unchanged  $name"
        continue
      fi
      src="$(export_at "$repo" "$target_sha" "$path")"
      awk -v n="$name" -v c="$target_sha" 'BEGIN { FS = OFS = "\t" } $1 == n { $4 = c } { print }' "$list" >"$tmp/list"
      cat "$tmp/list" >"$list"
      install_one "$name" "$src" "$target_sha"
      ;;
  esac
done < <(grep -v -e '^#' -e '^$' "$list")
if [[ "$mode" == "--check" ]]; then
  prune_or_check_stale check
fi
exit "$failed"
