#!/usr/bin/env bash
# Fail when a skill, agent, or script leaks vendor-specific model or harness names
# outside the adapter layer, or has invalid cross-harness frontmatter.
# Usage: harness-lint.sh [path...]     (default: account-skills desk shared third-party-skills install.sh)
#
# Rules enforced on every .md and .sh file under the target paths:
#   - Exempt adapter/schema files: shared/harnesses.sh, desk/skills/rigor/references/harness.md,
#     account-skills/analyze-workflow/SKILL.md (documents local JSONL transcript schemas),
#     and install.sh / third-party-skills/sync.sh (install into harness folders).
#   - Everywhere else:
#       * No vendor model names (opus, sonnet, haiku, fable, gpt-4/5, o1/o3, gemini-2/3).
#       * No vendor-specific tool, slash command, or env names (Agent tool, Skill tool,
#         TodoWrite, ToolSearch, subagent_type, isolation: worktree, mcp__ccd_session,
#         /reload-plugins, /simplify, ${CLAUDE_, $ARGUMENTS, claude-code-guide, claude plugin eval).
#       * No hardcoded harness folders (~/.claude, .claude/, ~/.codex, .codex/) in skill prose.
#       * No bare CLAUDE.md without AGENTS.md in the same paragraph.
#       * No stale "session's scratchpad" / ".audit/" scratch paths (use .scratch/<task>/).
#   - In every SKILL.md:
#       * Valid frontmatter: name matches folder name, non-empty description, allowed keys only.
#       * Manual-only skills (disable-model-invocation: true) must state in description to
#         run only when asked for by name (for harnesses that ignore that frontmatter key).
set -euo pipefail
shopt -s inherit_errexit 2>/dev/null || true
root="$(cd "$(dirname "$0")/.." && pwd -P)"
cd "$root"

# Files whose job IS mapping, protecting, or parsing specific harness paths/schemas:
exempt=" shared/harnesses.sh shared/hub-merge-gate.sh shared/cross-review/setup.sh desk/skills/rigor/references/harness.md account-skills/analyze-workflow/SKILL.md install.sh third-party-skills/sync.sh "
keys=" name description argument-hint disable-model-invocation effort paths license metadata allowed-tools compatibility "

[[ $# -gt 0 ]] || set -- account-skills desk shared third-party-skills install.sh
failed=0

body() {
  awk -v file="$1" -v exempt="$2" '
    BEGIN {
      n = split("mcp__ccd_session|claude -w|claude -p|claude --bg|/reload-plugins|/simplify|subagent_type|TodoWrite|ToolSearch|Agent tool|Skill tool|${CLAUDE_|~/.claude|.claude/|isolation: \"worktree\"|isolation: worktree|claude-code-guide|claude plugin eval|xhigh", lit, "|")
      model = "(^|[^A-Za-z0-9_-])(opus|sonnet|haiku|fable|gpt-4[a-z0-9.-]*|gpt-5[a-z0-9.-]*|gemini-2[a-z0-9.-]*|gemini-3[a-z0-9.-]*)([^A-Za-z0-9_-]|$)"
    }
    function report(line, what) { printf "%s:%d: %s\n", file, line, what; bad = 1 }
    function flush(   i, j, has_agents) {
      has_agents = index(para, "AGENTS.md") > 0
      for (j = 1; j <= count; j++) {
        if (index(text[j], "$ARGUMENTS")) report(num[j], "$ARGUMENTS: say in prose what may follow the skill name")
        if (exempt) continue
        if (!has_agents && index(text[j], "CLAUDE.md")) report(num[j], "CLAUDE.md without AGENTS.md in the paragraph")
        for (i = 1; i <= n; i++) {
          if (index(text[j], lit[i])) report(num[j], "vendor-specific reference \"" lit[i] "\" (move to harness.md or use agnostic wording)")
        }
        if (match(text[j], model)) {
          # Ignore inside URLs
          if (index(text[j], "http://") == 0 && index(text[j], "https://") == 0) {
            report(num[j], "vendor model name \"" substr(text[j], RSTART, RLENGTH) "\" (use capability tier: strong, independent strong, fast, cheap)")
          }
        }
        if (file != "shared/working-rules.md" && (index(text[j], "scratchpad") || index(text[j], ".audit/"))) {
          report(num[j], "stale scratch path (use .scratch/<task>/ per shared/working-rules.md)")
        }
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
    [[ -n "$key" ]] || continue
    [[ "$keys" == *" $key "* ]] || { echo "$file: frontmatter key \"$key\" is not portable"; bad=1; }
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

((failed)) || echo "ok       all skills, agents, and scripts are model- and harness-agnostic: $*"
exit "$failed"
