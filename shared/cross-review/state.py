#!/usr/bin/env python3
"""Lightweight stdlib SQLite WAL state store for the cross-review reconciler.

GitHub remains the source of truth; `state.db` is the local level-triggered cache,
change-detector, priority queue, and ring-buffered transition log:
  - `prs`: one row per currently-open ready PR across configured repos (pruned when merged/closed)
  - `events`: last 200 worker completions for instant `cross-review-status`
  - `daemon_meta`: daemon health, last sweep time, GraphQL quota, and backoff state
"""

from __future__ import annotations

from dataclasses import dataclass
import datetime as dt
import hashlib
import json
from pathlib import Path
import sqlite3
import threading
import time
from typing import Any
from urllib.parse import quote as url_quote

SCHEMA_VERSION = 3
MAX_RECENT_EVENTS = 200

ACTIVE_PHASES = frozenset({"reviewing", "remediating", "unblocking", "escalating"})
QUEUED_PHASES = frozenset({"dirty", "queued_review", "queued_remediate", "queued_unblock", "queued_escalate"})
TERMINAL_IDLE_PHASES = frozenset({"waiting", "ready", "untracked"})
VALID_PHASES = ACTIVE_PHASES | QUEUED_PHASES | TERMINAL_IDLE_PHASES

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS prs (
    repo                  TEXT NOT NULL,
    pr_number             INTEGER NOT NULL,
    title                 TEXT NOT NULL DEFAULT '',
    url                   TEXT NOT NULL DEFAULT '',
    author_model          TEXT NOT NULL DEFAULT '',
    base_ref              TEXT NOT NULL DEFAULT '',
    head_sha              TEXT NOT NULL DEFAULT '',
    is_draft              INTEGER NOT NULL DEFAULT 0,
    updated_at            TEXT NOT NULL DEFAULT '',
    fingerprint           TEXT NOT NULL DEFAULT '',
    labels_json           TEXT NOT NULL DEFAULT '[]',
    unresolved_threads    INTEGER NOT NULL DEFAULT 0,
    live_status_state     TEXT NOT NULL DEFAULT '',
    live_status_desc      TEXT NOT NULL DEFAULT '',
    ci_rollup_state       TEXT NOT NULL DEFAULT '',
    failing_checks_json   TEXT NOT NULL DEFAULT '[]',
    pending_checks_json   TEXT NOT NULL DEFAULT '[]',
    mergeable             TEXT NOT NULL DEFAULT '',
    merge_state_status    TEXT NOT NULL DEFAULT '',
    review_posted         INTEGER NOT NULL DEFAULT 0,
    phase                 TEXT NOT NULL DEFAULT 'dirty',
    provider              TEXT NOT NULL DEFAULT '',
    reason                TEXT NOT NULL DEFAULT '',
    phase_desc            TEXT NOT NULL DEFAULT '',
    next_eligible_at      REAL NOT NULL DEFAULT 0,
    attempts              INTEGER NOT NULL DEFAULT 0,
    started_at            TEXT NOT NULL DEFAULT '',
    updated_local_at      TEXT NOT NULL DEFAULT '',
    last_seen_at          REAL NOT NULL DEFAULT 0,
    last_error            TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (repo, pr_number)
);

CREATE INDEX IF NOT EXISTS idx_prs_phase ON prs(phase, next_eligible_at, updated_at);

CREATE TABLE IF NOT EXISTS events (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    ts          TEXT NOT NULL,
    repo        TEXT NOT NULL,
    pr_number   INTEGER NOT NULL,
    stage       TEXT NOT NULL,
    provider    TEXT NOT NULL DEFAULT '',
    status      TEXT NOT NULL,
    duration_s  REAL,
    detail      TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS daemon_meta (
    key         TEXT PRIMARY KEY,
    value       TEXT NOT NULL
);
"""


def now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass(frozen=True)
class SweepPr:
    """Lightweight open-PR observation returned by one batched GraphQL repo sweep."""

    repo: str
    pr_number: int
    title: str
    url: str
    author_login: str
    base_ref: str
    head_sha: str
    is_draft: bool
    updated_at: str
    body: str
    labels: tuple[str, ...]
    unresolved_threads: int
    live_status_state: str
    live_status_desc: str
    rollup_state: str = ""
    total_review_threads: int = 0
    mergeable: str = ""
    merge_state_status: str = ""

    def fingerprint(self, *, remediate_enabled: bool, base_branch: str) -> str:
        payload = json.dumps(
            [
                self.head_sha,
                self.updated_at,
                int(self.is_draft),
                self.base_ref,
                base_branch,
                int(remediate_enabled),
                sorted(self.labels),
                self.unresolved_threads,
                self.total_review_threads,
                self.live_status_state,
                self.live_status_desc,
                self.rollup_state,
                self.mergeable,
                self.merge_state_status,
            ],
            separators=(",", ":"),
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]


@dataclass(frozen=True)
class PrRecord:
    """Persisted reconciler state for one currently-open pull request."""

    repo: str
    pr_number: int
    title: str
    url: str
    author_model: str
    base_ref: str
    head_sha: str
    is_draft: bool
    updated_at: str
    fingerprint: str
    labels: tuple[str, ...]
    unresolved_threads: int
    live_status_state: str
    live_status_desc: str
    review_posted: bool
    phase: str
    provider: str
    reason: str
    phase_desc: str
    next_eligible_at: float
    attempts: int
    started_at: str
    updated_local_at: str
    last_seen_at: float
    last_error: str
    ci_rollup_state: str = ""
    failing_checks: tuple[str, ...] = ()
    pending_checks: tuple[str, ...] = ()
    mergeable: str = ""
    merge_state_status: str = ""


@dataclass(frozen=True)
class EventRecord:
    """One recorded Stage-1 or Stage-2 execution outcome."""

    id: int
    ts: str
    repo: str
    pr_number: int
    stage: str
    provider: str
    status: str
    duration_s: float | None
    detail: str


def _parse_json_str_tuple(raw: object) -> tuple[str, ...]:
    try:
        parsed = json.loads(str(raw or "[]"))
        return tuple(str(x) for x in parsed) if isinstance(parsed, list) else ()
    except json.JSONDecodeError:
        return ()


def _row_to_pr(row: sqlite3.Row) -> PrRecord:
    keys = set(row.keys())
    labels = _parse_json_str_tuple(row["labels_json"])
    ci_rollup = str(row["ci_rollup_state"] or "") if "ci_rollup_state" in keys else ""
    failing_checks = _parse_json_str_tuple(row["failing_checks_json"]) if "failing_checks_json" in keys else ()
    pending_checks = _parse_json_str_tuple(row["pending_checks_json"]) if "pending_checks_json" in keys else ()
    mergeable = str(row["mergeable"] or "") if "mergeable" in keys else ""
    merge_state_status = str(row["merge_state_status"] or "") if "merge_state_status" in keys else ""
    return PrRecord(
        repo=str(row["repo"]),
        pr_number=int(row["pr_number"]),
        title=str(row["title"] or ""),
        url=str(row["url"] or ""),
        author_model=str(row["author_model"] or ""),
        base_ref=str(row["base_ref"] or ""),
        head_sha=str(row["head_sha"] or ""),
        is_draft=bool(row["is_draft"]),
        updated_at=str(row["updated_at"] or ""),
        fingerprint=str(row["fingerprint"] or ""),
        labels=labels,
        unresolved_threads=int(row["unresolved_threads"] or 0),
        live_status_state=str(row["live_status_state"] or ""),
        live_status_desc=str(row["live_status_desc"] or ""),
        review_posted=bool(row["review_posted"]),
        phase=str(row["phase"] or "dirty"),
        provider=str(row["provider"] or ""),
        reason=str(row["reason"] or ""),
        phase_desc=str(row["phase_desc"] or ""),
        next_eligible_at=float(row["next_eligible_at"] or 0.0),
        attempts=int(row["attempts"] or 0),
        started_at=str(row["started_at"] or ""),
        updated_local_at=str(row["updated_local_at"] or ""),
        last_seen_at=float(row["last_seen_at"] or 0.0),
        last_error=str(row["last_error"] or ""),
        ci_rollup_state=ci_rollup,
        failing_checks=failing_checks,
        pending_checks=pending_checks,
        mergeable=mergeable,
        merge_state_status=merge_state_status,
    )


def _row_to_event(row: sqlite3.Row) -> EventRecord:
    dur = row["duration_s"]
    return EventRecord(
        id=int(row["id"]),
        ts=str(row["ts"] or ""),
        repo=str(row["repo"]),
        pr_number=int(row["pr_number"]),
        stage=str(row["stage"] or "review"),
        provider=str(row["provider"] or ""),
        status=str(row["status"] or ""),
        duration_s=float(dur) if dur is not None else None,
        detail=str(row["detail"] or ""),
    )


class StateStore:
    """Thread-safe SQLite WAL store for reconciler PR state, queue ordering, and recent events."""

    def __init__(self, db_path: Path | None, *, read_only: bool = False) -> None:
        self.db_path = db_path
        self.read_only = read_only
        self._lock = threading.RLock()
        if db_path is None:
            self._conn = sqlite3.connect(":memory:", timeout=5.0, check_same_thread=False)
            self._conn.executescript(_SCHEMA_SQL)
            self._conn.execute(
                "INSERT OR REPLACE INTO daemon_meta(key, value) VALUES('schema_version', ?)",
                (str(SCHEMA_VERSION),),
            )
            self._conn.commit()
        elif read_only:
            uri = f"file:{url_quote(db_path.resolve().as_posix())}?mode=ro"
            self._conn = sqlite3.connect(uri, uri=True, timeout=5.0, check_same_thread=False)
            self._conn.execute("PRAGMA busy_timeout=5000")
        else:
            db_path.parent.mkdir(parents=True, exist_ok=True)
            self._conn = sqlite3.connect(str(db_path), timeout=5.0, check_same_thread=False)
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.execute("PRAGMA busy_timeout=5000")
            self._conn.executescript(_SCHEMA_SQL)
            self._migrate_schema()
            self._conn.execute(
                "INSERT OR REPLACE INTO daemon_meta(key, value) VALUES('schema_version', ?)",
                (str(SCHEMA_VERSION),),
            )
            self._conn.commit()
        self._conn.row_factory = sqlite3.Row

    def _migrate_schema(self) -> None:
        """Idempotently add columns introduced in newer schema versions for seamless upgrades."""
        cols = {str(r[1]) for r in self._conn.execute("PRAGMA table_info(prs)").fetchall()}
        migrations = (
            ("ci_rollup_state", "TEXT NOT NULL DEFAULT ''"),
            ("failing_checks_json", "TEXT NOT NULL DEFAULT '[]'"),
            ("pending_checks_json", "TEXT NOT NULL DEFAULT '[]'"),
            ("mergeable", "TEXT NOT NULL DEFAULT ''"),
            ("merge_state_status", "TEXT NOT NULL DEFAULT ''"),
            ("review_posted", "INTEGER NOT NULL DEFAULT 0"),
        )
        for col_name, col_def in migrations:
            if col_name not in cols:
                self._conn.execute(f"ALTER TABLE prs ADD COLUMN {col_name} {col_def}")

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def __enter__(self) -> StateStore:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def recover_interrupted(self) -> int:
        """Reset any in-flight rows left behind by a prior crash/SIGTERM so tick 1 re-reconciles them."""
        with self._lock:
            ts = now_iso()
            cur = self._conn.execute(
                """
                UPDATE prs
                SET phase = 'dirty',
                    phase_desc = '',
                    started_at = '',
                    updated_local_at = ?
                WHERE phase IN ('reviewing', 'remediating', 'unblocking', 'escalating')
                """,
                (ts,),
            )
            self._conn.commit()
            return cur.rowcount

    def apply_sweep(
        self,
        swept_prs: list[SweepPr],
        *,
        succeeded_repos: set[str],
        remediate_by_repo: dict[str, bool],
        base_by_repo: dict[str, str],
        configured_repos: set[str] | None = None,
        now_epoch: float | None = None,
    ) -> tuple[int, int, int]:
        """Upsert live open PRs, mark only changed/new ones `dirty`, and prune merged/closed/deconfigured PRs.

        Only prunes open-missing rows belonging to repositories in `succeeded_repos` so transient GraphQL
        errors for one repo never drop tracked PRs. When `configured_repos` is provided, non-active rows
        belonging to repositories removed from config are also pruned.
        Returns `(dirty_count, unchanged_count, pruned_count)`.
        """
        now_ts = time.time() if now_epoch is None else float(now_epoch)
        ts_iso = now_iso()
        dirty_cnt = 0
        unchanged_cnt = 0
        pruned_cnt = 0
        seen_open: set[tuple[str, int]] = set()
        succ_lc = {r.lower() for r in succeeded_repos}
        cfg_lc = {r.lower() for r in configured_repos} if configured_repos is not None else None

        with self._lock:
            existing_rows = {
                (str(r["repo"]).lower(), int(r["pr_number"])): (
                    str(r["repo"]),
                    str(r["fingerprint"] or ""),
                    str(r["phase"] or "dirty"),
                    str(r["pending_checks_json"] or "[]"),
                    str(r["mergeable"] or ""),
                    str(r["merge_state_status"] or ""),
                )
                for r in self._conn.execute(
                    "SELECT repo, pr_number, fingerprint, phase, pending_checks_json, mergeable, merge_state_status FROM prs"
                ).fetchall()
            }

            for sp in swept_prs:
                rkey = sp.repo.lower()
                pair = (rkey, sp.pr_number)
                seen_open.add(pair)
                fp = sp.fingerprint(
                    remediate_enabled=remediate_by_repo.get(rkey, False),
                    base_branch=base_by_repo.get(rkey, ""),
                )
                labels_json = json.dumps(sorted(sp.labels), separators=(",", ":"))
                prev = existing_rows.get(pair)

                if prev is None:
                    self._conn.execute(
                        """
                        INSERT INTO prs (
                            repo, pr_number, title, url, base_ref, head_sha, is_draft,
                            updated_at, fingerprint, labels_json, unresolved_threads,
                            live_status_state, live_status_desc, ci_rollup_state,
                            mergeable, merge_state_status,
                            phase, updated_local_at, last_seen_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'dirty', ?, ?)
                        """,
                        (
                            sp.repo,
                            sp.pr_number,
                            sp.title,
                            sp.url,
                            sp.base_ref,
                            sp.head_sha,
                            int(sp.is_draft),
                            sp.updated_at,
                            fp,
                            labels_json,
                            sp.unresolved_threads,
                            sp.live_status_state,
                            sp.live_status_desc,
                            sp.rollup_state,
                            sp.mergeable,
                            sp.merge_state_status,
                            ts_iso,
                            now_ts,
                        ),
                    )
                    dirty_cnt += 1
                    continue

                stored_repo, old_fp, old_phase, old_pending_json, old_mergeable, old_merge_state = prev
                if old_phase in ACTIVE_PHASES:
                    # Preserve active worker phase; clear fingerprint if GitHub mutated while running
                    # so post-finish reconciliation is guaranteed.
                    next_fp = old_fp if fp == old_fp else ""
                    self._conn.execute(
                        """
                        UPDATE prs
                        SET title = ?, url = ?, base_ref = ?, head_sha = ?, is_draft = ?,
                            updated_at = ?, fingerprint = ?, labels_json = ?, unresolved_threads = ?,
                            live_status_state = ?, live_status_desc = ?, ci_rollup_state = ?,
                            mergeable = ?, merge_state_status = ?, last_seen_at = ?
                        WHERE repo = ? AND pr_number = ?
                        """,
                        (
                            sp.title,
                            sp.url,
                            sp.base_ref,
                            sp.head_sha,
                            int(sp.is_draft),
                            sp.updated_at,
                            next_fp,
                            labels_json,
                            sp.unresolved_threads,
                            sp.live_status_state,
                            sp.live_status_desc,
                            sp.rollup_state,
                            sp.mergeable,
                            sp.merge_state_status,
                            now_ts,
                            stored_repo,
                            sp.pr_number,
                        ),
                    )
                    unchanged_cnt += 1
                    continue

                # Force re-reconciliation while external checks are pending or GitHub mergeability is
                # still UNKNOWN, even if the coarse rollup state did not change.
                waiting_on_pending = old_phase == "waiting" and (
                    old_pending_json != "[]"
                    or old_mergeable.upper() == "UNKNOWN"
                    or old_merge_state.upper() == "UNKNOWN"
                )
                if fp == old_fp and old_phase != "dirty" and not waiting_on_pending:
                    self._conn.execute(
                        "UPDATE prs SET last_seen_at = ? WHERE repo = ? AND pr_number = ?",
                        (now_ts, stored_repo, sp.pr_number),
                    )
                    unchanged_cnt += 1
                    continue

                # Fingerprint changed or already dirty: schedule reconciliation and clear stale backoff
                # only when GitHub actually mutated compared to a previously stored fingerprint.
                reset_backoff = bool(old_fp) and (fp != old_fp)
                self._conn.execute(
                    """
                    UPDATE prs
                    SET title = ?, url = ?, base_ref = ?, head_sha = ?, is_draft = ?,
                        updated_at = ?, fingerprint = ?, labels_json = ?, unresolved_threads = ?,
                        live_status_state = ?, live_status_desc = ?, ci_rollup_state = ?,
                        mergeable = ?, merge_state_status = ?, phase = 'dirty',
                        next_eligible_at = CASE WHEN ? THEN 0 ELSE next_eligible_at END,
                        updated_local_at = ?, last_seen_at = ?
                    WHERE repo = ? AND pr_number = ?
                    """,
                    (
                        sp.title,
                        sp.url,
                        sp.base_ref,
                        sp.head_sha,
                        int(sp.is_draft),
                        sp.updated_at,
                        fp,
                        labels_json,
                        sp.unresolved_threads,
                        sp.live_status_state,
                        sp.live_status_desc,
                        sp.rollup_state,
                        sp.mergeable,
                        sp.merge_state_status,
                        1 if reset_backoff else 0,
                        ts_iso,
                        now_ts,
                        stored_repo,
                        sp.pr_number,
                    ),
                )
                dirty_cnt += 1

            for (rkey, num), (stored_repo, _fp, old_phase, _pending, _m, _ms) in existing_rows.items():
                if old_phase in ACTIVE_PHASES:
                    continue
                is_deconfigured = cfg_lc is not None and rkey not in cfg_lc
                if not is_deconfigured:
                    if rkey not in succ_lc:
                        continue
                    if (rkey, num) in seen_open:
                        continue
                self._conn.execute(
                    "DELETE FROM prs WHERE repo = ? AND pr_number = ?",
                    (stored_repo, num),
                )
                pruned_cnt += 1

            self._conn.commit()
        return dirty_cnt, unchanged_cnt, pruned_cnt

    def set_reconciled(
        self,
        repo: str,
        pr_number: int,
        *,
        phase: str,
        provider: str = "",
        author_model: str = "",
        reason: str = "",
        review_posted: bool = False,
        unresolved_threads: int | None = None,
        live_status_state: str | None = None,
        live_status_desc: str | None = None,
        ci_rollup_state: str | None = None,
        failing_checks: tuple[str, ...] | None = None,
        pending_checks: tuple[str, ...] | None = None,
        mergeable: str | None = None,
        merge_state_status: str | None = None,
        head_sha: str | None = None,
        labels: tuple[str, ...] | None = None,
        fingerprint: str | None = None,
    ) -> None:
        if phase not in VALID_PHASES:
            raise ValueError(f"invalid PR phase: {phase!r}")
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM prs WHERE lower(repo) = lower(?) AND pr_number = ?",
                (repo, pr_number),
            ).fetchone()
            if row is None:
                return
            stored_repo = str(row["repo"])
            self._conn.execute(
                """
                UPDATE prs
                SET phase = ?,
                    provider = ?,
                    author_model = ?,
                    reason = ?,
                    review_posted = ?,
                    unresolved_threads = COALESCE(?, unresolved_threads),
                    live_status_state = COALESCE(?, live_status_state),
                    live_status_desc = COALESCE(?, live_status_desc),
                    ci_rollup_state = COALESCE(?, ci_rollup_state),
                    failing_checks_json = COALESCE(?, failing_checks_json),
                    pending_checks_json = COALESCE(?, pending_checks_json),
                    mergeable = COALESCE(?, mergeable),
                    merge_state_status = COALESCE(?, merge_state_status),
                    head_sha = COALESCE(?, head_sha),
                    labels_json = COALESCE(?, labels_json),
                    fingerprint = COALESCE(?, fingerprint),
                    updated_local_at = ?
                WHERE repo = ? AND pr_number = ?
                """,
                (
                    phase,
                    provider,
                    author_model,
                    reason,
                    int(review_posted),
                    unresolved_threads,
                    live_status_state,
                    live_status_desc,
                    ci_rollup_state,
                    json.dumps(list(failing_checks), separators=(",", ":")) if failing_checks is not None else None,
                    json.dumps(list(pending_checks), separators=(",", ":")) if pending_checks is not None else None,
                    mergeable,
                    merge_state_status,
                    head_sha,
                    json.dumps(sorted(labels), separators=(",", ":")) if labels is not None else None,
                    fingerprint,
                    now_iso(),
                    stored_repo,
                    pr_number,
                ),
            )
            self._conn.commit()

    def mark_active(
        self,
        repo: str,
        pr_number: int,
        *,
        phase: str,
        provider: str,
        phase_desc: str,
        head_sha: str = "",
    ) -> None:
        if phase not in ACTIVE_PHASES:
            raise ValueError(f"expected active phase, got {phase!r}")
        ts = now_iso()
        with self._lock:
            self._conn.execute(
                """
                UPDATE prs
                SET phase = ?,
                    provider = ?,
                    phase_desc = ?,
                    head_sha = CASE WHEN ? != '' THEN ? ELSE head_sha END,
                    started_at = ?,
                    updated_local_at = ?,
                    attempts = attempts + 1
                WHERE lower(repo) = lower(?) AND pr_number = ?
                """,
                (phase, provider, phase_desc, head_sha, head_sha, ts, ts, repo, pr_number),
            )
            self._conn.commit()

    def update_active_phase(
        self,
        repo: str,
        pr_number: int,
        *,
        phase_desc: str,
        head_sha: str = "",
    ) -> None:
        ts = now_iso()
        with self._lock:
            self._conn.execute(
                """
                UPDATE prs
                SET phase_desc = ?,
                    head_sha = CASE WHEN ? != '' THEN ? ELSE head_sha END,
                    updated_local_at = ?
                WHERE lower(repo) = lower(?) AND pr_number = ?
                """,
                (phase_desc, head_sha, head_sha, ts, repo, pr_number),
            )
            self._conn.commit()

    def mark_finished(
        self,
        repo: str,
        pr_number: int,
        *,
        stage: str,
        provider: str,
        status: str,
        duration_s: float | None = None,
        detail: str = "",
        transient_error: bool = False,
        cooldown_s: float = 0.0,
        apply_cooldown: bool | None = None,
        now_epoch: float | None = None,
    ) -> None:
        now_ts = time.time() if now_epoch is None else float(now_epoch)
        ts = now_iso()
        should_cool = transient_error if apply_cooldown is None else bool(apply_cooldown)
        next_elig = (now_ts + cooldown_s) if (should_cool and cooldown_s > 0) else 0.0
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO events(ts, repo, pr_number, stage, provider, status, duration_s, detail)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (ts, repo, pr_number, stage, provider, status, duration_s, detail[:300]),
            )
            self._conn.execute(
                """
                DELETE FROM events
                WHERE id NOT IN (
                    SELECT id FROM events ORDER BY id DESC LIMIT ?
                )
                """,
                (MAX_RECENT_EVENTS,),
            )
            # Keep the last fingerprint while marking `dirty` so unchanged sweeps preserve retry
            # cooldown (`next_eligible_at`) while real GitHub mutations immediately wake the PR.
            self._conn.execute(
                """
                UPDATE prs
                SET phase = 'dirty',
                    phase_desc = '',
                    started_at = '',
                    next_eligible_at = ?,
                    last_error = ?,
                    updated_local_at = ?
                WHERE lower(repo) = lower(?) AND pr_number = ?
                """,
                (next_elig, detail[:300] if transient_error else "", ts, repo, pr_number),
            )
            self._conn.commit()

    def list_prs(
        self,
        *,
        phases: tuple[str, ...] | None = None,
        only_repo: str | None = None,
        allowed_repos: set[str] | None = None,
    ) -> list[PrRecord]:
        if allowed_repos is not None and not allowed_repos:
            return []
        clauses: list[str] = []
        params: list[Any] = []
        if phases:
            placeholders = ",".join("?" for _ in phases)
            clauses.append(f"phase IN ({placeholders})")
            params.extend(phases)
        if only_repo:
            clauses.append("lower(repo) = lower(?)")
            params.append(only_repo)
        if allowed_repos is not None:
            allowed_sorted = sorted({r.lower() for r in allowed_repos})
            placeholders = ",".join("?" for _ in allowed_sorted)
            clauses.append(f"lower(repo) IN ({placeholders})")
            params.extend(allowed_sorted)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT * FROM prs {where} ORDER BY updated_at ASC, repo ASC, pr_number ASC"
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [_row_to_pr(r) for r in rows]

    def list_dirty(
        self, *, only_repo: str | None = None, allowed_repos: set[str] | None = None
    ) -> list[PrRecord]:
        return self.list_prs(phases=("dirty",), only_repo=only_repo, allowed_repos=allowed_repos)

    def list_events(self, *, limit: int = 10, only_repo: str | None = None) -> list[EventRecord]:
        params: list[Any] = []
        where = ""
        if only_repo:
            where = "WHERE lower(repo) = lower(?)"
            params.append(only_repo)
        params.append(max(1, int(limit)))
        sql = f"SELECT * FROM events {where} ORDER BY id DESC LIMIT ?"
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [_row_to_event(r) for r in rows]

    def has_active_or_queued(
        self, *, now_epoch: float | None = None, allowed_repos: set[str] | None = None
    ) -> bool:
        if allowed_repos is not None and not allowed_repos:
            return False
        now_ts = time.time() if now_epoch is None else float(now_epoch)
        repo_clause = ""
        params: list[Any] = [now_ts]
        if allowed_repos is not None:
            allowed_sorted = sorted({r.lower() for r in allowed_repos})
            placeholders = ",".join("?" for _ in allowed_sorted)
            repo_clause = f" AND lower(repo) IN ({placeholders})"
            params.extend(allowed_sorted)
        with self._lock:
            row = self._conn.execute(
                f"""
                SELECT 1 FROM prs
                WHERE (
                    phase IN ('dirty', 'reviewing', 'remediating', 'unblocking', 'escalating')
                    OR (phase IN ('queued_review', 'queued_remediate', 'queued_unblock', 'queued_escalate')
                        AND next_eligible_at <= ?)
                    OR (phase = 'waiting' AND (
                        pending_checks_json != '[]'
                        OR upper(mergeable) = 'UNKNOWN'
                        OR upper(merge_state_status) = 'UNKNOWN'
                    ))
                ){repo_clause}
                LIMIT 1
                """,
                params,
            ).fetchone()
        return row is not None

    def set_meta(self, values: dict[str, Any]) -> None:
        if not values:
            return
        with self._lock:
            for k, v in values.items():
                val_s = "" if v is None else str(v)
                self._conn.execute(
                    "INSERT OR REPLACE INTO daemon_meta(key, value) VALUES(?, ?)",
                    (str(k), val_s),
                )
            self._conn.commit()

    def get_meta(self) -> dict[str, str]:
        with self._lock:
            rows = self._conn.execute("SELECT key, value FROM daemon_meta").fetchall()
        return {str(r["key"]): str(r["value"]) for r in rows}
