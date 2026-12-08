# Third-party skills

Skills written by other people, installed unchanged into the skill folder of every agent
harness on this machine (Claude Code, Antigravity). This folder holds no skill text:
[sources.tsv](sources.tsv) names each skill, its repository, its path there and the commit
it is pinned to, and [sync.sh](sync.sh) keeps the installed copies equal to those commits.

| Skill | From | What it does |
|---|---|---|
| `grill-me` | [mattpocock/skills](https://github.com/mattpocock/skills) | Manual entry point that hands off to `grilling`. |
| `grilling` | mattpocock/skills | Questions you about a plan or design in numbered rounds, each with a recommended answer. |
| `writing-for-agents` | mattpocock/skills | Rules for writing skills and agent instruction files (`AGENTS.md`, `CLAUDE.md`). |

`grill-me` holds one line, which loads `grilling`, so keep the two pinned together.

## Use

```sh
cd third-party-skills
./sync.sh --check                  # is each installed copy the pinned commit (and no stale pins)?
./sync.sh --install                # install every skill at its pinned commit
./sync.sh --prune                  # remove skills sync.sh previously installed that left sources.tsv
./sync.sh --diff                   # fetch, then list what changed upstream since each pin
./sync.sh --diff grill-me          # the full upstream diff for one skill
./sync.sh --accept grill-me        # move that pin to the fetched commit and install it
./sync.sh --to antigravity --check # one harness, or a folder; repeat --to for more
```

Without `--to`, the script works on `$SKILLS_DEST` when it is set, else on every harness
whose home folder exists; [harnesses.sh](../shared/harnesses.sh) holds the folders.

`--check` exits 1 when a copy is missing, differs, or was previously installed by
`sync.sh` and later removed from `sources.tsv`. Run `--prune` after removing rows from
`sources.tsv` to uninstall stale marker-tagged copies on existing machines (unmarked
directories are never touched). `--accept` with no name accepts every
changed skill whose upstream tip matches what the last `--diff` showed (or pass
`<skill>@<40-char-sha>` to accept an explicit commit). It never fetches, refuses upstream
folders that contain symlinks, and leaves existing folders it did not install alone unless
`--force` is passed. Commit `sources.tsv` after an accept.

Cloud sessions and project threads read the copies committed in the repository's
`.claude/skills/` (see the [README](../README.md#harnesses)). That folder mirrors every
row of `sources.tsv`, because `--install` copies every row. After an accept, refresh the
copies and commit them with `sources.tsv`; `./scripts/check.sh` fails until you do:

```sh
cd third-party-skills
./sync.sh --to ../.claude/skills --install
```

A skill is text an agent follows with your permissions. Read the diff before you accept it.

## Where the repositories come from

Set `SKILL_CLONES` to a folder that already holds clones named after each repository, and
the script reads those. Without it, the script clones each repository once into
`~/.cache/third-party-skills/`.

## Add a skill

Add one line to `sources.tsv`, tab-separated: the skill's name, the repository URL, the
skill folder's path in that repository, and the full commit hash you reviewed. Then run
`./sync.sh --install` and `./sync.sh --to ../.claude/skills --install`, and commit the copy
so cloud sessions get it too. Every row lands there, so pin only skills that work from the
conversation and the checkout alone.
