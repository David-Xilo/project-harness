#!/usr/bin/env bash
# Where each agent harness reads the operator's own skills. Source this file; it runs nothing.
#   harness_names            every harness this repository installs into
#   harness_dir <name>       that harness's skill folder
#   harness_present <name>   true when the harness has a home on this machine
#   skill_dests <name|dir>.. the folders to install into, one per line

# One line per harness: its name, then its skill folder. The folder that holds the skill
# folder is the harness's home. Adding a harness is one line here plus an eval run.
harness_table() {
  printf '%s\t%s\n' \
    claude "${CLAUDE_CONFIG_DIR:-$HOME/.claude}/skills" \
    antigravity "$HOME/.gemini/config/skills"
}

harness_names() {
  local name names=""
  while IFS=$'\t' read -r name _; do
    names="${names:+$names }$name"
  done < <(harness_table)
  echo "$names"
}

harness_dir() {
  local name dir
  while IFS=$'\t' read -r name dir; do
    if [[ "$name" == "$1" ]]; then
      echo "$dir"
      return 0
    fi
  done < <(harness_table)
  return 1
}

harness_present() {
  local dir
  dir="$(harness_dir "$1")" || return 1
  [[ -d "$(dirname "$dir")" ]]
}

# With no argument: $SKILLS_DEST when set, else every harness present on this machine.
# An argument is a harness name or, when it holds a slash, a folder.
skill_dests() {
  local h
  if [[ $# -eq 0 && -n "${SKILLS_DEST:-}" ]]; then
    echo "$SKILLS_DEST"
    return
  fi
  if [[ $# -eq 0 ]]; then
    for h in $(harness_names); do
      if harness_present "$h"; then harness_dir "$h"; fi
    done
    return
  fi
  for h in "$@"; do
    if [[ "$h" == */* ]]; then
      echo "$h"
    else
      harness_dir "$h" || { echo "unknown harness: $h (known: $(harness_names))" >&2; return 1; }
    fi
  done
}
