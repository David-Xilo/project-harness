#!/usr/bin/env bash
# Where each agent harness reads the operator's own skills. Source this file; it runs nothing.
#   harness_names            every harness this repository installs into
#   harness_dir <name>       that harness's skill folder
#   harness_present <name>   true when the harness has a home on this machine
#   skill_dests <name|dir>.. the folders to install into, one per line

harness_names() { echo "claude antigravity codex gemini agents"; }

harness_dir() {
  case "$1" in
    claude) echo "${CLAUDE_CONFIG_DIR:-$HOME/.claude}/skills" ;;
    antigravity) echo "$HOME/.gemini/config/skills" ;;
    codex) echo "${CODEX_HOME:-$HOME/.codex}/skills" ;;
    gemini) echo "$HOME/.gemini/skills" ;;
    # Codex and Gemini CLI also read this one, so name it in place of theirs, never beside them.
    agents) echo "$HOME/.agents/skills" ;;
    *) return 1 ;;
  esac
}

harness_present() {
  case "$1" in
    claude) [[ -d "${CLAUDE_CONFIG_DIR:-$HOME/.claude}" ]] ;;
    antigravity) [[ -d "$HOME/.gemini/config" ]] ;;
    codex) [[ -d "${CODEX_HOME:-$HOME/.codex}" ]] ;;
    gemini) [[ -f "$HOME/.gemini/settings.json" || -d "$HOME/.gemini/skills" ]] ;;
    *) return 1 ;;
  esac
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
