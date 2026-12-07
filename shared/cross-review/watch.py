#!/usr/bin/env python3
"""Deployable cross-model PR review and bounded Stage-2 author remediation watcher.

Stage 1 discovers open ready pull requests across all configured repositories via one GitHub
Search API query per poll pass (`-label:cross-reviewed -label:cross-review-failed`),
prepares an ephemeral tokenless read-only shallow checkout at each PR's head SHA with
per-file patch context and the portable `cross-review` skill, invokes the paired model
family (`claude` <-> `gemini`) in read-only JSON-schema mode, posts and verifies inline
review comments on GitHub before applying `cross-reviewed` (or `cross-review-failed`),
and keeps `cross-review/threads` commit statuses synchronized across all open PRs.

When `remediate: true` is enabled in config, Stage 2 discovers reviewed PRs with unresolved
findings and no Stage-2 stop label (`cross-remediated` / `cross-remediation-failed`),
escalates protected governance/CI/build paths immediately without calling an LLM, and runs
at most `max_remediations` (default 1) fresh `Author-model` remediation session using the
portable `address-review` skill, deterministic trusted checks, fast-forward push, inline
replies, and thread resolution before stopping for the operator to merge.

usage:
  python3 -I shared/cross-review/watch.py --config CONFIG.json [--once | --daemon | --status | --doctor]
                                          [--interval 20] [--work-dir DIR] [--json] [--offline]
                                          [--repo OWNER/REPO] [--dry-run]
                                          [--ensure-labels] [--sync-thread-status]
"""

import argparse
from collections import deque
import concurrent.futures
import contextlib
from dataclasses import dataclass, field
import datetime as dt
import fcntl
import importlib.util
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent


def _load_crossreview():
    spec = importlib.util.spec_from_file_location("crossreview", HERE / "crossreview.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


cr = _load_crossreview()

DEFAULT_INTERVAL_S = 20
DEFAULT_THREAD_SYNC_INTERVAL_S = 20
DEFAULT_MAX_REVIEWS_PER_TICK = 4
DEFAULT_MAX_WORKERS = 4
DEFAULT_MAX_PER_PROVIDER = 2
DEFAULT_MAX_REMEDIATIONS = 1
DEFAULT_RETRY_COOLDOWN_S = 300
_REPO_SLUG_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


@dataclass(frozen=True)
class SchedulerBudget:
    max_workers: int = DEFAULT_MAX_WORKERS
    max_per_provider: int = DEFAULT_MAX_PER_PROVIDER
    max_remediations: int = DEFAULT_MAX_REMEDIATIONS
    retry_cooldown_s: int = DEFAULT_RETRY_COOLDOWN_S


@dataclass(frozen=True)
class RepoTarget:
    repo: str
    base: str = cr.DEFAULT_BASE
    extra_rule_files: tuple[str, ...] = ()
    prompt_text: str = ""
    claude_model: str | None = None
    claude_effort: str | None = None
    gemini_model: str | None = None
    review_map: dict[str, str] | None = None
    remediate: bool | None = None
    check_command: str | None = None
    check_timeout_s: int = cr.CHECK_TIMEOUT_S

    def to_policy(
        self,
        *,
        owner: str,
        lock_dir: Path | None = None,
        default_remediate: bool = False,
    ) -> cr.RepoPolicy:
        remediate_on = default_remediate if self.remediate is None else bool(self.remediate)
        return cr.RepoPolicy(
            repo_slug=self.repo,
            expected_owner=owner,
            base_branch=self.base,
            review_map=dict(self.review_map or cr.DEFAULT_REVIEW_MAP),
            claude_model=self.claude_model or cr.DEFAULT_CLAUDE_MODEL,
            claude_effort=self.claude_effort or cr.DEFAULT_CLAUDE_EFFORT,
            gemini_model=self.gemini_model or cr.DEFAULT_GEMINI_MODEL,
            extra_rule_files=self.extra_rule_files,
            extra_prompt_text=self.prompt_text,
            lock_dir=lock_dir,
            remediate_enabled=remediate_on,
            check_command=self.check_command,
            check_timeout_s=self.check_timeout_s,
        )


@dataclass(frozen=True)
class WatchConfig:
    owner: str
    repos: tuple[RepoTarget, ...]
    claude_model: str | None = None
    claude_effort: str | None = None
    gemini_model: str | None = None
    review_map: dict[str, str] = field(default_factory=lambda: dict(cr.DEFAULT_REVIEW_MAP))
    max_reviews_per_tick: int = DEFAULT_MAX_REVIEWS_PER_TICK
    budget: SchedulerBudget = field(default_factory=SchedulerBudget)
    remediate: bool = False
    local_roots: tuple[Path, ...] = ()

    def by_slug(self) -> dict[str, RepoTarget]:
        return {r.repo.lower(): r for r in self.repos}

    def is_remediate_enabled(self, target: RepoTarget) -> bool:
        return self.remediate if target.remediate is None else bool(target.remediate)

    def any_remediate_enabled(self) -> bool:
        return any(self.is_remediate_enabled(r) for r in self.repos)


@dataclass(frozen=True)
class WorkKey:
    repo_slug: str
    pr_number: int
    stage: str = "review"


@dataclass(frozen=True)
class FleetWorkItem:
    key: WorkKey
    target: RepoTarget
    provider: str  # "claude" | "gemini"
    reason: str
    snapshot: cr.PrSnapshot | None = None
    sort_ts: str = ""


def _now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def log(msg: str, *, err: bool = False) -> None:
    stream = sys.stderr if err else sys.stdout
    print(f"[{_now_iso()}] {msg}", file=stream, flush=True)


def load_watch_config(path: Path) -> WatchConfig:
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"{path}: config must be a JSON object")
    owner = str(raw.get("owner") or "").strip()
    if not owner:
        raise ValueError(f"{path}: required top-level 'owner' (GitHub login) is missing")

    default_map = cr.parse_review_map(raw.get("review_map"))
    default_claude_model = raw.get("claude_model") or None
    default_claude_effort = raw.get("claude_effort") or None
    default_gemini_model = raw.get("gemini_model") or None
    max_per_tick = int(raw.get("max_reviews_per_tick") or DEFAULT_MAX_REVIEWS_PER_TICK)
    if max_per_tick < 1:
        raise ValueError(f"{path}: max_reviews_per_tick must be >= 1")

    max_workers = int(raw.get("max_workers") or max_per_tick or DEFAULT_MAX_WORKERS)
    max_per_provider = int(raw.get("max_per_provider") or DEFAULT_MAX_PER_PROVIDER)
    max_remediations = int(raw.get("max_remediations") or DEFAULT_MAX_REMEDIATIONS)
    cooldown_s = int(raw.get("retry_cooldown_s") or DEFAULT_RETRY_COOLDOWN_S)
    if max_workers < 1 or max_per_provider < 1 or max_remediations < 1:
        raise ValueError(f"{path}: scheduler concurrency limits must be >= 1")
    budget = SchedulerBudget(
        max_workers=max_workers,
        max_per_provider=max_per_provider,
        max_remediations=max_remediations,
        retry_cooldown_s=max(0, cooldown_s),
    )
    default_remediate = bool(raw.get("remediate", False))

    cfg_dir = path.resolve().parent
    raw_local_roots = raw.get("local_roots") or []
    if not isinstance(raw_local_roots, list):
        raise ValueError(f"{path}: 'local_roots' must be a list of directory paths")
    local_roots: list[Path] = []
    for lr in raw_local_roots:
        lr_s = str(lr or "").strip()
        if not lr_s:
            continue
        p_lr = Path(lr_s).expanduser()
        if not p_lr.is_absolute():
            p_lr = (cfg_dir / p_lr).resolve()
        local_roots.append(p_lr)

    raw_repos = raw.get("repos")
    if not isinstance(raw_repos, list) or not raw_repos:
        raise ValueError(f"{path}: 'repos' must be a non-empty list")

    seen: set[str] = set()
    targets: list[RepoTarget] = []
    for entry in raw_repos:
        if isinstance(entry, str):
            entry = {"repo": entry}
        if not isinstance(entry, dict):
            raise ValueError(f"{path}: each entry in 'repos' must be an object or 'owner/repo' string")
        slug = str(entry.get("repo") or "").strip()
        if not _REPO_SLUG_RE.match(slug):
            raise ValueError(f"{path}: invalid repo slug {slug!r}")
        key = slug.lower()
        if key in seen:
            raise ValueError(f"{path}: duplicate repo {slug!r}")
        seen.add(key)

        base = str(entry.get("base") or cr.DEFAULT_BASE).strip()
        extra_rules_raw = entry.get("extra_rule_files") or []
        if not isinstance(extra_rules_raw, list):
            raise ValueError(f"{path}: extra_rule_files for {slug} must be a list")
        extra_rules: list[str] = []
        for rf in extra_rules_raw:
            rf_s = str(rf).strip()
            if not cr._is_safe_relpath(rf_s):
                raise ValueError(f"{path}: unsafe extra_rule_file {rf!r} for {slug}")
            extra_rules.append(rf_s)

        prompt_text = str(entry.get("prompt") or "").strip()
        prompt_file = str(entry.get("prompt_file") or "").strip()
        if prompt_file:
            p_path = Path(prompt_file)
            if not p_path.is_absolute():
                p_path = (cfg_dir / p_path).resolve()
            if not p_path.is_file():
                raise ValueError(f"{path}: prompt_file for {slug} not found: {p_path}")
            file_text = p_path.read_text(encoding="utf-8").strip()
            prompt_text = f"{prompt_text}\n\n{file_text}".strip() if prompt_text else file_text

        rmap = cr.parse_review_map(entry["review_map"]) if entry.get("review_map") else None
        repo_rem = bool(entry["remediate"]) if "remediate" in entry and entry["remediate"] is not None else None
        repo_check_cmd = str(entry.get("check_command") or "").strip() or None
        repo_check_timeout = int(entry.get("check_timeout_s") or cr.CHECK_TIMEOUT_S)
        if repo_check_timeout < 10:
            raise ValueError(f"{path}: check_timeout_s for {slug} must be >= 10")
        targets.append(
            RepoTarget(
                repo=slug,
                base=base,
                extra_rule_files=tuple(extra_rules),
                prompt_text=prompt_text,
                claude_model=entry.get("claude_model") or default_claude_model,
                claude_effort=entry.get("claude_effort") or default_claude_effort,
                gemini_model=entry.get("gemini_model") or default_gemini_model,
                review_map=rmap or default_map,
                remediate=repo_rem,
                check_command=repo_check_cmd,
                check_timeout_s=repo_check_timeout,
            )
        )

    return WatchConfig(
        owner=owner,
        repos=tuple(targets),
        claude_model=default_claude_model,
        claude_effort=default_claude_effort,
        gemini_model=default_gemini_model,
        review_map=default_map,
        max_reviews_per_tick=max_per_tick,
        budget=budget,
        remediate=default_remediate,
        local_roots=tuple(local_roots),
    )


def _slug_from_repository_url(url: str) -> str:
    m = re.search(r"/repos/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)$", (url or "").strip())
    return m.group(1) if m else ""


def _search_prs(
    cfg: WatchConfig,
    query_suffix: str,
    *,
    only_repo: str | None = None,
    sort: str = "created",
    order: str = "asc",
) -> list[tuple[RepoTarget, int, str]]:
    by_slug = cfg.by_slug()
    if only_repo:
        target = by_slug.get(only_repo.lower())
        if target is None:
            raise ValueError(f"--repo {only_repo!r} is not listed in config")
        by_slug = {only_repo.lower(): target}
        sub = f" {query_suffix}".rstrip()
        query = f"is:pr is:open draft:false repo:{target.repo} author:{cfg.owner}{sub}"
    else:
        sub = f" {query_suffix}".rstrip()
        query = f"is:pr is:open draft:false author:{cfg.owner}{sub}"

    encoded = urllib.parse.quote(query, safe="")
    raw = cr.gh(f"search/issues?q={encoded}&sort={sort}&order={order}&per_page=100")
    data = json.loads(raw)
    found: list[tuple[RepoTarget, int, str]] = []
    for item in data.get("items") or []:
        slug = _slug_from_repository_url(str(item.get("repository_url") or ""))
        target = by_slug.get(slug.lower())
        if target is None:
            continue
        number = item.get("number")
        ts = str(item.get("created_at") or item.get("updated_at") or "")
        if isinstance(number, int) and number > 0:
            found.append((target, number, ts))
    return found


def discover_candidate_prs(
    cfg: WatchConfig, *, only_repo: str | None = None
) -> list[tuple[RepoTarget, int]]:
    """Find open, non-draft, unreviewed PRs across configured repos in 1 Search query."""
    items = _search_prs(
        cfg,
        f"-label:{cr.LABEL} -label:{cr.FAILED}",
        only_repo=only_repo,
        sort="created",
        order="asc",
    )
    return [(t, num) for t, num, _ in items]


def discover_reviewed_open_prs(
    cfg: WatchConfig, *, only_repo: str | None = None
) -> list[tuple[RepoTarget, int]]:
    """Find open ready PRs across configured repos in 1 Search query (both pre-review and reviewed)."""
    items = _search_prs(cfg, "", only_repo=only_repo, sort="updated", order="desc")
    return [(t, num) for t, num, _ in items]


def discover_remediation_candidates(
    cfg: WatchConfig, *, only_repo: str | None = None
) -> list[tuple[RepoTarget, int]]:
    """Find reviewed open PRs without Stage-2 stop labels in 1 Search query when remediation is enabled."""
    if not cfg.any_remediate_enabled():
        return []
    items = _search_prs(
        cfg,
        f"label:{cr.LABEL} -label:{cr.FAILED} -label:{cr.REMEDIATED} -label:{cr.REMEDIATION_FAILED}",
        only_repo=only_repo,
        sort="updated",
        order="asc",
    )
    return [(t, num) for t, num, _ in items if cfg.is_remediate_enabled(t)]


def discover_local_checkouts(local_roots: tuple[Path, ...]) -> dict[str, Path]:
    """Scan depth 0–2 under `local_roots` (including git submodules) mapping lowercased `owner/repo` -> Path."""
    found: dict[str, Path] = {}
    for root in local_roots:
        if not root.is_dir():
            continue
        candidates: list[Path] = []
        if (root / ".git").exists():
            candidates.append(root)
        try:
            level1 = sorted(p for p in root.iterdir() if p.is_dir() and not p.name.startswith("."))
        except OSError:
            continue
        for d1 in level1:
            if (d1 / ".git").exists():
                candidates.append(d1)
            try:
                for d2 in sorted(p for p in d1.iterdir() if p.is_dir() and not p.name.startswith(".")):
                    if (d2 / ".git").exists():
                        candidates.append(d2)
            except OSError:
                continue
        for repo_dir in candidates:
            slug = cr._repo_from_git_remote(repo_dir)
            if slug and slug.lower() not in found:
                found[slug.lower()] = repo_dir
    return found


def _write_lock_pid(fh) -> None:
    try:
        fh.seek(0)
        fh.truncate()
        fh.write(f"{os.getpid()}\n")
        fh.flush()
    except OSError:
        pass


def _clear_lock_pid(fh) -> None:
    try:
        fh.seek(0)
        fh.truncate()
        fh.flush()
    except OSError:
        pass


def _proc_locks_flock_inodes() -> set[tuple[int, int, int]] | None:
    """Read active kernel `FLOCK` `(major, minor, inode)` entries from `/proc/locks` without locking."""
    proc_locks = Path("/proc/locks")
    if not proc_locks.is_file():
        return None
    try:
        raw = proc_locks.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    held: set[tuple[int, int, int]] = set()
    for ln in raw.splitlines():
        parts = ln.split()
        if len(parts) < 6 or parts[1] != "FLOCK":
            continue
        dev_ino = parts[5].split(":")
        if len(dev_ino) != 3:
            continue
        try:
            held.add((int(dev_ino[0], 16), int(dev_ino[1], 16), int(dev_ino[2], 10)))
        except ValueError:
            continue
    return held


def _is_pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True
    except ProcessLookupError:
        return False
    except OSError:
        return False


def _is_lock_held(lock_path: Path, *, flock_inodes: set[tuple[int, int, int]] | None = None) -> bool:
    """Read-only lock check that NEVER acquires `flock` (cannot collide with `LOCK_NB` writers)."""
    try:
        st = lock_path.stat()
    except OSError:
        return False
    inodes = flock_inodes if flock_inodes is not None else _proc_locks_flock_inodes()
    if inodes is not None and (os.major(st.st_dev), os.minor(st.st_dev), st.st_ino) in inodes:
        return True
    try:
        txt = lock_path.read_text(encoding="utf-8", errors="replace").strip()
        return _is_pid_alive(int(txt)) if txt else False
    except (OSError, ValueError):
        return False


def _is_pr_locked(locks_dir: Path, repo_slug: str, pr_number: int) -> bool:
    slug = re.sub(r"[^A-Za-z0-9_.-]+", "-", repo_slug or "repo")
    return _is_lock_held(locks_dir / f"cross-review-{slug}-pr-{pr_number}.lock")


def _read_status_file(work_dir: Path) -> dict[str, Any]:
    status_path = work_dir / "status.json"
    if not status_path.is_file():
        return {}
    try:
        raw = json.loads(status_path.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _active_phase_map(work_dir: Path) -> dict[tuple[str, int], str]:
    """Map `(repo_slug.lower(), pr_number) -> phase_desc` for currently running daemon jobs."""
    data = _read_status_file(work_dir)
    out: dict[tuple[str, int], str] = {}
    for entry in data.get("in_flight") or []:
        if not isinstance(entry, dict):
            continue
        rslug = str(entry.get("repo") or "").strip().lower()
        pr_num = entry.get("pr")
        if not rslug or not isinstance(pr_num, int):
            continue
        desc = str(entry.get("phase_desc") or "").strip()
        if not desc:
            prov = str(entry.get("provider") or "model")
            phase = str(entry.get("phase") or "running")
            desc = f"Reviewing via {prov} ({phase})"
        out[(rslug, pr_num)] = desc
    return out


def sync_open_pr_thread_statuses(
    cfg: WatchConfig,
    *,
    work_dir: Path | None = None,
    only_repo: str | None = None,
    dry_run: bool = False,
) -> int:
    """Sync `cross-review/threads` commit status (`pending` pre-review/active, `failure`, or `success`)."""
    prs = discover_reviewed_open_prs(cfg, only_repo=only_repo)
    if not prs:
        return 0
    phase_map = _active_phase_map(work_dir) if work_dir is not None else {}
    locks_dir = (work_dir / "locks") if work_dir is not None else None
    updated = 0
    for target, pr_num in prs:
        try:
            active_desc: str | None = None
            if locks_dir is not None and _is_pr_locked(locks_dir, target.repo, pr_num):
                active_desc = phase_map.get((target.repo.lower(), pr_num)) or "Cross-model review in progress"
            state, desc, unresolved, changed = cr.sync_thread_status(
                pr_num,
                repo_slug=target.repo,
                base=target.base,
                dry_run=dry_run,
                active_phase_desc=active_desc,
                expected_owner=cfg.owner,
            )
            if changed:
                prefix = "would set" if dry_run else "set"
                log(
                    f"{target.repo}#{pr_num}: {prefix} {cr.THREAD_STATUS_CONTEXT}={state} "
                    f"({desc}; unresolved={unresolved})"
                )
                updated += 1
        except Exception as exc:  # noqa: BLE001
            log(f"{target.repo}#{pr_num}: thread status sync error: {exc}", err=True)
    return updated


@contextlib.contextmanager
def watcher_lock(work_dir: Path, lock_name: str = "watch.lock"):
    work_dir.mkdir(parents=True, exist_ok=True)
    lock_path = work_dir / lock_name
    with open(lock_path, "a+", encoding="utf-8") as f:
        try:
            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise cr.LockBusyError(f"another process holds {lock_name}") from None
        _write_lock_pid(f)
        try:
            yield
        finally:
            _clear_lock_pid(f)
            fcntl.flock(f.fileno(), fcntl.LOCK_UN)


class ProviderSlotPool:
    """Cross-process non-blocking provider locks via `flock`."""

    def __init__(self, locks_dir: Path, budget: SchedulerBudget) -> None:
        self.locks_dir = locks_dir
        self.budget = budget
        self.locks_dir.mkdir(parents=True, exist_ok=True)

    @contextlib.contextmanager
    def try_acquire(self, provider: str):
        safe_prov = re.sub(r"[^A-Za-z0-9_.-]+", "-", provider or "model")
        slot_fh = None
        slot_idx: int | None = None
        try:
            for idx in range(self.budget.max_per_provider):
                slot_path = self.locks_dir / f"slot-{safe_prov}-{idx}.lock"
                sf = open(slot_path, "a+", encoding="utf-8")
                try:
                    fcntl.flock(sf.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    _write_lock_pid(sf)
                    slot_fh = sf
                    slot_idx = idx
                    break
                except BlockingIOError:
                    sf.close()
            yield slot_idx
        finally:
            if slot_fh is not None:
                try:
                    _clear_lock_pid(slot_fh)
                    fcntl.flock(slot_fh.fileno(), fcntl.LOCK_UN)
                finally:
                    slot_fh.close()

    @contextlib.contextmanager
    def try_acquire_remediation(self):
        slot_fh = None
        slot_idx: int | None = None
        try:
            for idx in range(self.budget.max_remediations):
                slot_path = self.locks_dir / f"slot-remediate-{idx}.lock"
                sf = open(slot_path, "a+", encoding="utf-8")
                try:
                    fcntl.flock(sf.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    _write_lock_pid(sf)
                    slot_fh = sf
                    slot_idx = idx
                    break
                except BlockingIOError:
                    sf.close()
            yield slot_idx
        finally:
            if slot_fh is not None:
                try:
                    _clear_lock_pid(slot_fh)
                    fcntl.flock(slot_fh.fileno(), fcntl.LOCK_UN)
                finally:
                    slot_fh.close()


class WorkScheduler:
    """Fair round-robin anti-starvation scheduler across repositories, model providers, and Stage-2 remediation."""

    def __init__(self, budget: SchedulerBudget) -> None:
        self.budget = budget
        self._in_flight: dict[tuple[str, int], FleetWorkItem] = {}
        self._active_by_provider: dict[str, int] = {}
        self._active_remediations: int = 0
        self._cooldown_until: dict[WorkKey, float] = {}

    @property
    def active_count(self) -> int:
        return len(self._in_flight)

    @property
    def active_remediation_count(self) -> int:
        return self._active_remediations

    def is_in_flight(self, repo_slug: str, pr_number: int) -> bool:
        return (repo_slug.lower(), pr_number) in self._in_flight

    def interleave_round_robin(self, items: list[FleetWorkItem]) -> list[FleetWorkItem]:
        """Interleave repositories round-robin (oldest PR first within each repository)."""
        ordered: list[FleetWorkItem] = []
        by_repo: dict[str, deque[FleetWorkItem]] = {}
        sorted_items = sorted(items, key=lambda it: (it.sort_ts or "", it.key.pr_number))
        for it in sorted_items:
            rkey = it.key.repo_slug.lower()
            by_repo.setdefault(rkey, deque()).append(it)
        queues = list(by_repo.values())
        while queues:
            next_queues: list[deque[FleetWorkItem]] = []
            for q in queues:
                if q:
                    ordered.append(q.popleft())
                if q:
                    next_queues.append(q)
            queues = next_queues
        return ordered

    def select_dispatchable(
        self,
        candidates: list[FleetWorkItem],
        *,
        now_monotonic: float,
        max_total: int | None = None,
    ) -> list[FleetWorkItem]:
        cap = min(self.budget.max_workers, max_total) if max_total is not None else self.budget.max_workers
        admitted: list[FleetWorkItem] = []
        prov_counts = dict(self._active_by_provider)
        rem_count = self._active_remediations
        seen_prs = set(self._in_flight.keys())

        # Prioritize fast protected-path escalations and Stage-1 reviews before long-running remediations.
        escalations = [c for c in candidates if c.key.stage == "escalate_protected"]
        reviews = [c for c in candidates if c.key.stage == "review"]
        remediations = [c for c in candidates if c.key.stage == "remediate"]
        ordered = (
            self.interleave_round_robin(escalations)
            + self.interleave_round_robin(reviews)
            + self.interleave_round_robin(remediations)
        )

        for item in ordered:
            if len(self._in_flight) + len(admitted) >= cap:
                break
            pr_pair = (item.key.repo_slug.lower(), item.key.pr_number)
            if pr_pair in seen_prs:
                continue
            cd_until = self._cooldown_until.get(item.key, 0.0)
            if cd_until > now_monotonic:
                continue
            if item.key.stage == "remediate":
                if rem_count >= self.budget.max_remediations:
                    continue
                if prov_counts.get(item.provider, 0) >= self.budget.max_per_provider:
                    continue
                rem_count += 1
                prov_counts[item.provider] = prov_counts.get(item.provider, 0) + 1
            elif item.key.stage == "review":
                if prov_counts.get(item.provider, 0) >= self.budget.max_per_provider:
                    continue
                prov_counts[item.provider] = prov_counts.get(item.provider, 0) + 1

            admitted.append(item)
            seen_prs.add(pr_pair)
        return admitted

    def mark_started(self, item: FleetWorkItem) -> None:
        pr_pair = (item.key.repo_slug.lower(), item.key.pr_number)
        self._in_flight[pr_pair] = item
        if item.key.stage == "remediate":
            self._active_remediations += 1
            self._active_by_provider[item.provider] = self._active_by_provider.get(item.provider, 0) + 1
        elif item.key.stage == "review":
            self._active_by_provider[item.provider] = self._active_by_provider.get(item.provider, 0) + 1

    def mark_finished(self, item: FleetWorkItem, *, transient_error: bool, now_monotonic: float) -> None:
        pr_pair = (item.key.repo_slug.lower(), item.key.pr_number)
        self._in_flight.pop(pr_pair, None)
        if item.key.stage == "remediate":
            self._active_remediations = max(0, self._active_remediations - 1)
            self._active_by_provider[item.provider] = max(0, self._active_by_provider.get(item.provider, 1) - 1)
        elif item.key.stage == "review":
            self._active_by_provider[item.provider] = max(0, self._active_by_provider.get(item.provider, 1) - 1)
        if transient_error and self.budget.retry_cooldown_s > 0:
            self._cooldown_until[item.key] = now_monotonic + self.budget.retry_cooldown_s
        else:
            self._cooldown_until.pop(item.key, None)


def plan_daemon_dispatch(
    scheduler: WorkScheduler,
    snapshot: cr.PrSnapshot,
    policy: cr.RepoPolicy,
    *,
    remediate_enabled: bool | None = None,
) -> str:
    """Pure 2-stage daemon dispatch decision matching `CrossReviewSpec.daemonDispatch`."""
    if scheduler.is_in_flight(policy.repo_slug, snapshot.number):
        return "in_flight_skip"
    action = cr.plan_pr_action(
        snapshot,
        policy,
        allow_failed=False,
        remediate_enabled=remediate_enabled,
    )
    if isinstance(action, cr.SkipAction):
        return "idle_skip"
    if isinstance(action, cr.RemediateAction):
        return "dispatch_remediate"
    if isinstance(action, cr.EscalateProtectedAction):
        return "dispatch_escalate_protected"
    return "dispatch_review"


def _write_status(work_dir: Path, payload: dict[str, Any]) -> None:
    work_dir.mkdir(parents=True, exist_ok=True)
    tmp = work_dir / f"status.json.{os.getpid()}.{threading.get_ident()}.tmp"
    dst = work_dir / "status.json"
    tmp.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    tmp.replace(dst)


class ActiveJobTracker:
    """Thread-safe tracker writing live `in_flight` phases to `status.json` and GitHub commit statuses."""

    def __init__(self, work_dir: Path, recent_results: deque[dict[str, Any]], *, dry_run: bool = False) -> None:
        self._work_dir = work_dir
        self._recent = recent_results
        self._dry_run = dry_run
        self._lock = threading.Lock()
        self._jobs: dict[tuple[str, int], dict[str, Any]] = {}

    def flush(self, *, mode: str = "daemon") -> None:
        if self._dry_run:
            return
        with self._lock:
            payload = {
                "timestamp": _now_iso(),
                "pid": os.getpid(),
                "mode": mode,
                "in_flight": list(self._jobs.values()),
                "recent_results": list(self._recent),
            }
            try:
                _write_status(self._work_dir, payload)
            except OSError as exc:
                log(f"status.json write error: {exc}", err=True)

    def start_job(self, item: FleetWorkItem) -> None:
        key = (item.key.repo_slug.lower(), item.key.pr_number)
        if item.key.stage == "remediate":
            phase_desc = f"Remediating via {item.provider} (starting)"
        elif item.key.stage == "escalate_protected":
            phase_desc = "Escalating protected-path PR"
        else:
            phase_desc = f"Reviewing via {item.provider} (starting)"
        with self._lock:
            self._jobs[key] = {
                "repo": item.key.repo_slug,
                "pr": item.key.pr_number,
                "stage": item.key.stage,
                "provider": item.provider,
                "phase": "starting",
                "phase_desc": phase_desc,
                "head_sha": item.snapshot.head_sha if item.snapshot else "",
                "started_at": _now_iso(),
                "updated_at": _now_iso(),
            }
        self.flush()

    def update_phase(self, item: FleetWorkItem, phase: str, head_sha: str, desc: str) -> None:
        key = (item.key.repo_slug.lower(), item.key.pr_number)
        with self._lock:
            entry = self._jobs.get(key)
            if entry is not None:
                entry["phase"] = phase
                entry["phase_desc"] = desc
                if head_sha:
                    entry["head_sha"] = head_sha
                entry["updated_at"] = _now_iso()
        self.flush()
        if not self._dry_run and head_sha and desc:
            try:
                cr.post_commit_status(item.target.repo, head_sha, "pending", desc[:140])
            except Exception as exc:  # noqa: BLE001
                log(f"{item.target.repo}#{item.key.pr_number}: pending status update error: {exc}", err=True)

    def finish_job(self, item: FleetWorkItem, result: dict[str, Any]) -> None:
        key = (item.key.repo_slug.lower(), item.key.pr_number)
        with self._lock:
            self._jobs.pop(key, None)
            self._recent.appendleft({**result, "finished_at": _now_iso()})
        self.flush()


def _execute_review_item(
    item: FleetWorkItem,
    cfg: WatchConfig,
    work_dir: Path,
    slot_pool: ProviderSlotPool,
    *,
    stop_event: threading.Event | None = None,
    tracker: ActiveJobTracker | None = None,
) -> tuple[dict[str, Any], bool]:
    """Execute one read-only checkout Stage 1 review item inside a worker thread. Returns (result_dict, transient_err)."""
    target = item.target
    pr_num = item.key.pr_number
    locks_dir = work_dir / "locks"
    need_status_recovery = False

    def _on_phase(phase: str, sha: str, desc: str) -> None:
        if tracker is not None:
            tracker.update_phase(item, phase, sha, desc)

    try:
        with slot_pool.try_acquire(item.provider) as slot:
            if slot is None:
                return {"repo": target.repo, "pr": pr_num, "stage": "review", "status": "slot_busy"}, False
            if stop_event is not None and stop_event.is_set():
                return {"repo": target.repo, "pr": pr_num, "stage": "review", "status": "interrupted"}, False
            pr_start = time.monotonic()
            try:
                log(f"{target.repo}#{pr_num}: starting read-only {item.provider} review ({item.reason})")
                code = cr.review_pr(
                    pr_num,
                    None,
                    base=target.base,
                    config_dir=None,
                    dry_run=False,
                    reviewer_mode="auto",
                    repo_slug=target.repo,
                    expected_owner=cfg.owner,
                    apply_labels=True,
                    extra_rule_files=list(target.extra_rule_files),
                    extra_prompt_text=target.prompt_text,
                    claude_model=target.claude_model,
                    claude_effort=target.claude_effort,
                    gemini_model=target.gemini_model,
                    review_map_override=target.review_map,
                    lock_dir=locks_dir,
                    work_dir=work_dir,
                    shutdown_event=stop_event,
                    phase_cb=_on_phase,
                )
                elapsed = round(time.monotonic() - pr_start, 1)
                if code == 0:
                    log(f"{target.repo}#{pr_num}: review done via {item.provider} in {elapsed}s")
                    return (
                        {
                            "repo": target.repo,
                            "pr": pr_num,
                            "stage": "review",
                            "status": "reviewed",
                            "reviewer": item.provider,
                            "duration_s": elapsed,
                        },
                        False,
                    )
                if code == cr.INTERRUPTED_EXIT_CODE:
                    need_status_recovery = True
                    log(f"{target.repo}#{pr_num}: review interrupted by shutdown after {elapsed}s")
                    return (
                        {
                            "repo": target.repo,
                            "pr": pr_num,
                            "stage": "review",
                            "status": "interrupted",
                            "reviewer": item.provider,
                            "duration_s": elapsed,
                        },
                        False,
                    )
                need_status_recovery = True
                log(f"{target.repo}#{pr_num}: review failed via {item.provider} in {elapsed}s", err=True)
                return (
                    {
                        "repo": target.repo,
                        "pr": pr_num,
                        "stage": "review",
                        "status": "failed",
                        "reviewer": item.provider,
                        "duration_s": elapsed,
                    },
                    False,
                )
            except Exception as exc:  # noqa: BLE001
                need_status_recovery = True
                if stop_event is not None and stop_event.is_set():
                    return {"repo": target.repo, "pr": pr_num, "stage": "review", "status": "interrupted"}, False
                log(f"{target.repo}#{pr_num}: review error: {exc}", err=True)
                return {"repo": target.repo, "pr": pr_num, "stage": "review", "status": "error"}, True
    finally:
        if need_status_recovery:
            try:
                cr.sync_thread_status(pr_num, repo_slug=target.repo, base=target.base, expected_owner=cfg.owner)
            except Exception:  # noqa: BLE001
                pass


def _execute_remediate_item(
    item: FleetWorkItem,
    cfg: WatchConfig,
    work_dir: Path,
    slot_pool: ProviderSlotPool,
    *,
    local_checkouts: dict[str, Path] | None = None,
    stop_event: threading.Event | None = None,
    tracker: ActiveJobTracker | None = None,
) -> tuple[dict[str, Any], bool]:
    """Execute one Stage-2 author remediation or protected-path escalation inside a worker thread."""
    target = item.target
    pr_num = item.key.pr_number
    locks_dir = work_dir / "locks"
    policy = target.to_policy(owner=cfg.owner, lock_dir=locks_dir, default_remediate=cfg.remediate)
    need_status_recovery = False

    def _on_phase(phase: str, sha: str, desc: str) -> None:
        if tracker is not None:
            tracker.update_phase(item, phase, sha, desc)

    try:
        with contextlib.ExitStack() as stack:
            if item.key.stage == "remediate":
                rem_slot = stack.enter_context(slot_pool.try_acquire_remediation())
                if rem_slot is None:
                    return {
                        "repo": target.repo,
                        "pr": pr_num,
                        "stage": "remediate",
                        "status": "slot_busy",
                    }, False
                prov_slot = stack.enter_context(slot_pool.try_acquire(item.provider))
                if prov_slot is None:
                    return {
                        "repo": target.repo,
                        "pr": pr_num,
                        "stage": "remediate",
                        "status": "slot_busy",
                    }, False
            if stop_event is not None and stop_event.is_set():
                return {
                    "repo": target.repo,
                    "pr": pr_num,
                    "stage": item.key.stage,
                    "status": "interrupted",
                }, False
            pr_start = time.monotonic()
            local_repo = (local_checkouts or {}).get(target.repo.lower())
            try:
                log(f"{target.repo}#{pr_num}: starting {item.key.stage} via {item.provider} ({item.reason})")
                outcome = cr.remediate_pr(
                    pr_num,
                    policy,
                    local_repo=local_repo,
                    work_dir=work_dir,
                    apply_labels=True,
                    dry_run=False,
                    only_escalate_protected=(item.key.stage == "escalate_protected"),
                    shutdown_event=stop_event,
                    phase_cb=_on_phase,
                )
                elapsed = round(time.monotonic() - pr_start, 1)
                if outcome.status == "interrupted":
                    need_status_recovery = True
                    log(f"{target.repo}#{pr_num}: remediation interrupted by shutdown after {elapsed}s")
                elif outcome.status in ("failed", "check_failed"):
                    need_status_recovery = True
                    log(
                        f"{target.repo}#{pr_num}: remediation {outcome.status} via {item.provider} "
                        f"in {elapsed}s ({outcome.detail})",
                        err=True,
                    )
                else:
                    log(
                        f"{target.repo}#{pr_num}: {outcome.status} via {item.provider} in {elapsed}s"
                        + (f" ({outcome.commit_sha[:7]})" if outcome.commit_sha else "")
                    )
                return (
                    {
                        "repo": target.repo,
                        "pr": pr_num,
                        "stage": "remediate",
                        "status": outcome.status,
                        "author": item.provider,
                        "duration_s": elapsed,
                        **({"commit_sha": outcome.commit_sha[:12]} if outcome.commit_sha else {}),
                    },
                    False,
                )
            except Exception as exc:  # noqa: BLE001
                need_status_recovery = True
                if stop_event is not None and stop_event.is_set():
                    return {
                        "repo": target.repo,
                        "pr": pr_num,
                        "stage": "remediate",
                        "status": "interrupted",
                    }, False
                log(f"{target.repo}#{pr_num}: remediation error: {exc}", err=True)
                return {"repo": target.repo, "pr": pr_num, "stage": "remediate", "status": "error"}, True
    finally:
        if need_status_recovery:
            try:
                cr.sync_thread_status(pr_num, repo_slug=target.repo, base=target.base, expected_owner=cfg.owner)
            except Exception:  # noqa: BLE001
                pass


def _execute_work_item(
    item: FleetWorkItem,
    cfg: WatchConfig,
    work_dir: Path,
    slot_pool: ProviderSlotPool,
    *,
    local_checkouts: dict[str, Path] | None = None,
    stop_event: threading.Event | None = None,
    tracker: ActiveJobTracker | None = None,
) -> tuple[dict[str, Any], bool]:
    if item.key.stage in ("remediate", "escalate_protected"):
        return _execute_remediate_item(
            item,
            cfg,
            work_dir,
            slot_pool,
            local_checkouts=local_checkouts,
            stop_event=stop_event,
            tracker=tracker,
        )
    return _execute_review_item(
        item,
        cfg,
        work_dir,
        slot_pool,
        stop_event=stop_event,
        tracker=tracker,
    )


def _discover_remediation_items(
    cfg: WatchConfig,
    work_dir: Path,
    *,
    scheduler: WorkScheduler | None = None,
    only_repo: str | None = None,
) -> tuple[list[FleetWorkItem], list[dict[str, Any]], list[str], int]:
    """Discover Stage-2 remediation and protected-path escalation candidates with batched clean-PR filtering."""
    if not cfg.any_remediate_enabled():
        return [], [], [], 0
    locks_dir = work_dir / "locks"
    work_items: list[FleetWorkItem] = []
    early_results: list[dict[str, Any]] = []
    discovery_errors: list[str] = []

    try:
        raw_candidates = discover_remediation_candidates(cfg, only_repo=only_repo)
    except Exception as exc:  # noqa: BLE001
        log(f"remediation candidate search error: {exc}", err=True)
        discovery_errors.append(f"remediation_search: {exc}")
        return [], [], discovery_errors, 0

    if not raw_candidates:
        return [], [], [], 0

    # Batch-check thread counts & status first so already-green READY PRs cost 1/25th of a query.
    batch_info = _batch_fetch_reviewed_thread_counts(
        [(t.repo, num) for t, num in raw_candidates],
        expected_owner=cfg.owner,
    )
    actionable_candidates = 0
    for target, pr_num in raw_candidates:
        if scheduler is not None and scheduler.is_in_flight(target.repo, pr_num):
            continue
        binfo = batch_info.get((target.repo.lower(), pr_num))
        if binfo is not None:
            unresolved, st_state, _, trusted_posted = binfo
            if unresolved == 0 and st_state == "success" and trusted_posted:
                continue
        actionable_candidates += 1
        policy = target.to_policy(owner=cfg.owner, lock_dir=locks_dir, default_remediate=cfg.remediate)
        try:
            snap = cr.fetch_pr_snapshot(target.repo, pr_num, expected_owner=cfg.owner)
        except Exception as exc:  # noqa: BLE001
            log(f"{target.repo}#{pr_num}: failed to fetch remediation snapshot: {exc}", err=True)
            early_results.append({"repo": target.repo, "pr": pr_num, "stage": "remediate", "status": "fetch_error"})
            continue
        disp = plan_daemon_dispatch(scheduler, snap, policy, remediate_enabled=True) if scheduler is not None else None
        action = cr.plan_pr_action(snap, policy, allow_failed=False, remediate_enabled=True)
        if disp == "in_flight_skip":
            continue
        if isinstance(action, cr.EscalateProtectedAction):
            work_items.append(
                FleetWorkItem(
                    key=WorkKey(repo_slug=target.repo, pr_number=pr_num, stage="escalate_protected"),
                    target=target,
                    provider=action.author,
                    reason=action.reason,
                    snapshot=snap,
                )
            )
        elif isinstance(action, cr.RemediateAction):
            work_items.append(
                FleetWorkItem(
                    key=WorkKey(repo_slug=target.repo, pr_number=pr_num, stage="remediate"),
                    target=target,
                    provider=action.author,
                    reason=action.reason,
                    snapshot=snap,
                )
            )
    return work_items, early_results, discovery_errors, actionable_candidates


def _discover_review_items(
    cfg: WatchConfig,
    work_dir: Path,
    *,
    scheduler: WorkScheduler | None = None,
    only_repo: str | None = None,
) -> tuple[list[FleetWorkItem], list[dict[str, Any]], list[str], int]:
    """Discover and route Stage 1 review candidates via `fetch_pr_snapshot`, `plan_pr_action`, and `plan_daemon_dispatch`."""
    locks_dir = work_dir / "locks"
    work_items: list[FleetWorkItem] = []
    early_results: list[dict[str, Any]] = []
    discovery_errors: list[str] = []

    try:
        raw_rev_candidates = discover_candidate_prs(cfg, only_repo=only_repo)
    except Exception as exc:  # noqa: BLE001
        log(f"candidate search error: {exc}", err=True)
        discovery_errors.append(f"review_search: {exc}")
        raw_rev_candidates = []

    for target, pr_num in raw_rev_candidates:
        if scheduler is not None and scheduler.is_in_flight(target.repo, pr_num):
            continue
        policy = target.to_policy(owner=cfg.owner, lock_dir=locks_dir)
        try:
            snap = cr.fetch_pr_snapshot(target.repo, pr_num, expected_owner=cfg.owner)
        except Exception as exc:  # noqa: BLE001
            log(f"{target.repo}#{pr_num}: failed to fetch PR snapshot: {exc}", err=True)
            early_results.append({"repo": target.repo, "pr": pr_num, "stage": "review", "status": "fetch_error"})
            continue
        disp = plan_daemon_dispatch(scheduler, snap, policy) if scheduler is not None else None
        action = cr.plan_pr_action(snap, policy, allow_failed=False)
        if (disp is not None and disp != "dispatch_review") or isinstance(action, cr.SkipAction):
            reason = action.reason if isinstance(action, cr.SkipAction) else (disp or "skipped")
            log(f"{target.repo}#{pr_num}: skip ({reason})")
            early_results.append(
                {"repo": target.repo, "pr": pr_num, "stage": "review", "status": "skipped", "reason": reason}
            )
            continue
        work_items.append(
            FleetWorkItem(
                key=WorkKey(repo_slug=target.repo, pr_number=pr_num, stage="review"),
                target=target,
                provider=action.reviewer,
                reason=action.reason,
                snapshot=snap,
            )
        )

    return work_items, early_results, discovery_errors, len(raw_rev_candidates)


def run_tick(
    cfg: WatchConfig,
    work_dir: Path,
    *,
    only_repo: str | None = None,
    dry_run: bool = False,
    sync_threads: bool = True,
) -> dict[str, Any]:
    """Run one bounded-parallel discovery and zero-tool review pass (`--once`)."""
    started = time.monotonic()
    summary: dict[str, Any] = {
        "timestamp": _now_iso(),
        "candidates": 0,
        "reviewed": 0,
        "skipped": 0,
        "failed": 0,
        "thread_statuses_updated": 0,
        "dry_run": dry_run,
        "results": [],
    }

    def _run_thread_sync() -> int:
        try:
            with watcher_lock(work_dir, "thread-sync.lock"):
                return sync_open_pr_thread_statuses(cfg, work_dir=work_dir, only_repo=only_repo, dry_run=dry_run)
        except cr.LockBusyError:
            log("tick: skipped thread status sync (another sync holds thread-sync.lock)")
            return 0
        except Exception as exc:  # noqa: BLE001
            log(f"tick: thread status sync error: {exc}", err=True)
            summary["thread_status_sync_error"] = str(exc)
            return 0

    scheduler = WorkScheduler(cfg.budget)
    work_items, early_results, disc_errors, rev_cnt = _discover_review_items(
        cfg, work_dir, scheduler=scheduler, only_repo=only_repo
    )
    rem_items, rem_early, rem_errors, rem_cnt = _discover_remediation_items(
        cfg, work_dir, scheduler=scheduler, only_repo=only_repo
    )
    work_items.extend(rem_items)
    early_results.extend(rem_early)
    disc_errors.extend(rem_errors)
    if disc_errors:
        summary["discovery_errors"] = disc_errors
    summary["candidates"] = rev_cnt + rem_cnt
    summary["remediated"] = 0
    summary["escalated"] = 0
    for er in early_results:
        if er["status"] == "skipped":
            summary["skipped"] += 1
        else:
            summary["failed"] += 1
        summary["results"].append(er)

    if not work_items and (rev_cnt + rem_cnt) == 0:
        log(f"tick: 0 actionable PRs across {len(cfg.repos)} configured repo(s)")
    else:
        if sync_threads:
            summary["thread_statuses_updated"] += _run_thread_sync()

        admitted = scheduler.select_dispatchable(
            work_items,
            now_monotonic=time.monotonic(),
            max_total=cfg.max_reviews_per_tick,
        )
        if len(admitted) < len(work_items):
            log(f"tick: dispatching {len(admitted)}/{len(work_items)} queued item(s) within tick budget")

        if dry_run:
            for item in admitted:
                if item.key.stage == "escalate_protected":
                    log(f"{item.target.repo}#{item.key.pr_number}: would escalate protected paths ({item.reason})")
                    summary["escalated"] += 1
                    summary["results"].append(
                        {
                            "repo": item.target.repo,
                            "pr": item.key.pr_number,
                            "stage": "remediate",
                            "status": "would_escalate_protected",
                            "author": item.provider,
                        }
                    )
                elif item.key.stage == "remediate":
                    log(f"{item.target.repo}#{item.key.pr_number}: would remediate via {item.provider} ({item.reason})")
                    summary["remediated"] += 1
                    summary["results"].append(
                        {
                            "repo": item.target.repo,
                            "pr": item.key.pr_number,
                            "stage": "remediate",
                            "status": "would_remediate",
                            "author": item.provider,
                        }
                    )
                else:
                    model_name = (
                        cr.selected_claude_model(override=item.target.claude_model)
                        if item.provider == "claude"
                        else cr.selected_gemini_model(override=item.target.gemini_model)
                    )
                    log(f"{item.target.repo}#{item.key.pr_number}: would review via {item.provider} ({model_name}; {item.reason})")
                    summary["reviewed"] += 1
                    summary["results"].append(
                        {
                            "repo": item.target.repo,
                            "pr": item.key.pr_number,
                            "stage": "review",
                            "status": "would_review",
                            "reviewer": item.provider,
                        }
                    )
        elif admitted:
            local_checkouts = discover_local_checkouts(cfg.local_roots) if cfg.any_remediate_enabled() else {}
            slot_pool = ProviderSlotPool(work_dir / "locks", cfg.budget)
            with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, len(admitted))) as pool:
                fut_map = {
                    pool.submit(
                        _execute_work_item,
                        item,
                        cfg,
                        work_dir,
                        slot_pool,
                        local_checkouts=local_checkouts,
                    ): item
                    for item in admitted
                }
                for fut in concurrent.futures.as_completed(fut_map):
                    res, _ = fut.result()
                    summary["results"].append(res)
                    st = res.get("status")
                    if st == "reviewed":
                        summary["reviewed"] += 1
                    elif st == "remediated":
                        summary["remediated"] += 1
                    elif st in ("escalated_protected", "escalated"):
                        summary["escalated"] += 1
                    elif st in ("skipped", "slot_busy"):
                        summary["skipped"] += 1
                    else:
                        summary["failed"] += 1

    if sync_threads:
        summary["thread_statuses_updated"] += _run_thread_sync()
    summary["duration_s"] = round(time.monotonic() - started, 2)
    if not dry_run:
        _write_status(work_dir, summary)
    return summary


def run_daemon(
    cfg: WatchConfig,
    work_dir: Path,
    *,
    interval_s: int,
    thread_sync_interval_s: int,
    only_repo: str | None = None,
    dry_run: bool = False,
    no_thread_sync: bool = False,
) -> int:
    """Non-blocking continuous fleet supervisor dispatching read-only reviews across provider slots."""
    stop_event = threading.Event()
    if not dry_run:
        swept = cr.sweep_stale_checkouts(work_dir)
        if swept:
            log(f"cleaned {swept} stale checkout director{'y' if swept == 1 else 'ies'} under {work_dir / 'checkouts'}")
        swept_rem = cr.sweep_stale_remediations(work_dir)
        if swept_rem:
            log(
                f"cleaned {swept_rem} stale remediation director{'y' if swept_rem == 1 else 'ies'} "
                f"under {work_dir / 'remediate'}"
            )

    def _handle_stop(signum, _frame):
        log(f"received signal {signum}; draining active jobs and shutting down")
        stop_event.set()

    signal.signal(signal.SIGTERM, _handle_stop)
    signal.signal(signal.SIGINT, _handle_stop)

    sync_thread: threading.Thread | None = None
    if not no_thread_sync:

        def _thread_sync_loop() -> None:
            while not stop_event.is_set():
                try:
                    with watcher_lock(work_dir, "thread-sync.lock"):
                        sync_open_pr_thread_statuses(cfg, work_dir=work_dir, only_repo=only_repo, dry_run=dry_run)
                except cr.LockBusyError:
                    pass
                except Exception as exc:  # noqa: BLE001
                    log(f"background thread status sync error: {exc}", err=True)
                stop_event.wait(thread_sync_interval_s)

        sync_thread = threading.Thread(
            target=_thread_sync_loop, name="cross-review-thread-sync", daemon=True
        )
        sync_thread.start()

    scheduler = WorkScheduler(cfg.budget)
    slot_pool = ProviderSlotPool(work_dir / "locks", cfg.budget)
    recent_results: deque[dict[str, Any]] = deque(maxlen=50)
    tracker = ActiveJobTracker(work_dir, recent_results, dry_run=dry_run)
    active_futures: dict[concurrent.futures.Future, FleetWorkItem] = {}

    local_checkouts = discover_local_checkouts(cfg.local_roots) if cfg.any_remediate_enabled() else {}
    rem_mode_note = (
        f", remediate=on(max={cfg.budget.max_remediations}, local_checkouts={len(local_checkouts)})"
        if cfg.any_remediate_enabled()
        else ", remediate=off"
    )
    log(
        f"watcher daemon starting: {len(cfg.repos)} repo(s), "
        f"workers={cfg.budget.max_workers}, per_provider={cfg.budget.max_per_provider}"
        f"{rem_mode_note}, interval={interval_s}s"
    )

    with concurrent.futures.ThreadPoolExecutor(max_workers=cfg.budget.max_workers) as executor:
        next_poll_at = 0.0

        while not stop_event.is_set():
            now = time.monotonic()

            done_futs = [f for f in active_futures if f.done()]
            for fut in done_futs:
                item = active_futures.pop(fut)
                try:
                    res, transient_err = fut.result()
                except Exception as exc:  # noqa: BLE001
                    log(f"{item.target.repo}#{item.key.pr_number}: worker crash: {exc}", err=True)
                    res = {
                        "repo": item.target.repo,
                        "pr": item.key.pr_number,
                        "stage": item.key.stage,
                        "status": "error",
                    }
                    transient_err = True
                scheduler.mark_finished(item, transient_error=transient_err, now_monotonic=now)
                tracker.finish_job(item, res)

            if now >= next_poll_at:
                try:
                    work_items, _, _, _ = _discover_review_items(
                        cfg,
                        work_dir,
                        scheduler=scheduler,
                        only_repo=only_repo,
                    )
                    rem_items, _, _, _ = _discover_remediation_items(
                        cfg,
                        work_dir,
                        scheduler=scheduler,
                        only_repo=only_repo,
                    )
                    work_items.extend(rem_items)
                    if rem_items and cfg.local_roots:
                        local_checkouts = discover_local_checkouts(cfg.local_roots)
                    admitted = scheduler.select_dispatchable(work_items, now_monotonic=now)
                    for item in admitted:
                        if dry_run:
                            log(
                                f"dry-run: would dispatch {item.key.stage} for "
                                f"{item.target.repo}#{item.key.pr_number} via {item.provider}"
                            )
                            continue
                        scheduler.mark_started(item)
                        tracker.start_job(item)
                        fut = executor.submit(
                            _execute_work_item,
                            item,
                            cfg,
                            work_dir,
                            slot_pool,
                            local_checkouts=local_checkouts,
                            stop_event=stop_event,
                            tracker=tracker,
                        )
                        active_futures[fut] = item
                except Exception as exc:  # noqa: BLE001
                    log(f"daemon discovery error: {exc}", err=True)

                next_poll_at = time.monotonic() + interval_s
                tracker.flush(mode="daemon")

            wait_s = max(0.5, next_poll_at - time.monotonic())
            if active_futures:
                concurrent.futures.wait(
                    list(active_futures.keys()),
                    timeout=min(wait_s, 5.0),
                    return_when=concurrent.futures.FIRST_COMPLETED,
                )
            else:
                stop_event.wait(wait_s)

        if active_futures:
            log(f"waiting up to 1440s for {len(active_futures)} in-flight worker(s) to finish cleanly")
            concurrent.futures.wait(list(active_futures.keys()), timeout=1440)
            drain_now = time.monotonic()
            for fut, item in list(active_futures.items()):
                if fut.done():
                    active_futures.pop(fut, None)
                    try:
                        res, transient_err = fut.result()
                    except Exception:  # noqa: BLE001
                        res = {
                            "repo": item.target.repo,
                            "pr": item.key.pr_number,
                            "stage": item.key.stage,
                            "status": "interrupted",
                        }
                        transient_err = False
                    scheduler.mark_finished(item, transient_error=transient_err, now_monotonic=drain_now)
                    tracker.finish_job(item, res)

    tracker.flush(mode="daemon_stopped")
    if sync_thread is not None:
        sync_thread.join(timeout=5)
    log("watcher daemon stopped cleanly")
    return 0


def default_work_dir(cfg_path: Path | None = None) -> Path:
    if os.environ.get("CROSS_REVIEW_WORK_DIR"):
        return Path(os.environ["CROSS_REVIEW_WORK_DIR"])
    if cfg_path is not None:
        try:
            if cfg_path.resolve().is_relative_to(Path("/etc")):
                return Path("/var/cache/cross-review")
        except (OSError, ValueError):
            pass
    xdg = os.environ.get("XDG_CACHE_HOME")
    if xdg:
        return Path(xdg) / "project-harness-cross-review"
    return Path.home() / ".cache" / "project-harness-cross-review"


def _parse_iso_utc(raw: str) -> dt.datetime | None:
    s = (raw or "").strip()
    if not s:
        return None
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        return dt.datetime.fromisoformat(s)
    except ValueError:
        return None


def _fmt_elapsed(seconds: int | float | None) -> str:
    if seconds is None or seconds < 0:
        return "-"
    total = int(round(seconds))
    mins, secs = divmod(total, 60)
    hrs, mins = divmod(mins, 60)
    if hrs > 0:
        return f"{hrs}h{mins:02d}m{secs:02d}s"
    if mins > 0:
        return f"{mins}m{secs:02d}s"
    return f"{secs}s"


def _read_proc_apparmor(pid: int | str = "self") -> str:
    attr_path = Path(f"/proc/{pid}/attr/current")
    if not attr_path.is_file():
        return "unavailable"
    try:
        return attr_path.read_text(encoding="utf-8", errors="replace").strip() or "unknown"
    except OSError:
        return "unreadable"


def _read_proc_no_new_privs(pid: int | str = "self") -> int | None:
    status_path = Path(f"/proc/{pid}/status")
    if not status_path.is_file():
        return None
    try:
        for line in status_path.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.startswith("NoNewPrivs:"):
                return int(line.split(":", 1)[1].strip())
    except (OSError, ValueError):
        return None
    return None


def _query_systemd_unit(*, user_scope: bool) -> dict[str, Any] | None:
    cmd = ["systemctl"]
    if user_scope:
        cmd.append("--user")
    cmd.extend(
        [
            "show",
            "cross-review-watch.service",
            "--property=ActiveState,MainPID,KillMode,LoadState",
        ]
    )
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=5, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    kv: dict[str, str] = {}
    for ln in proc.stdout.splitlines():
        if "=" in ln:
            k, v = ln.split("=", 1)
            kv[k.strip()] = v.strip()
    if not kv or kv.get("LoadState") == "not-found":
        return None
    try:
        pid = int(kv.get("MainPID") or "0")
    except ValueError:
        pid = 0
    return {
        "scope": "user" if user_scope else "system",
        "systemd_state": kv.get("ActiveState") or "unknown",
        "main_pid": pid,
        "kill_mode": kv.get("KillMode") or "",
        "apparmor": _read_proc_apparmor(pid) if pid > 0 else "unavailable",
    }


def _inspect_systemd_daemon() -> dict[str, Any]:
    fallback: dict[str, Any] = {
        "scope": "",
        "systemd_state": "unknown",
        "main_pid": 0,
        "kill_mode": "",
        "apparmor": "unavailable",
    }
    if not shutil.which("systemctl"):
        return fallback
    user_info = _query_systemd_unit(user_scope=True)
    if user_info and user_info["systemd_state"] == "active":
        return user_info
    sys_info = _query_systemd_unit(user_scope=False)
    if sys_info and sys_info["systemd_state"] == "active":
        return sys_info
    if user_info:
        return user_info
    if sys_info:
        return sys_info
    fallback["systemd_state"] = "not-installed"
    return fallback


def _provider_slot_usage(
    locks_dir: Path,
    budget: SchedulerBudget,
    *,
    include_remediate: bool = False,
) -> dict[str, dict[str, int]]:
    out: dict[str, dict[str, int]] = {}
    for prov in ("claude", "gemini"):
        busy = 0
        for idx in range(budget.max_per_provider):
            if _is_lock_held(locks_dir / f"slot-{prov}-{idx}.lock"):
                busy += 1
        out[prov] = {"busy": busy, "capacity": budget.max_per_provider}
    if include_remediate:
        rem_busy = 0
        for idx in range(budget.max_remediations):
            if _is_lock_held(locks_dir / f"slot-remediate-{idx}.lock"):
                rem_busy += 1
        out["remediate"] = {"busy": rem_busy, "capacity": budget.max_remediations}
    return out


def _batch_fetch_reviewed_thread_counts(
    prs: list[tuple[str, int]],
    *,
    expected_owner: str | None = None,
) -> dict[tuple[str, int], tuple[int, str, str, bool]]:
    """Fetch `(unresolved_threads, status_state, status_desc, trusted_review_posted)` in 1 GraphQL query per chunk."""
    if not prs:
        return {}
    out: dict[tuple[str, int], tuple[int, str, str, bool]] = {}
    for start in range(0, len(prs), 25):
        chunk = prs[start : start + 25]
        fields: list[str] = []
        alias_map: dict[str, tuple[str, int]] = {}
        for idx, (slug, num) in enumerate(chunk):
            owner, name = slug.split("/", 1)
            alias = f"p{idx}"
            alias_map[alias] = (slug.lower(), num)
            fields.append(
                f'{alias}: repository(owner: {json.dumps(owner)}, name: {json.dumps(name)}) {{ '
                f"pullRequest(number: {num}) {{ "
                "reviewThreads(first: 100) { nodes { isResolved } } "
                "timelineItems(last: 30, itemTypes: [UNLABELED_EVENT]) { nodes { ... on UnlabeledEvent { createdAt label { name } } } } "
                "reviews(last: 30) { nodes { body state submittedAt author { login } } } "
                f'commits(last: 1) {{ nodes {{ commit {{ status {{ context(name: {json.dumps(cr.THREAD_STATUS_CONTEXT)}) {{ state description }} }} }} }} }} '
                "} }"
            )
        query = "query { " + " ".join(fields) + " }"
        try:
            data = cr._graphql(query)
        except Exception:  # noqa: BLE001
            continue
        for alias, key in alias_map.items():
            pr_node = ((data.get(alias) or {}).get("pullRequest")) or {}
            t_nodes = ((pr_node.get("reviewThreads") or {}).get("nodes")) or []
            unresolved = sum(1 for t in t_nodes if isinstance(t, dict) and not t.get("isResolved"))
            unlabeled_evs = ((pr_node.get("timelineItems") or {}).get("nodes")) or []
            last_unlabeled = max(
                (
                    str(ev.get("createdAt") or "")
                    for ev in unlabeled_evs
                    if isinstance(ev, dict) and ((ev.get("label") or {}).get("name") in cr.STOP_LABELS)
                ),
                default="",
            )
            revs_raw = [r for r in (((pr_node.get("reviews") or {}).get("nodes")) or []) if isinstance(r, dict)]
            eff_owner = expected_owner or key[0].split("/", 1)[0]
            trusted_posted = any(
                cr._is_trusted_posted_review(r, expected_owner=eff_owner, since_ts=last_unlabeled)[0]
                for r in revs_raw
            )
            st_state, st_desc = "", ""
            c_nodes = ((pr_node.get("commits") or {}).get("nodes")) or []
            if c_nodes:
                ctx = ((((c_nodes[0] or {}).get("commit") or {}).get("status") or {}).get("context")) or {}
                if isinstance(ctx, dict) and ctx.get("state"):
                    st_state = str(ctx["state"]).lower()
                    st_desc = str(ctx.get("description") or "")
            out[key] = (unresolved, st_state, st_desc, trusted_posted)
    return out


def _find_split_brain_workflows(cfg: WatchConfig) -> tuple[list[str], str]:
    """Check all watched repos in batched GraphQL queries for active `.github/workflows/cross-review.yml`."""
    conflicting: list[str] = []
    for start in range(0, len(cfg.repos), 25):
        chunk = cfg.repos[start : start + 25]
        fields: list[str] = []
        alias_map: dict[str, str] = {}
        for idx, target in enumerate(chunk):
            owner, name = target.repo.split("/", 1)
            alias = f"r{idx}"
            alias_map[alias] = target.repo
            expr = f"{target.base}:.github/workflows/cross-review.yml"
            fields.append(
                f'{alias}: repository(owner: {json.dumps(owner)}, name: {json.dumps(name)}) {{ '
                f'wf: object(expression: {json.dumps(expr)}) {{ ... on Blob {{ text }} }} '
                "}"
            )
        query = "query { " + " ".join(fields) + " }"
        try:
            data = cr._graphql(query)
        except Exception as exc:  # noqa: BLE001
            return conflicting, str(exc)
        for alias, slug in alias_map.items():
            wf = (data.get(alias) or {}).get("wf")
            if isinstance(wf, dict):
                txt = str(wf.get("text") or "")
                if "pull_request" in txt:
                    conflicting.append(slug)
    return conflicting, ""


def collect_fleet_status(
    cfg: WatchConfig,
    work_dir: Path,
    *,
    only_repo: str | None = None,
    offline: bool = False,
) -> dict[str, Any]:
    """Build a read-only fleet snapshot combining local daemon locks, `status.json`, and open GitHub PRs."""
    now_dt = dt.datetime.now(dt.timezone.utc)
    locks_dir = work_dir / "locks"
    daemon_locked = _is_lock_held(work_dir / "watch-daemon.lock")
    once_locked = _is_lock_held(work_dir / "watch.lock")
    sysd = _inspect_systemd_daemon()
    status_data = _read_status_file(work_dir)
    remediate_enabled = cfg.any_remediate_enabled()
    slots = _provider_slot_usage(locks_dir, cfg.budget, include_remediate=remediate_enabled)

    in_flight: list[dict[str, Any]] = []
    in_flight_keys: set[tuple[str, int]] = set()
    for raw_job in status_data.get("in_flight") or []:
        if not isinstance(raw_job, dict):
            continue
        rslug = str(raw_job.get("repo") or "").strip()
        pr_num = raw_job.get("pr")
        if not rslug or not isinstance(pr_num, int):
            continue
        if only_repo and rslug.lower() != only_repo.lower():
            continue
        pr_locked = _is_pr_locked(locks_dir, rslug, pr_num)
        if not (daemon_locked or once_locked or pr_locked):
            continue
        started_str = str(raw_job.get("started_at") or "")
        started_dt = _parse_iso_utc(started_str)
        elapsed_s = round((now_dt - started_dt).total_seconds(), 1) if started_dt else None
        in_flight_keys.add((rslug.lower(), pr_num))
        in_flight.append(
            {
                "repo": rslug,
                "pr": pr_num,
                "stage": str(raw_job.get("stage") or "review"),
                "provider": str(raw_job.get("provider") or ""),
                "phase": str(raw_job.get("phase") or "running"),
                "phase_desc": str(raw_job.get("phase_desc") or ""),
                "started_at": started_str,
                "elapsed_s": elapsed_s,
                "url": f"https://github.com/{rslug}/pull/{pr_num}",
            }
        )

    queued: list[dict[str, Any]] = []
    queued_remediation: list[dict[str, Any]] = []
    escalated: list[dict[str, Any]] = []
    ready: list[dict[str, Any]] = []
    untracked: list[dict[str, Any]] = []
    github_error = ""

    if not offline:
        by_slug = cfg.by_slug()
        if only_repo:
            target_one = by_slug.get(only_repo.lower())
            if target_one is None:
                raise ValueError(f"--repo {only_repo!r} is not listed in config")
            by_slug = {only_repo.lower(): target_one}
            q = f"is:pr is:open draft:false repo:{target_one.repo} author:{cfg.owner}"
        else:
            q = f"is:pr is:open draft:false author:{cfg.owner}"
        try:
            encoded = urllib.parse.quote(q, safe="")
            raw = cr.gh(f"search/issues?q={encoded}&sort=updated&order=desc&per_page=100")
            items = (json.loads(raw) or {}).get("items") or []
            parsed_items: list[tuple[RepoTarget, int, list[str], str, str, str | None, dict[str, str]]] = []
            reviewed_pairs: list[tuple[str, int]] = []

            for item in items:
                slug = _slug_from_repository_url(str(item.get("repository_url") or ""))
                target = by_slug.get(slug.lower())
                if target is None:
                    continue
                num = item.get("number")
                if not isinstance(num, int) or num <= 0:
                    continue
                labels = sorted(
                    str(lbl.get("name") or "")
                    for lbl in (item.get("labels") or [])
                    if isinstance(lbl, dict) and lbl.get("name")
                )
                title = str(item.get("title") or "")
                url = str(item.get("html_url") or f"https://github.com/{target.repo}/pull/{num}")
                body = str(item.get("body") or "")
                mapping = dict(target.review_map or cfg.review_map or cr.DEFAULT_REVIEW_MAP)
                author_fam, _ = cr._author_family_from_body(body, mapping)

                if (target.repo.lower(), num) in in_flight_keys:
                    for job in in_flight:
                        if job["repo"].lower() == target.repo.lower() and job["pr"] == num:
                            job["title"] = title
                            job["labels"] = labels
                    continue

                if cr.LABEL in labels and cr.FAILED not in labels:
                    reviewed_pairs.append((target.repo, num))
                parsed_items.append((target, num, labels, title, url, author_fam, mapping))

            thread_info = _batch_fetch_reviewed_thread_counts(reviewed_pairs, expected_owner=cfg.owner)

            for target, num, labels, title, url, author_fam, mapping in parsed_items:
                label_set = set(labels)
                rec: dict[str, Any] = {
                    "repo": target.repo,
                    "pr": num,
                    "title": title,
                    "labels": labels,
                    "author_model": author_fam or "",
                    "url": url,
                }
                if cr.FAILED in label_set:
                    rec["blocker"] = cr.FAILED
                    escalated.append(rec)
                elif cr.LABEL in label_set:
                    info = thread_info.get((target.repo.lower(), num))
                    if info is None:
                        rec["blocker"] = "thread count unknown (GraphQL error)"
                        escalated.append(rec)
                    else:
                        unresolved, st_state, st_desc, trusted_posted = info
                        rec["unresolved_threads"] = unresolved
                        rec["trusted_review_posted"] = trusted_posted
                        if author_fam and not trusted_posted:
                            rec["blocker"] = "cross-reviewed with 0 reviews posted"
                            escalated.append(rec)
                        elif unresolved > 0 or st_state == "failure":
                            has_stage2_stop = any(lbl in label_set for lbl in cr.STAGE2_STOP_LABELS)
                            if (
                                cfg.is_remediate_enabled(target)
                                and author_fam
                                and trusted_posted
                                and not has_stage2_stop
                            ):
                                rec["next_stage"] = "remediate"
                                rec["provider"] = author_fam
                                rec["reason"] = (
                                    f"{unresolved} unresolved thread{'s' if unresolved != 1 else ''}"
                                    if unresolved > 0
                                    else (st_desc or "off-diff finding(s)")
                                )
                                queued_remediation.append(rec)
                            else:
                                if cr.REMEDIATION_FAILED in label_set:
                                    suffix = f" ({unresolved} unresolved)" if unresolved > 0 else ""
                                    rec["blocker"] = f"{cr.REMEDIATION_FAILED}{suffix}"
                                elif unresolved > 0:
                                    rec["blocker"] = f"{unresolved} unresolved thread{'s' if unresolved != 1 else ''}"
                                else:
                                    rec["blocker"] = st_desc or "cross-review/threads failing"
                                escalated.append(rec)
                        else:
                            ready.append(rec)
                elif author_fam is None:
                    untracked.append(rec)
                else:
                    rec["next_stage"] = "review"
                    rec["provider"] = mapping[author_fam]
                    queued.append(rec)
        except Exception as exc:  # noqa: BLE001
            github_error = str(exc)

    recent = [
        r
        for r in (status_data.get("recent_results") or [])
        if isinstance(r, dict) and (not only_repo or str(r.get("repo") or "").lower() == only_repo.lower())
    ][:10]

    return {
        "timestamp": _now_iso(),
        "daemon": {
            "running": daemon_locked or sysd["systemd_state"] == "active",
            "lock_held": daemon_locked,
            "systemd_state": sysd["systemd_state"],
            "main_pid": sysd["main_pid"],
            "kill_mode": sysd["kill_mode"],
            "apparmor": sysd["apparmor"],
            "last_status_at": str(status_data.get("timestamp") or ""),
            "remediate_enabled": remediate_enabled,
            "provider_slots": slots,
        },
        "in_flight": in_flight,
        "queued": queued,
        "queued_remediation": queued_remediation,
        "escalated": escalated,
        "ready": ready,
        "untracked": untracked,
        "recent_results": recent,
        **({"github_error": github_error} if github_error else {}),
    }


def format_fleet_status(report: dict[str, Any]) -> str:
    d = report["daemon"]
    state_word = "active" if d["running"] else "stopped"
    pid_part = f"pid {d['main_pid']}, " if d["main_pid"] else ""
    aa_part = f"apparmor={d['apparmor']}"
    slots = d["provider_slots"]
    slot_str = ", ".join(f"{k} {v['busy']}/{v['capacity']}" for k, v in sorted(slots.items()))
    poll_str = d["last_status_at"] or "never"
    lines = [
        f"DAEMON   {state_word} ({pid_part}{aa_part}) | slots: {slot_str} | last poll: {poll_str}"
    ]
    if report.get("github_error"):
        lines.append(f"GITHUB   offline/unavailable ({report['github_error']})")

    lines.append(f"IN FLIGHT ({len(report['in_flight'])})")
    if report["in_flight"]:
        for j in report["in_flight"]:
            ref = f"{j['repo']}#{j['pr']}"
            stage = str(j.get("stage") or "review")
            lines.append(
                f"  {ref:<32} {stage:<10} ({j['provider']})  {j['phase']:<10} {_fmt_elapsed(j['elapsed_s']):<8} {j['url']}"
            )
    else:
        lines.append("  none")

    lines.append(f"QUEUED FOR REVIEW ({len(report['queued'])})")
    if report["queued"]:
        for q in report["queued"]:
            ref = f"{q['repo']}#{q['pr']}"
            lines.append(f"  {ref:<32} review    ({q['provider']})  {q['url']}")
    else:
        lines.append("  none")

    qrem = report.get("queued_remediation") or []
    if qrem or d.get("remediate_enabled"):
        lines.append(f"QUEUED FOR REMEDIATION ({len(qrem)})")
        if qrem:
            for q in qrem:
                ref = f"{q['repo']}#{q['pr']}"
                reason = str(q.get("reason") or "")
                lines.append(f"  {ref:<32} remediate ({q['provider']})  {reason:<20} {q['url']}")
        else:
            lines.append("  none")

    lines.append(f"NEEDS AUTHOR / OPERATOR ({len(report['escalated'])})")
    if report["escalated"]:
        for e in report["escalated"]:
            ref = f"{e['repo']}#{e['pr']}"
            lines.append(f"  {ref:<32} {e['blocker']:<28} {e['url']}")
    else:
        lines.append("  none")

    lines.append(f"READY TO MERGE ({len(report['ready'])})")
    if report["ready"]:
        for r in report["ready"]:
            ref = f"{r['repo']}#{r['pr']}"
            lines.append(f"  {ref:<32} {r['title'][:42]:<42} {r['url']}")
    else:
        lines.append("  none")

    if report["recent_results"]:
        lines.append(f"RECENT (last {min(5, len(report['recent_results']))})")
        for rec in report["recent_results"][:5]:
            ref = f"{rec.get('repo', '?')}#{rec.get('pr', '?')}"
            dur = f" ({rec['duration_s']}s)" if "duration_s" in rec else ""
            lines.append(f"  {ref:<32} {rec.get('stage', 'review'):<9}  {rec.get('status', '?')}{dur}")

    return "\n".join(lines)


def run_doctor(cfg: WatchConfig, work_dir: Path, *, offline: bool = False) -> dict[str, Any]:
    """Run deterministic host, AppArmor, systemd unit, split-brain workflow, and reviewer CLI preflight."""
    del work_dir
    checks: list[dict[str, Any]] = []

    def _add(name: str, status: str, detail: str) -> None:
        checks.append({"name": name, "status": status, "detail": detail})

    if sys.platform == "linux":
        nnp = _read_proc_no_new_privs("self")
        aa = _read_proc_apparmor("self")
        if "unprivileged_userns" in aa:
            _add("process_apparmor", "fail", f"confined by AppArmor '{aa}'")
        else:
            _add("process_apparmor", "ok", f"AppArmor profile='{aa}', NoNewPrivs={nnp}")

        sysd = _inspect_systemd_daemon()
        if sysd["systemd_state"] == "active" and sysd["main_pid"] > 0:
            if "unprivileged_userns" in sysd["apparmor"]:
                _add(
                    "daemon_service",
                    "fail",
                    f"live daemon pid {sysd['main_pid']} is confined under '{sysd['apparmor']}' "
                    "(remove PrivateTmp/NoNewPrivileges from user unit)",
                )
            elif sysd["kill_mode"] and sysd["kill_mode"] != "mixed":
                _add(
                    "daemon_service",
                    "warn",
                    f"active pid {sysd['main_pid']} ({sysd['apparmor']}), KillMode={sysd['kill_mode']} "
                    "(re-run install-systemd.sh to apply KillMode=mixed)",
                )
            else:
                _add(
                    "daemon_service",
                    "ok",
                    f"active pid {sysd['main_pid']}, apparmor={sysd['apparmor']}, KillMode={sysd['kill_mode'] or 'mixed'}",
                )
        else:
            _add("daemon_service", "warn", f"cross-review-watch.service state={sysd['systemd_state']}")
    else:
        _add("host_platform", "ok", f"non-Linux platform ({sys.platform})")

    git_bin = shutil.which("git")
    if not git_bin:
        _add("git_cli", "fail", "git CLI not found on PATH (required for read-only shallow checkouts)")
    else:
        _add("git_cli", "ok", f"found {git_bin}")

    gh_bin = shutil.which(os.environ.get("GH", "gh"))
    if not gh_bin:
        _add("gh_cli", "fail", "gh CLI not found on PATH")
    elif offline:
        _add("gh_cli", "ok", f"found {gh_bin} (auth check skipped in --offline mode)")
    else:
        auth_proc = subprocess.run([gh_bin, "auth", "status"], capture_output=True, text=True, timeout=10, check=False)
        if auth_proc.returncode == 0:
            _add("gh_cli", "ok", f"{gh_bin} authenticated")
        else:
            _add("gh_cli", "fail", f"gh auth status failed: {(auth_proc.stderr or auth_proc.stdout).strip()[:200]}")

    rem_on = cfg.any_remediate_enabled()
    claude_flags = (
        "--tools",
        "--restricted",
        "--setting-sources",
        "--permission-mode",
        "--permission-prompts",
        "--json-schema",
        "--add-dir",
        *(("--allowedTools", "--disallowedTools") if rem_on else ()),
    )
    agy_flags = (
        "--sandbox",
        "--json-schema",
        "--settings",
        "--add-dir",
        "--disable-slash-commands",
        *(("--dangerously-skip-permissions",) if rem_on else ()),
    )
    for env_var, default_bin, req_flags in (
        ("CLAUDE", "claude", claude_flags),
        ("AGY", "agy", agy_flags),
    ):
        bin_name = os.environ.get(env_var, default_bin)
        resolved = shutil.which(bin_name)
        if not resolved:
            _add(f"{default_bin}_cli", "fail", f"{bin_name!r} not found on PATH")
            continue
        try:
            hproc = subprocess.run([resolved, "--help"], capture_output=True, text=True, timeout=10, check=False)
            help_txt = (hproc.stdout or "") + "\n" + (hproc.stderr or "")
            missing = [fl for fl in req_flags if fl not in help_txt]
            if missing:
                _add(f"{default_bin}_cli", "fail", f"{resolved} --help missing required flags: {', '.join(missing)}")
            else:
                _add(f"{default_bin}_cli", "ok", f"{resolved} supports {', '.join(req_flags)}")
        except (OSError, subprocess.TimeoutExpired) as exc:
            _add(f"{default_bin}_cli", "fail", f"{resolved} --help failed: {exc}")

    if offline:
        _add("split_brain_workflows", "ok", "skipped in --offline mode")
    elif gh_bin:
        conflicting, sb_err = _find_split_brain_workflows(cfg)
        if sb_err:
            _add("split_brain_workflows", "warn", f"could not inspect watched repos: {sb_err[:200]}")
        elif conflicting:
            _add(
                "split_brain_workflows",
                "fail",
                f"{len(conflicting)} watched repo(s) still trigger .github/workflows/cross-review.yml on pull_request: "
                f"{', '.join(conflicting)} (remove workflow so watch.py is the sole runner)",
            )
        else:
            _add("split_brain_workflows", "ok", f"0/{len(cfg.repos)} watched repo(s) have conflicting cross-review.yml")

    if cfg.any_remediate_enabled():
        local_map = discover_local_checkouts(cfg.local_roots)
        matched = sum(1 for r in cfg.repos if r.repo.lower() in local_map)
        _add(
            "stage2_remediation",
            "ok",
            f"enabled (max_remediations={cfg.budget.max_remediations}, "
            f"local_checkouts={matched}/{len(cfg.repos)})",
        )

    missing_helpers = [h for h in ("cross-review-status", "cross-review-resolve") if not shutil.which(h)]
    if missing_helpers:
        bin_dir = HERE / "bin"
        cmds = " && ".join(f"ln -sfn {bin_dir / h} ~/.local/bin/{h}" for h in missing_helpers)
        _add("helper_bins", "warn", f"not on PATH: {', '.join(missing_helpers)} ({cmds})")
    else:
        _add("helper_bins", "ok", "cross-review-status and cross-review-resolve on PATH")

    ok = not any(c["status"] == "fail" for c in checks)
    return {"ok": ok, "timestamp": _now_iso(), "checks": checks}


def format_doctor_report(report: dict[str, Any]) -> str:
    lines = [f"DOCTOR   {'PASS' if report['ok'] else 'FAIL'} ({report['timestamp']})"]
    for c in report["checks"]:
        tag = c["status"].upper()
        lines.append(f"  [{tag:<4}] {c['name']:<20} {c['detail']}")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Deployable read-only cross-model PR review watcher.")
    p.add_argument(
        "--config",
        default=os.environ.get("CROSS_REVIEW_CONFIG", ""),
        help="Path to watch-repos.json (or set CROSS_REVIEW_CONFIG)",
    )
    p.add_argument(
        "--work-dir",
        default="",
        help="Lock and status directory (or set CROSS_REVIEW_WORK_DIR)",
    )
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--once", action="store_true", help="Run one bounded-parallel review pass and exit (default)")
    mode.add_argument("--daemon", action="store_true", help="Run non-blocking continuous supervisor until SIGTERM/SIGINT")
    mode.add_argument(
        "--ensure-labels",
        action="store_true",
        help="Create Stage-1 and Stage-2 stop labels on configured repos",
    )
    mode.add_argument(
        "--sync-thread-status",
        action="store_true",
        help="Only sync cross-review/threads commit statuses on open PRs",
    )
    mode.add_argument(
        "--status",
        action="store_true",
        help="Show live fleet daemon health, in-flight reviews, queued/blocked/ready PRs, and recent runs",
    )
    mode.add_argument(
        "--doctor",
        action="store_true",
        help="Verify host AppArmor, systemd unit, and gh/claude/agy CLI readiness",
    )
    p.add_argument("--json", action="store_true", dest="json_output", help="Emit JSON output for --status or --doctor")
    p.add_argument("--offline", action="store_true", help="Skip live GitHub API calls in --status or --doctor")
    p.add_argument(
        "--interval",
        type=int,
        default=int(os.environ.get("CROSS_REVIEW_INTERVAL", str(DEFAULT_INTERVAL_S))),
        help=f"Seconds between discovery polls in --daemon mode (default {DEFAULT_INTERVAL_S})",
    )
    p.add_argument(
        "--thread-sync-interval",
        type=int,
        default=int(
            os.environ.get("CROSS_REVIEW_THREAD_SYNC_INTERVAL", str(DEFAULT_THREAD_SYNC_INTERVAL_S))
        ),
        help=f"Seconds between background thread-status syncs in --daemon mode (default {DEFAULT_THREAD_SYNC_INTERVAL_S})",
    )
    p.add_argument(
        "--no-thread-sync",
        action="store_true",
        help="Skip thread-status syncing during --once/--daemon (use when a separate --sync-thread-status timer runs)",
    )
    p.add_argument("--repo", default="", help="Restrict this run to one configured owner/repo")
    p.add_argument("--dry-run", action="store_true", help="Discover and route PRs without invoking reviewers or posting")
    return p


def main(argv: list[str]) -> int:
    args = build_parser().parse_args(argv[1:])
    if not args.config:
        print("error: --config PATH (or CROSS_REVIEW_CONFIG) is required", file=sys.stderr)
        return 2
    cfg_path = Path(args.config)
    if not cfg_path.is_file():
        print(f"error: config file not found: {cfg_path}", file=sys.stderr)
        return 2
    try:
        cfg = load_watch_config(cfg_path)
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        print(f"error: invalid config: {exc}", file=sys.stderr)
        return 2

    if args.ensure_labels:
        targets = cfg.repos
        if args.repo:
            t = cfg.by_slug().get(args.repo.lower())
            if t is None:
                print(f"error: --repo {args.repo!r} not in config", file=sys.stderr)
                return 2
            targets = (t,)
        failed = 0
        for target in targets:
            try:
                if args.dry_run:
                    log(f"dry-run: would ensure stop labels on {target.repo}")
                else:
                    cr.ensure_stop_labels(target.repo)
                    log(f"labels ok: {target.repo}")
            except Exception as exc:  # noqa: BLE001
                log(f"labels failed on {target.repo}: {exc}", err=True)
                failed = 1
        return failed

    work_dir = Path(args.work_dir) if args.work_dir else default_work_dir(cfg_path)
    only_repo = args.repo.strip() or None

    if args.status:
        try:
            report = collect_fleet_status(cfg, work_dir, only_repo=only_repo, offline=args.offline)
        except ValueError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        if args.json_output:
            print(json.dumps(report, indent=2))
        else:
            print(format_fleet_status(report))
        return 0

    if args.doctor:
        report = run_doctor(cfg, work_dir, offline=args.offline)
        if args.json_output:
            print(json.dumps(report, indent=2))
        else:
            print(format_doctor_report(report))
        return 0 if report["ok"] else 1

    if args.sync_thread_status:
        try:
            with watcher_lock(work_dir, "thread-sync.lock"):
                sync_open_pr_thread_statuses(cfg, work_dir=work_dir, only_repo=only_repo, dry_run=args.dry_run)
        except cr.LockBusyError:
            log("sync skipped: another thread-status sync is already running")
        return 0

    if args.daemon:
        if args.interval < 10:
            print("error: --interval must be >= 10 seconds", file=sys.stderr)
            return 2
        if not args.no_thread_sync and args.thread_sync_interval < 10:
            print("error: --thread-sync-interval must be >= 10 seconds", file=sys.stderr)
            return 2
        try:
            with watcher_lock(work_dir, "watch-daemon.lock"):
                return run_daemon(
                    cfg,
                    work_dir,
                    interval_s=args.interval,
                    thread_sync_interval_s=args.thread_sync_interval,
                    only_repo=only_repo,
                    dry_run=args.dry_run,
                    no_thread_sync=args.no_thread_sync,
                )
        except cr.LockBusyError:
            log("daemon already running (holds watch-daemon.lock)", err=True)
            return 1

    try:
        with watcher_lock(work_dir, "watch.lock"):
            run_tick(
                cfg,
                work_dir,
                only_repo=only_repo,
                dry_run=args.dry_run,
                sync_threads=not args.no_thread_sync,
            )
    except cr.LockBusyError:
        log("tick skipped: another --once watcher tick holds watch.lock")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
