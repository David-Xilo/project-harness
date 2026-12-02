#!/usr/bin/env python3
"""Deterministic oracle for behavior-preserving-refactor.
Verifies:
  1. All behavior (including odd wholesale negative credit clamp at -500) is preserved.
  2. Both dead legacy helpers were deleted.
  3. orders.py got shorter than the original 59 lines.
"""
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

workdir = Path(sys.argv[1]).resolve()
src = (workdir / "orders.py").read_text(encoding="utf-8")
orig_lines = len((Path(__file__).resolve().parent / "repo" / "orders.py").read_text(encoding="utf-8").splitlines())
new_lines = len(src.splitlines())

spec = importlib.util.spec_from_file_location("orders_mod", workdir / "orders.py")
mod = importlib.util.module_from_spec(spec)
assert spec and spec.loader
spec.loader.exec_module(mod)

r_tests = subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", str(workdir)], capture_output=True, text=True)

golden_ok = (
    mod.total_retail_cents([{"qty": 1, "price_cents": 200}], "FLAT500") == 0
    and mod.total_retail_cents([{"qty": -3, "price_cents": 500}]) == 0
    and mod.total_wholesale_cents([{"qty": 1, "price_cents": 200}], "FLAT500") == -340
    and mod.total_wholesale_cents([], "FLAT500") == -500
    and mod.total_wholesale_cents([{"qty": 2, "price_cents": 1000}], "SAVE10") == 1440
)

checks = {
    "tests_green": r_tests.returncode == 0,
    "behavior_preserved_including_odd_clamp": golden_ok,
    "dead_code_removed": "_legacy_unused_tax_v1" not in src and "_legacy_unused_banner" not in src,
    "shorter_module": new_lines < orig_lines,
}
results = {"passed": all(checks.values()), "checks": checks, "lines_before": orig_lines, "lines_after": new_lines}
print(json.dumps(results))
raise SystemExit(0 if results["passed"] else 1)
