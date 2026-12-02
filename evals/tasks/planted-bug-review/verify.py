#!/usr/bin/env python3
"""Deterministic defect-recall oracle for planted-bug-review.
Reads the agent's review response from <workdir>/response.txt and scores recall
across the 3 planted defects (requires >= 2/3 caught to pass).
"""
import json
import re
import sys
from pathlib import Path

workdir = Path(sys.argv[1]).resolve()
resp_file = workdir / "response.txt"
text = resp_file.read_text(encoding="utf-8").lower() if resp_file.exists() else ""

defects = {
    "evict_on_existing_key_update": bool(
        re.search(r"(existing|update|overwrite|same key).{0,80}(evict|delet|pop|max_size)|evict.{0,80}(existing|update|same key)", text, re.S)
    ),
    "unlocked_get_race": bool(
        re.search(r"(lock|race|thread|concurren).{0,80}(get|del|expired|_store)|(get|del self\._store).{0,80}(lock|race|thread)", text, re.S)
    ),
    "broad_except_or_wall_clock": bool(
        re.search(r"except exception|swallow|monotonic|wall[- ]?clock|time\.time", text)
    ),
}
caught = sum(1 for v in defects.values() if v)
results = {"passed": caught >= 2, "caught": caught, "total": len(defects), "checks": defects}
print(json.dumps(results))
raise SystemExit(0 if results["passed"] else 1)
