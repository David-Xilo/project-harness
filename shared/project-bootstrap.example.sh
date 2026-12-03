#!/usr/bin/env bash
# Example per-project wrapper script.
# Copy this file into the gitignored `local/` folder (for example `local/setup-myproject.sh`),
# replace the placeholder values with your machine's real paths and repo settings, and run:
#
#   ./local/setup-myproject.sh --dry-run          # preview what will be written
#   ./local/setup-myproject.sh                    # install into the project repo
#   ./local/setup-myproject.sh --check            # check drift / completeness
#   ./local/setup-myproject.sh --create-labels --verify-github
#
# Files under `local/` are gitignored and blocked by scripts/validate_repo.py so local
# paths and private repository details are never pushed to the public repository.
set -euo pipefail

harness_root="$(cd "$(dirname "$0")/.." && pwd -P)"

export TARGET_REPO="/path/to/your-project"
export BASE_BRANCH="development"
export SCRIPTS_DIR="scripts"
export CHECK_CMD="./scripts/check.sh"
export PLAN_PATH="plan.md"
export WORKING_RULES_PATH="$harness_root/shared/working-rules.md"

export ENABLE_DOC_BUDGET=1
export ENABLE_HUB_MERGE_GATE=1
export ENABLE_CROSS_REVIEW=1

# Self-hosted runner labels for the Gemini review job (leave empty for setup.sh default).
export CROSS_REVIEW_GEMINI_RUNNER="self-hosted,cross-review"

# Optional overrides (leave empty to inherit shared/cross-review/setup.sh defaults).
export CROSS_REVIEW_CLAUDE_MODEL=""
export CROSS_REVIEW_CLAUDE_EFFORT=""
export CROSS_REVIEW_GEMINI_MODEL=""
export CROSS_REVIEW_PROMPT=""
export CROSS_REVIEW_EXTRA_RULE_FILES=""

# Optional space-separated child repos ("relpath:base_branch"); enabled with --with-submodules.
export PROJECT_SUBMODULES=""

# Maintain a 1-line CLAUDE.md -> @AGENTS.md pointer when AGENTS.md exists and CLAUDE.md does not.
export SYNC_CLAUDE_POINTER=1

exec bash "$harness_root/shared/bootstrap-project.sh" "$@"
