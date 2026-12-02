# Contributing

Issues and pull requests are welcome. For a large change, open an issue first.

- Branch from `development` and open the pull request against it. `main` only moves at a
  release.
- A skill lives in `desk/skills/<name>/SKILL.md`, with its frontmatter `name` and a
  `description` that says when to use it. Detail goes in `references/` beside it.
- Write skills to be model- and harness-agnostic: name jobs and capability tiers
  (`strong`, `independent strong`, `fast`, `cheap`) instead of vendor model names or
  harness-specific tools. Keep harness mappings in
  `desk/skills/rigor/references/harness.md` and `shared/harnesses.sh`. Say in prose what
  the operator may write after the skill's name (never `$ARGUMENTS`).
- Run the repository check before you open a pull request, and include its output:
  `./scripts/check.sh`.
- Check a changed skill in a real session too: in Claude Code run `/reload-plugins`, then
  use the skill once on real material.
- Commit subjects read `<area>: <what changed>`, in short plain sentences.

By contributing, you agree that your contribution is licensed under the
[MIT License](LICENSE).
