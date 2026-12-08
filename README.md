# project-harness

How the operator (the person the agents work for) works with coding agents, written down
once so every agent in every project follows it. The repository holds skills, which are
prompts for the agent, of three kinds, plus the scripts those skills run:

- **Conventions** set the way of working: document structure, the pull request workflow,
  and how work starts and comes back to the operator (`shared/working-rules.md`,
  `/kickoff`, `/decisions`).
- **Commands** are prompts run often or every once in a while (`/refactor`,
  `/desk:code-cleanup`, `/desk:blast-radius`).
- **Learning** skills help the operator study code and ideas (`/desk:how` and its teach
  mode, `/desk:why`, `/desk:recall`).

It is built for the operator's own projects and supports the harnesses they work in,
Claude Code and Antigravity. It is public and anyone may use it, but nothing is added only
for other users. Anything that runs on its own, keeps state or is deployed belongs in its
own repository; cross-review is moving out ([plan.md](plan.md)). The full objective, and
the rules for when a skill stays or goes, are in [AGENTS.md](AGENTS.md#objective).

`desk` is a Claude Code plugin; the same skills, and the account skills beside them, also
install into other harnesses ([Harnesses](#harnesses)).

Until v0.2.0, this repository also held a harness for running several sessions in
parallel: mods, hooks, git rules and workspace templates. That is gone. The
[CHANGELOG](CHANGELOG.md) says what was removed, and git history keeps it.

## Install

In Claude Code, add this repository as a plugin marketplace, then install the plugin for your user, so
every project gets it:

```sh
claude plugin marketplace add David-Xilo/project-harness
claude plugin install desk@project-harness --scope user
```

To run the skills from a local checkout instead, pass its path to `marketplace add`.

Restart any open session, then type `/desk:` to list the skills.

For any other harness, see [Harnesses](#harnesses).

## The skills

| Skill | Use it to |
|---|---|
| `/desk:rigor` | Run non-trivial work through a playbook (bug fix, feature, perf, refactoring, and more), verified on the real thing |
| `/desk:how`, `/desk:why` | Understand code before you change it, and the reasons behind it; ask `/desk:how` to teach you for a plain, layered explanation |
| `/desk:recall` | Pick up your recent work on a topic from your past chats, or (`/desk:recall this chat`) catch up on what changed here while you were away |
| `/desk:sharpen` | Restate the goal in your own words and frame the task before you start it |
| `/desk:principles` | Load the engineering rules before a design choice or before calling work done |
| `/desk:architect`, `/desk:arena` | Design a change from competing sketches on two models, and pick or merge the best |
| `/desk:figure-it-out` | Plan an auditable run when no narrower skill fits, such as a large migration you review after stepping away |
| `/desk:swarm` | Fan out parallel workers for coverage, races or exploration, and get one report back |
| `/desk:blast-radius` | Find what a change could break outside its diff |
| `/desk:cross-review` | Run a read-only single-pass defect review of a pull request or branch diff against repo rules, callers, and tests |
| `/desk:address-review` | Run a single-pass author remediation on posted pull-request review findings, verify repo checks, and prepare thread replies |
| `/desk:interrogate` | Review a diff from subagents on other models |
| `/desk:code-cleanup` | Run a maintenance pass: comments, dead code, duplication, tests and a verdict on the design |
| `/desk:show-me-your-work` | Keep a log of each decision and its evidence during a long run, and check it at the end |
| `/desk:reflect` | Turn what went wrong in a chat into fixes for the project's skills and its `AGENTS.md` or `CLAUDE.md`; `/desk:reflect correct` makes a mistake agents keep repeating impossible (architecture, types, a lint, then a test) |
| `/desk:create-verification-skill`, `/desk:maintain-verification-skill` | Give the project a skill that drives the real app to verify a change, and keep it true |
| `/desk:benchmark-checklist` | Vet a performance measurement before you report or act on it |
| `/desk:typescript-best-practices` | Write TypeScript with types that make bad states impossible |
| `/desk:no-comments` | Strip comments that restate the code, with the `desk:comment-sicko` agent |
| `/desk:technical-writing`, `/desk:unslop` | Write docs, commit messages and PR bodies |

Not sure which skill fits? Ask `/desk:rigor help`.

Half the skills are manual-only (`disable-model-invocation: true`): they cost nothing until
you type them. A harness that ignores that key lists them like any other skill, so each
one's description ends by saying it runs only when asked for by name. `rigor`, `architect`,
`sharpen`, `benchmark-checklist`, `how`, `blast-radius`, `principles`, `show-me-your-work`,
`no-comments`, `unslop` and `typescript-best-practices` also load on their own when the
agent decides a task warrants them (and compose into other skills where framing or
verification needs them).

`kickoff`, `decisions`, `refactor`, `analyze-workflow` and `handoff` are account skills, not plugin
skills, and each runs as `/<name>`. Their source is in [account-skills/](account-skills/):
one `SKILL.md` per skill, no scripts and no reference files, installed into every harness
on the machine by `./install.sh`. They are skills in your home folder, not skills saved
to a claude.ai account, so a session sees them only if it started after the install, and
in the Claude desktop app they show up in Code sessions; Cowork lists only the skills saved
to the account. None of them is manual-only: in a claude.ai project thread the operator's
`/kickoff` reaches the agent as a message, and only the agent can load the skill, so each
description says instead that it runs only when the operator asks for it by name. Each
runs from a project's root folder and reads that project's `AGENTS.md` to learn where its plan, its items
waiting on the operator (the person the session works for), its decision log, its check
and its git rules live; it names no project and keeps no files between runs.

Skills from other authors are installed unchanged and pinned to a reviewed commit.
[third-party-skills/](third-party-skills/) lists them, and
`third-party-skills/sync.sh` checks the installed copies, shows what changed upstream and
installs an update once you accept it.

## Harnesses

Every skill is model- and harness-agnostic: skill prose names capability tiers (`strong`,
`independent strong`, `fast`, `cheap`), effort levels, and generic jobs rather than vendor
model names or harness-specific tools. [harness.md](desk/skills/rigor/references/harness.md)
maps those roles to each harness in one place.

| Harness | Account and third-party skills | desk skills | How `/kickoff` starts work |
|---|---|---|---|
| Claude Code, CLI and desktop app | `./install.sh`, `third-party-skills/sync.sh --install` | the plugin, as above | desktop sessions; in the CLI, subagents in worktrees |
| Codex | the same two commands | `./install.sh --to codex desk` | subagents in worktrees |
| Antigravity | the same two commands | `./install.sh --to antigravity desk` | subagents in worktrees |
| Gemini CLI | the same two commands | `./install.sh --to gemini desk` | subagents in worktrees, else printed briefs |
| Another harness | add `--to <its skill folder>`, or `--to agents` for `~/.agents/skills` | `./install.sh --to <folder> desk` | printed briefs to start by hand |

```sh
./install.sh                 # the account skills, into every harness found on this machine
./install.sh --check         # is each installed copy equal to this checkout?
./install.sh --link          # symlink to this checkout instead of copying
./install.sh --to codex desk # the desk skills, into one harness
```

- With no `--to`, both scripts install into every harness whose home folder exists;
  [harnesses.sh](shared/harnesses.sh) holds the folders.
- `install.sh` replaces only a skill it installed. A folder of the same name that it did
  not install stays, and the run exits 1; `--force` replaces it. Skills installed by the
  old `account-skills/build.sh` need `--force` once.
- Codex does not list a skill folder that is a symlink, so `--link` gives it copies.
  Codex and Gemini CLI also read `~/.agents/skills`: install there or into their own
  folder, never both.
- Outside Claude Code the desk skills load under their bare names (`how`, not
  `desk:how`), and a step that asks for a model on another tier runs on the models that
  harness has.
- Cloud sessions and claude.ai project threads see none of the skills installed on your
  machine. They load the skills saved to your claude.ai account and the skills committed
  under each checked-out repository's `.claude/skills/`. This repository commits every
  desk and account skill there as a symlink to its folder, under its bare name (`/how`,
  not `/desk:how`), plus the third-party skills as copies that `sync.sh --to
  ../.claude/skills --install` writes at their pins. `scripts/validate_repo.py` fails when
  a desk or account skill has no link, a link points anywhere else, or a copy falls behind
  its pin; it prints the `ln -s` line to run. What a cloud thread can use:
  - Skills Claude loads on its own, or when you name them, work in any thread of a
    project that includes this repository.
  - Manual-only skills (`disable-model-invocation`, such as `/why`, `/swarm` or
    `/grill-me`) do not: a project thread receives your `/name` as a message, and Claude
    may not load a manual-only skill itself. They run where `/name` reaches Claude Code
    directly: on your machine, or in a cloud session outside a project. `/grill-me` still
    works in a thread through `grilling`.
  - Skills that read a project's files reach only the repositories in that project, and
    nothing on your machine: `/kickoff` and `/refactor` run on this repository but not on
    a project that lives only on your machine, `/decisions` finds no `.operator/` scripts
    (they are gitignored), and `/analyze-workflow` sees only the thread's own transcript.

  In a local session started in this checkout, each desk skill shows twice, as `/how` and
  `/desk:how`.
- What was checked: `claude plugin validate` passes on the marketplace and `desk`, Gemini
  CLI (`0.70.0`) discovers both copied and symlinked skills (`gemini skills list --all`),
  and Codex lists every skill `install.sh` copies (`codex debug prompt-input`). Antigravity
  reads `~/.gemini/config/skills/`.

## More

- [shared/working-rules.md](shared/working-rules.md): the author's rules for every
  project on one machine; [shared/doc-budget.sh](shared/doc-budget.sh), a check that
  fails when a plan file is over its size budget or still holds finished rows;
  [shared/worktree-clean.sh](shared/worktree-clean.sh), a read-only audit and safe
  cleanup script for merged git worktrees (never forces removal of dirty or unmerged
  work); and [shared/hub-merge-gate.sh](shared/hub-merge-gate.sh), a deterministic
  pre-merge gate for `/kickoff` that blocks drafts, oversized diffs, missing base
  ancestry, and PRs touching protected control or check files.
- [shared/harness-lint.sh](shared/harness-lint.sh): enforces model- and harness-agnostic
  skills (no vendor model or tool names outside the adapter layer, no `$ARGUMENTS`, valid
  portable frontmatter, and manual-only disclosure in descriptions).
- [shared/cross-review/](shared/cross-review/): cross-model pull request reviews (Claude ↔
  Gemini, one round per ready PR, read-only sandboxed execution, diff-line inline comments,
  stop labels preventing push loops, and safe thread resolution) — either as a deployable
  zero-repo-footprint watcher ([watch.py](shared/cross-review/watch.py) with systemd and
  Docker deploy templates) or as a per-repo GitHub Actions workflow (`setup.sh <repo>`).
- [shared/bootstrap-project.sh](shared/bootstrap-project.sh) and
  [shared/project-bootstrap.example.sh](shared/project-bootstrap.example.sh): general
  per-project installer/checker (`--local-only` installs into gitignored `.harness/` via
  `.git/info/exclude` with zero tracked files, alongside gitignored `.operator/` and
  `.scratch/`; default mode installs guard scripts and GitHub Actions workflow). Copy the
  example into the gitignored `local/` directory to keep machine-local per-project scripts
  out of git.
- [scripts/check.sh](scripts/check.sh) and [evals/](evals/): the repository's zero-network
  verification gate (syntax, lint, structural validator, 14 unit/adversarial tests,
  deterministic security red-team, plugin manifest validation, and `gitleaks`), plus the
  multi-harness trigger-routing and paired A/B coding ablation runner (`evals/run.py`).

- [CHANGELOG.md](CHANGELOG.md), [CONTRIBUTING.md](CONTRIBUTING.md),
  [SECURITY.md](SECURITY.md), [LICENSE](LICENSE) (MIT).
- Many skills are adapted from
  [pstack](https://github.com/cursor/plugins/tree/main/pstack) (MIT,
  [its license](desk/skills/LICENSE-pstack)).
