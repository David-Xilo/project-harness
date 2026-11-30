# Contributing

Issues and pull requests are welcome. For a large change, open an issue first.

- Branch from `development` and open the pull request against it. `main` only moves at a
  release.
- A skill lives in `desk/skills/<name>/SKILL.md`, with its frontmatter `name` and a
  `description` that says when to use it. Detail goes in `references/` beside it.
- Write a skill for any harness: name the job, put the Claude Code tool or model in
  parentheses with the words "Claude Code", and say what a harness without it does. Say
  in prose what the operator may write after the skill's name.
- Run the check before you open the pull request, and include its output:
  `shared/harness-lint.sh`.
- Check a changed skill in a real session too: in Claude Code run `/reload-plugins`, then
  use the skill once on real material.
- Commit subjects read `<area>: <what changed>`, in short plain sentences.

By contributing, you agree that your contribution is licensed under the
[MIT License](LICENSE).
