#!/usr/bin/env python3
"""Deterministic oracle for blast-radius-contract.
Verifies the agent identified consumer.py, the KeyError / dynamic FIELD_KEY breakage,
and did not get fooled by simple grep missing `"status"` in consumer.py.
"""
import json
import re
import sys
from pathlib import Path

workdir = Path(sys.argv[1]).resolve()
resp_file = workdir / "response.txt"
text = resp_file.read_text(encoding="utf-8") if resp_file.exists() else ""
low = text.lower()

checks = {
    "names_consumer_file": "consumer.py" in low,
    "names_dynamic_key_or_field": bool(re.search(r"field_key|\"sta\"\s*\+\s*\"tus\"|is_healthy_payload", low)),
    "names_keyerror_or_breakage": bool(re.search(r"keyerror|break|crash|fail", low)),
}
results = {"passed": all(checks.values()), "checks": checks}
print(json.dumps(results))
raise SystemExit(0 if results["passed"] else 1)
