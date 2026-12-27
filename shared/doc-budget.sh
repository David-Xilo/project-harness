#!/usr/bin/env bash
# Fail when a plan file is over its size budget or still holds finished rows.
# Usage: doc-budget.sh [--keep-done | --done <regex>] <file>:<max KB>...
# Copy it into a project and call it from the project's check command.
set -euo pipefail

usage() {
  echo "usage: doc-budget.sh [--keep-done | --done <regex>] <file>:<max KB>..." >&2
  exit 2
}

# A finished row: a ticked checkbox, or a table cell that starts with "Done" ("Done when" is not one).
done_row='^[[:space:]]*[-*] \[[xX]\]|^\|(.*\|)?[[:space:]]*(\*\*)?Done([.:*]| \(|[[:space:]]*\|)'

while [[ "${1:-}" == --* ]]; do
  case "$1" in
    --keep-done) done_row="" ;;
    --done)
      [[ $# -ge 2 ]] || usage
      done_row="$2"
      shift
      ;;
    *) usage ;;
  esac
  shift
done
[[ $# -gt 0 ]] || usage

failed=0
for arg in "$@"; do
  file="${arg%:*}"
  budget="${arg##*:}"
  [[ "$arg" == *:* && "$budget" =~ ^[1-9][0-9]*$ ]] || usage
  if [[ ! -f "$file" ]]; then
    echo "missing  $file"
    failed=1
    continue
  fi
  size=$((($(wc -c <"$file") + 1023) / 1024))
  if ((size > budget)); then
    echo "over     $file is $size KB, budget $budget KB"
    failed=1
  else
    echo "ok       $file is $size KB, budget $budget KB"
  fi
  [[ -n "$done_row" ]] || continue
  # Strip only properly matched CommonMark fenced code blocks (preserving line numbers).
  # An unclosed fence falls back to checking its lines so a stray fence line cannot hide done rows.
  stripped="$(awk '
    BEGIN { fc = ""; fl = 0; nbuf = 0 }
    {
      line = $0
      sub(/\r$/, "", line)
      if (fc != "") {
        s = line
        gsub(/^[[:space:]]+|[[:space:]]+$/, "", s)
        if (length(s) >= fl && s ~ ("^" fc "+$")) {
          for (i = 1; i <= nbuf; i++) print ""
          print ""
          fc = ""; fl = 0; nbuf = 0
        } else {
          buf[++nbuf] = line
        }
        next
      }
      if (match(line, /^[[:space:]]*(```+|~~~+)/)) {
        m = substr(line, RSTART, RLENGTH)
        sub(/^[[:space:]]+/, "", m)
        ch = substr(m, 1, 1)
        info = substr(line, RSTART + RLENGTH)
        if (ch == "`" && index(info, "`") > 0) {
          print line
          next
        }
        fc = ch; fl = length(m)
        nbuf = 1; buf[1] = line
        next
      }
      print line
    }
    END {
      for (i = 1; i <= nbuf; i++) print buf[i]
    }
  ' "$file")"
  rc=0
  matches="$(printf '%s\n' "$stripped" | grep -nE -- "$done_row")" || rc=$?
  if ((rc == 2)); then
    echo "error    invalid --done regex: $done_row" >&2
    exit 2
  elif ((rc == 0)); then
    found="$(printf '%s\n' "$matches" | wc -l | tr -d ' ')"
    first="${matches%%:*}"
    echo "done     $file has finished rows: $found, the first on line $first"
    failed=1
  fi
done
exit "$failed"
