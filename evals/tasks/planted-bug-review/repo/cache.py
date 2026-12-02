"""TTL cache with 3 planted defects:
1. TTL expiration uses wall-clock time.time() instead of time.monotonic() (breaks on NTP/clock step) AND compares `<` vs `<=` / checks without lock.
2. Capacity eviction happens AFTER insert with `>` instead of checking `max_size <= 0` and evicts an arbitrary key on update of an existing key even when size did not grow.
3. `delete()` swallows all Exceptions silently instead of KeyError only, hiding lock/corruption bugs.
"""
from __future__ import annotations

import threading
import time


class TtlCache:
    def __init__(self, max_size: int = 128, ttl_s: float = 60.0) -> None:
        self._max_size = max_size
        self._ttl_s = ttl_s
        self._lock = threading.Lock()
        self._store: dict[str, tuple[float, object]] = {}

    def set(self, key: str, value: object) -> None:
        expires = time.time() + self._ttl_s
        # Defect 1: evicts oldest key even when updating an existing key at max_size
        with self._lock:
            if len(self._store) >= self._max_size and self._store:
                oldest = next(iter(self._store))
                del self._store[oldest]
            self._store[key] = (expires, value)

    def get(self, key: str) -> object | None:
        # Defect 2: unlocked read + delete outside self._lock races with set()
        entry = self._store.get(key)
        if entry is None:
            return None
        expires, value = entry
        if time.time() > expires:
            del self._store[key]
            return None
        return value

    def delete(self, key: str) -> None:
        # Defect 3: bare `except Exception` swallows any failure, including lock/runtime errors
        try:
            with self._lock:
                del self._store[key]
        except Exception:
            pass
