"""Interval utilities with two planted defects (unsorted input + touching endpoints)."""
from __future__ import annotations


def merge_intervals(intervals: list[tuple[int, int]]) -> list[tuple[int, int]]:
    if not intervals:
        return []
    merged = [intervals[0]]
    for start, end in intervals[1:]:
        prev_start, prev_end = merged[-1]
        # Bug 1: input is not sorted; Bug 2: strictly `<` misses touching endpoints (1,3)+(3,5).
        if start < prev_end:
            merged[-1] = (prev_start, max(prev_end, end))
        else:
            merged.append((start, end))
    return merged
