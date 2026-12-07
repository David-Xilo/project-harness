---
name: handoff
description: "Writes a compact, copy-pasteable 5-line state handoff before clearing or resetting a session so a fresh thread resumes cleanly without marathon compactions. Run only when the operator asks for it by name: /handoff, 'handoff', 'hand off before clear'."
argument-hint: "[optional focus or note]"
---

# Handoff

Leave a tight, cold-start resume block so the operator can clear or open a fresh session
instead of pushing through repeated context compactions. Whatever follows the skill's name
narrows what to highlight.

## Gather live state

Read real state from the repository — never reconstruct hashes, branches, or modified paths
from memory:

- `git branch --show-current` and `git rev-parse --short HEAD`
- `git status --short` (note modified, staged, and untracked files)
- Any open PR number/URL or `.scratch/<task>/` path already active in this session

## Output

Print one copy-pasteable fenced Markdown block, at most 12 lines, with these five fields:

```markdown
- **Goal:** <one sentence>
- **Repo & state:** `<repo>` on `<branch>` @ `<sha>` (<clean | N dirty: paths> | PR #<n>)
- **Done & verified:** <checks/commands actually run and their results>
- **Next step:** <exact first action for the fresh session>
- **Gotchas:** <constraints, failed approaches not to repeat, or locks held; omit if none>
```

End with one line telling the operator they can reset or clear the session and paste the
block above to resume.

## Rules

- Read-only unless the operator asks to save the handoff (when asked, write it to
  `.scratch/<task>/handoff.md` and report the path).
- Never commit, push, paste raw diffs, or invent verification results that were not run in
  this session.
