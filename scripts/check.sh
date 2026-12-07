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
done < <(find . -maxdepth 5 -type f \( -name '*.sh' -o -path './shared/cross-review/bin/*' \) ! -path './.git/*' ! -path './.scratch/*' ! -path './.operator/*' ! -path '*/.lake/*' | sort)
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

echo "==> Cross-review script & template parity"
cmp -s shared/cross-review/crossreview.py scripts/crossreview.py || {
  echo "FAIL     scripts/crossreview.py differs from shared/cross-review/crossreview.py" >&2
  exit 1
}
echo "ok       scripts/crossreview.py matches shared/cross-review/crossreview.py"
tmp_setup="$(mktemp -d)"
trap 'rm -rf "$tmp_setup"' EXIT
bash shared/cross-review/setup.sh "$tmp_setup" >/dev/null
bash shared/cross-review/setup.sh "$tmp_setup" --check >/dev/null
rm -rf "$tmp_setup"
trap - EXIT
echo "ok       shared/cross-review/setup.sh render and --check pass"

echo "==> Lean 4 formal specification audit"
if grep -rnE '\b(sorry|admit|axiom)\b' shared/cross-review/lean --include='*.lean' --exclude-dir=.lake; then
  echo "FAIL     unproven escape token (sorry/admit/axiom) found in shared/cross-review/lean" >&2
  exit 1
fi
echo "ok       Lean 4 sources free of sorry/admit/axiom"

tc_raw="$(tr -d '[:space:]' < shared/cross-review/lean/lean-toolchain)"
tc_dir_name="$(printf '%s' "$tc_raw" | sed 's|/|--|g; s|:|---|g')"
lake_direct="${ELAN_HOME:-$HOME/.elan}/toolchains/$tc_dir_name/bin/lake"
if [[ -x "$lake_direct" ]]; then
  echo "==> Lean 4 machine-checked proofs & vector parity"
  tc_bin_dir="$(dirname "$lake_direct")"
  PATH="$tc_bin_dir:$PATH" "$lake_direct" -d shared/cross-review/lean build
  tmp_vec="$(mktemp)"
  trap 'rm -f "$tmp_vec"' EXIT
  PATH="$tc_bin_dir:$PATH" "$lake_direct" -d shared/cross-review/lean exe export-vectors "$tmp_vec"
  if ! cmp -s "$tmp_vec" shared/cross-review/lean/spec-vectors.json; then
    echo "FAIL     shared/cross-review/lean/spec-vectors.json is out of sync with ExportVectors.lean" >&2
    rm -f "$tmp_vec"
    exit 1
  fi
  rm -f "$tmp_vec"
  trap - EXIT
  echo "ok       Lean 4 proofs verified and spec-vectors.json matches byte-for-byte"
elif [[ "${CI:-}" == "true" && "$(uname -s)" == "Linux" ]]; then
  echo "FAIL     pinned Lean toolchain ($tc_raw) missing in Linux CI at $lake_direct" >&2
  exit 1
else
  echo "skip     pinned Lean toolchain ($tc_raw) not installed locally (enforced in Linux CI)"
fi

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
