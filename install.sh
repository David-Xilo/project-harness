#!/usr/bin/env bash
# Install this repository's skills into each agent harness's skill folder.
# Usage: install.sh [--link] [--force] [--check] [--to <harness|folder>]... [account] [desk]
#   account   the skills in account-skills/ (the default)
#   desk      the skills in desk/skills/, for a harness that cannot load the plugin
#   --to      a harness (claude, antigravity, codex, gemini, agents) or a folder; repeatable.
#             Without it: $SKILLS_DEST when set, else every harness found on this machine.
#   --link    symlink each skill to this checkout instead of copying it (Codex gets a copy:
#             it does not list a linked skill folder)
#   --check   install nothing; exit 1 when an installed skill is missing or differs
#   --force   replace a skill of the same name that this script did not install
set -euo pipefail
shopt -s inherit_errexit 2>/dev/null || true
root="$(cd "$(dirname "$0")" && pwd -P)"
# shellcheck source=shared/harnesses.sh
source "$root/shared/harnesses.sh"

usage() {
  sed -n '2,12s/^# \{0,1\}//p' "$0" >&2
  exit 2
}

marker=.project-harness
link=0 force=0 check=0 failed=0
to=() sets=()
while [[ $# -gt 0 ]]; do
  case "$1" in
    --link) link=1 ;;
    --force) force=1 ;;
    --check) check=1 ;;
    --to)
      [[ $# -ge 2 ]] || usage
      to+=("$2")
      shift
      ;;
    account | desk) sets+=("$1") ;;
    *) usage ;;
  esac
  shift
done
[[ ${#sets[@]} -gt 0 ]] || sets=(account)

resolve_path() {
  local p="$1"
  if [[ -d "$p" ]]; then
    (cd "$p" 2>/dev/null && pwd -P)
  else
    local dir base
    dir="$(dirname "$p")"
    base="$(basename "$p")"
    echo "$(cd "$dir" 2>/dev/null && pwd -P)/$base"
  fi
}

# A skill this script put there: a link into this checkout, or a copy carrying the marker.
ours() {
  if [[ -L "$1" ]]; then
    local resolved
    resolved="$(resolve_path "$1" 2>/dev/null || true)"
    [[ -n "$resolved" && "$resolved" == "$root"/* ]]
  else
    [[ -f "$1/$marker" ]]
  fi
}

check_one() {
  local src="$1" target="$2"
  if [[ ! -e "$target" ]]; then
    echo "missing  $target"
    failed=1
  elif diff -rq -x "$marker" "$src" "$target" >/dev/null; then
    echo "ok       $target"
  else
    echo "differs  $target"
    failed=1
  fi
}

install_one() {
  local src="$1" target="$2" as_link="$3"
  if [[ -e "$target" || -L "$target" ]] && ! ours "$target" && ((!force)); then
    echo "kept     $target (this script did not install it; --force replaces it)"
    failed=1
    return
  fi
  rm -rf "$target"
  mkdir -p "$(dirname "$target")"
  if ((as_link)); then
    ln -s "$src" "$target"
    echo "linked   $target"
  else
    cp -rL "$src" "$target"
    : >"$target/$marker"
    echo "copied   $target"
  fi
}

dests="$(skill_dests "${to[@]}")"
[[ -n "$dests" ]] || { echo "no harness found on this machine; name one with --to" >&2; exit 1; }

for set in "${sets[@]}"; do
  case "$set" in
    account) from="$root/account-skills" ;;
    desk) from="$root/desk/skills" ;;
  esac
  while IFS= read -r dest; do
    if [[ "$set" == desk && "$dest" == "$(harness_dir claude)" ]]; then
      echo "skipped  $dest (Claude Code loads desk as a plugin: claude plugin install desk@project-harness)"
      continue
    fi
    as_link="$link"
    if ((link)) && [[ "$dest" == "$(harness_dir codex)" ]]; then
      as_link=0
      echo "note     $dest gets copies (Codex does not list a linked skill folder)"
    fi
    for src in "$from"/*/; do
      src="${src%/}"
      [[ -f "$src/SKILL.md" ]] || continue
      if ((check)); then
        check_one "$src" "$dest/$(basename "$src")"
      else
        install_one "$src" "$dest/$(basename "$src")" "$as_link"
      fi
    done
  done <<<"$dests"
done
if ((!check)); then
  echo "note     a session reads its skills when it starts: start a new session to use these"
fi
exit "$failed"
