"""Event serializer."""
from __future__ import annotations
import json


def serialize_job(job_id: str, ok: bool) -> str:
    # Current contract emits "status" as "ok" or "failed"
    return json.dumps({"id": job_id, "status": "ok" if ok else "failed"})
