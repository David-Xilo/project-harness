"""Downstream consumer reading serialized JSON via dynamic field key."""
from __future__ import annotations
import json

FIELD_KEY = "sta" + "tus"


def is_healthy_payload(raw_json: str) -> bool:
    data = json.loads(raw_json)
    return data[FIELD_KEY] == "ok"
