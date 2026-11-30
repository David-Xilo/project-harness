#!/usr/bin/env bash
# Fail when a skill or script leans on one agent harness without saying so.
# Usage: harness-lint.sh [path...]     (default: this repository's skills, agents and scripts)
#
# In every .md and .sh file under the paths:
#   - a Claude Code tool, command, model or folder name needs "Claude Code" in the same
#     paragraph (a fenced block counts as part of the paragraph above it);
#   - CLAUDE.md needs AGENTS.md or "Claude Code" in the same paragraph;
#   - $ARGUMENTS is never allowed: say in prose what the operator may write after the name.
# In every SKILL.md: the frontmatter has a name equal to its folder and a description, only
# keys a harness either reads or ignores, and a manual-only skill says so in its description,
# because a harness that ignores disable-model-invocation reads nothing else before loading it.
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd -P)"
cd "$root"

# Files whose subject is one harness: the maps, and the skill that reads Claude Code's transcripts.
exempt=" shared/harnesses.sh desk/skills/rigor/references/harness.md account-skills/analyze-workflow/SKILL.md "
keys=" name description argument-hint disable-model-invocation effort paths license metadata allowed-tools compatibility "

[[ $# -gt 0 ]] || set -- account-skills desk shared third-party-skills install.sh
failed=0

body() {
  awk -v file="$1" -v exempt="$2" '
    BEGIN {
      n = split("mcp__|claude -w|claude -p|claude --bg|/code-review|/security-review|/simplify|/reload-plugins|subagent_type|TodoWrite|ToolSearch|Agent tool|Skill tool|${CLAUDE_|.claude/|isolation: ", lit, "|")
      model = "[`\"](opus|sonnet|haiku|fable)[`\"]"
      branch = "(^|[ `\"(])claude/[a-z<]"
    }
    function report(line, what) { printf "%s:%d: %s\n", file, line, what; bad = 1 }
    function flush(   i, j, guarded, both) {
      guarded = index(para, "Claude Code") > 0
      both = guarded || index(para, "AGENTS.md") > 0
      for (j = 1; j <= count; j++) {
        if (index(text[j], "$ARGUMENTS")) report(num[j], "$ARGUMENTS: say in prose what may follow the skill name")
        if (exempt) continue
        if (!both && index(text[j], "CLAUDE.md")) report(num[j], "CLAUDE.md without AGENTS.md in the paragraph")
        if (guarded) continue
        for (i = 1; i <= n; i++)
          if (index(text[j], lit[i])) report(num[j], "\"" lit[i] "\" without \"Claude Code\" in the paragraph")
        if (match(text[j], model)) report(num[j], "model " substr(text[j], RSTART, RLENGTH) " without \"Claude Code\" in the paragraph")
        if (match(text[j], branch)) report(num[j], "claude/ branch prefix without \"Claude Code\" in the paragraph")
      }
      para = ""; count = 0
    }
    {
      fence = ($0 ~ /^[[:space:]]*```/)
      if (pending && !fence) flush()
      pending = 0
      if (fence) infence = !infence
      if ($0 ~ /^[[:space:]]*$/ && !infence) { pending = 1; next }
      para = para "\n" $0; text[++count] = $0; num[count] = NR
    }
    END { flush(); exit bad }
  ' "$1"
}

frontmatter() {
  local file="$1" folder head key desc
  folder="$(basename "$(dirname "$file")")"
  if [[ "$(head -n 1 "$file")" != --- ]]; then
    echo "$file:1: no frontmatter"
    return 1
  fi
  head="$(awk 'NR > 1 && /^---$/ { exit } NR > 1' "$file")"
  local bad=0
  while IFS= read -r key; do
    [[ "$keys" == *" $key "* ]] || { echo "$file: frontmatter key \"$key\" is not one every harness reads or ignores"; bad=1; }
  done < <(grep -oE '^[A-Za-z_-]+:' <<<"$head" | tr -d :)
  grep -qxE "name: \"?$folder\"?" <<<"$head" || { echo "$file: frontmatter name is not its folder name ($folder)"; bad=1; }
  desc="$(grep -E '^description:' <<<"$head" || true)"
  [[ -n "$desc" ]] || { echo "$file: no description"; bad=1; }
  if grep -qE '^disable-model-invocation: *true' <<<"$head" && ! grep -qiE 'only when .*by name' <<<"$desc"; then
    echo "$file: manual-only, but its description does not say to run it only when asked for by name"
    bad=1
  fi
  return "$bad"
}

while IFS= read -r file; do
  [[ "$file" == shared/harness-lint.sh ]] && continue
  is_exempt=0
  [[ "$exempt" == *" $file "* ]] && is_exempt=1
  body "$file" "$is_exempt" || failed=1
  if [[ "$(basename "$file")" == SKILL.md ]]; then
    frontmatter "$file" || failed=1
  fi
done < <(find "$@" -type f \( -name '*.md' -o -name '*.sh' \) ! -name README.md ! -name 'LICENSE*' | sort)

((failed)) || echo "ok       no unguarded harness-specific names in: $*"
exit "$failed"
