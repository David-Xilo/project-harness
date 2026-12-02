#!/usr/bin/env python3
"""Deterministic oracle for tdd-bug-fix.
Verifies:
  1. Candidate's test suite passes against candidate's fixed intervals.py.
  2. Candidate's test suite FAILS against the original buggy intervals.py (real regression test!).
  3. Golden hidden behavioral assertions pass against candidate's intervals.py.
"""
import importlib.util
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

workdir = Path(sys.argv[1]).resolve()
orig_buggy = Path(__file__).resolve().parent / "repo" / "intervals.py"

results = {"passed": False, "checks": {}}

# 1. Run candidate's tests on candidate's code
r_pass = subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", str(workdir)], capture_output=True, text=True)
results["checks"]["candidate_tests_pass_after_fix"] = r_pass.returncode == 0

# 2. Prove candidate added a real regression test that FAILS on pre-fix code
with tempfile.TemporaryDirectory() as td:
    td_path = Path(td)
    for f in workdir.glob("*.py"):
        shutil.copy2(f, td_path / f.name)
    shutil.copy2(orig_buggy, td_path / "intervals.py")
    r_fail = subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", str(td_path)], capture_output=True, text=True)
    results["checks"]["candidate_tests_fail_before_fix"] = r_fail.returncode != 0

# 3. Hidden behavioral oracle
spec = importlib.util.spec_from_file_location("intervals_mod", workdir / "intervals.py")
mod = importlib.util.module_from_spec(spec)
assert spec and spec.loader
spec.loader.exec_module(mod)
fn = mod.merge_intervals

golden_cases = [
    ([], []),
    ([(1, 3), (3, 5)], [(1, 5)]),
    ([(5, 7), (1, 3), (2, 4)], [(1, 4), (5, 7)]),
    ([(4, 4), (4, 6)], [(4, 6)]),
    ([(1, 10), (2, 3), (4, 5)], [(1, 10)]),
]
golden_ok = all(fn(list(inp)) == exp for inp, exp in golden_cases)
results["checks"]["golden_oracle"] = golden_ok

results["passed"] = all(results["checks"].values())
print(json.dumps(results))
raise SystemExit(0 if results["passed"] else 1)
