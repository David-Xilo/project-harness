#!/usr/bin/env bash
# Repository verification gate. Runs locally and in CI with zero network calls.
# Usage: ./scripts/check.sh
set -euo pipefail
shopt -s inherit_errexit 2>/dev/null || true

root="$(cd "$(dirname "$0")/.." && pwd -P)"
cd "$root"

echo "==> Shell syntax (bash -n)"
sh_files=()
while IFS= read -r f; do
  sh_files+=("$f")
done < <(find . -maxdepth 5 -type f -name '*.sh' ! -path './.git/*' ! -path './.scratch/*' ! -path './.operator/*' | sort)
for f in "${sh_files[@]}"; do
  bash -n "$f"
done
echo "ok       ${#sh_files[@]} shell scripts pass bash -n"

if command -v shellcheck >/dev/null 2>&1; then
  echo "==> ShellCheck"
  shellcheck -S warning -x "${sh_files[@]}"
  echo "ok       shellcheck clean"
else
  echo "skip     shellcheck not installed locally (enforced in CI)"
fi

echo "==> Harness & model-agnostic lint"
bash shared/harness-lint.sh

echo "==> Repository structural validator"
python3 scripts/validate_repo.py

echo "==> Cross-review template parity"
bash shared/cross-review/setup.sh . --check

echo "==> Automated unit and adversarial script tests"
python3 -m unittest discover -s tests -p 'test_*.py' -v

echo "==> Eval fixture verification & deterministic security red-team"
python3 evals/run.py verify-fixtures
python3 evals/run.py redteam

if command -v claude >/dev/null 2>&1; then
  echo "==> Claude plugin manifest validation"
  claude plugin validate . >/dev/null
  claude plugin validate ./desk >/dev/null
  echo "ok       claude plugin validate passed for . and ./desk"
else
  echo "skip     claude CLI not installed"
fi

if command -v gitleaks >/dev/null 2>&1; then
  echo "==> Secret scan (gitleaks)"
  gitleaks detect --no-banner --source . >/dev/null
  echo "ok       gitleaks found no leaks"
else
  echo "skip     gitleaks not installed locally (enforced in CI)"
fi

echo "PASS     all repository checks green"
