#!/usr/bin/env python3
"""Deployable full-duplex cross-model PR review & author remediation watcher.

Discovers open ready pull requests across all configured repositories via two GitHub
Search API queries per poll pass:
  1. Stage 1 (Cross-Model Review): unreviewed ready PRs (`-label:cross-reviewed
     -label:cross-review-failed`) are cloned into ephemeral checkouts, reviewed in
     read-only mode by the paired model family (`claude` <-> `gemini`), commented
     inline, and labelled `cross-reviewed` (plus `cross-remediated` when 0 findings).
  2. Stage 2 (Author Remediation): reviewed PRs with unanswered cross-review findings
     (`label:cross-reviewed -label:cross-remediated -label:cross-remediation-failed`)
     are checked out in isolated detached worktrees (hydrating local build caches when
     matching local checkouts or submodules exist, or shallow HTTPS clones on headless
     servers), addressed once by the PR's author model family, verified against the
     trusted repository check command, pushed fast-forward, replied to inline, resolved
     via `resolve_threads`, and labelled `cross-remediated` (or escalated cleanly via
     `cross-remediation-failed`).

usage:
  python3 -I shared/cross-review/watch.py --config CONFIG.json [--once | --daemon | --status | --doctor]
                                          [--interval 60] [--work-dir DIR] [--json] [--offline]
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
import tempfile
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

DEFAULT_INTERVAL_S = 60
DEFAULT_THREAD_SYNC_INTERVAL_S = 30
DEFAULT_MAX_REVIEWS_PER_TICK = 4
DEFAULT_MAX_WORKERS = 4
DEFAULT_MAX_PER_PROVIDER = 2
DEFAULT_MAX_REMEDIATIONS_PER_REPO = 1
DEFAULT_RETRY_COOLDOWN_S = 300
_REPO_SLUG_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


@dataclass(frozen=True)
class SchedulerBudget:
    max_workers: int = DEFAULT_MAX_WORKERS
    max_per_provider: int = DEFAULT_MAX_PER_PROVIDER
    max_remediations_per_repo: int = DEFAULT_MAX_REMEDIATIONS_PER_REPO
    retry_cooldown_s: int = DEFAULT_RETRY_COOLDOWN_S


@dataclass(frozen=True)
class RepoTarget:
    repo: str
    base: str = cr.DEFAULT_BASE
    local_path: Path | None = None
    extra_rule_files: tuple[str, ...] = ()
    prompt_text: str = ""
    claude_model: str | None = None
    claude_effort: str | None = None
    gemini_model: str | None = None
    review_map: dict[str, str] | None = None
    check_cmd: str | None = None
    check_mode: cr.CheckMode = cr.CheckMode.STRICT
    bootstrap_cmd: str | None = None
    check_timeout_s: int = cr.DEFAULT_CHECK_TIMEOUT_S
    remediate: bool = True

    def to_policy(self, *, owner: str, lock_dir: Path, enable_remediation: bool = True) -> cr.RepoPolicy:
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
            check_cmd=self.check_cmd,
            check_mode=self.check_mode,
            bootstrap_cmd=self.bootstrap_cmd,
            check_timeout_s=self.check_timeout_s,
            remediate_enabled=enable_remediation and self.remediate,
            lock_dir=lock_dir,
        )


@dataclass(frozen=True)
class WatchConfig:
    owner: str
    repos: tuple[RepoTarget, ...]
    local_roots: tuple[Path, ...] = ()
    claude_model: str | None = None
    claude_effort: str | None = None
    gemini_model: str | None = None
    review_map: dict[str, str] = field(default_factory=lambda: dict(cr.DEFAULT_REVIEW_MAP))
    max_reviews_per_tick: int = DEFAULT_MAX_REVIEWS_PER_TICK
    budget: SchedulerBudget = field(default_factory=SchedulerBudget)
    enable_remediation: bool = True

    def by_slug(self) -> dict[str, RepoTarget]:
        return {r.repo.lower(): r for r in self.repos}


@dataclass(frozen=True)
class WorkKey:
    repo_slug: str
    pr_number: int
    stage: str  # "review" | "remediate"


@dataclass(frozen=True)
class FleetWorkItem:
    key: WorkKey
    target: RepoTarget
    provider: str  # "claude" | "gemini"
    reason: str
    local_repo: Path | None = None
    snapshot: cr.PrSnapshot | None = None
    sort_ts: str = ""


def _now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def log(msg: str, *, err: bool = False) -> None:
    stream = sys.stderr if err else sys.stdout
    print(f"[{_now_iso()}] {msg}", file=stream, flush=True)


def _default_local_roots(cfg_path: Path) -> tuple[Path, ...]:
    harness_root = HERE.parent.parent
    try:
        if not cfg_path.resolve().is_relative_to(harness_root):
            return ()
    except ValueError:
        return ()
    parent_projects = harness_root.parent
    if parent_projects.is_dir():
        return (parent_projects.resolve(),)
    return ()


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
    max_rem_per_repo = int(raw.get("max_remediations_per_repo") or DEFAULT_MAX_REMEDIATIONS_PER_REPO)
    cooldown_s = int(raw.get("retry_cooldown_s") or DEFAULT_RETRY_COOLDOWN_S)
    if max_workers < 1 or max_per_provider < 1 or max_rem_per_repo < 1:
        raise ValueError(f"{path}: scheduler concurrency limits must be >= 1")
    budget = SchedulerBudget(
        max_workers=max_workers,
        max_per_provider=max_per_provider,
        max_remediations_per_repo=max_rem_per_repo,
        retry_cooldown_s=max(0, cooldown_s),
    )
    enable_remediation = bool(raw.get("enable_remediation", True))

    cfg_dir = path.resolve().parent
    if "local_roots" in raw:
        raw_roots = raw.get("local_roots") or []
        if not isinstance(raw_roots, list):
            raise ValueError(f"{path}: 'local_roots' must be a list of directory paths")
        parsed_roots: list[Path] = []
        for rt in raw_roots:
            rp = Path(str(rt).strip())
            if not rp.is_absolute():
                rp = (cfg_dir / rp).resolve()
            if rp.is_dir():
                parsed_roots.append(rp)
        local_roots = tuple(parsed_roots)
    else:
        local_roots = _default_local_roots(path)

    default_check_mode_str = str(raw.get("check_mode") or "strict").strip().lower()
    try:
        default_check_mode = cr.CheckMode(default_check_mode_str)
    except ValueError as exc:
        raise ValueError(f"{path}: invalid check_mode {default_check_mode_str!r}") from exc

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
            if not rf_s or rf_s.startswith("/") or ".." in Path(rf_s).parts:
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

        local_path: Path | None = None
        if entry.get("local_path"):
            lp = Path(str(entry["local_path"]).strip())
            if not lp.is_absolute():
                lp = (cfg_dir / lp).resolve()
            local_path = lp

        entry_mode_str = str(entry.get("check_mode") or "").strip().lower()
        if entry_mode_str:
            try:
                entry_mode = cr.CheckMode(entry_mode_str)
            except ValueError as exc:
                raise ValueError(f"{path}: invalid check_mode {entry_mode_str!r} for {slug}") from exc
        else:
            entry_mode = default_check_mode

        check_cmd = entry.get("check_command") or entry.get("check_cmd") or None
        bootstrap_cmd = entry.get("bootstrap_command") or None
        check_timeout_s = int(entry.get("check_timeout_s") or cr.DEFAULT_CHECK_TIMEOUT_S)
        remediate_repo = bool(entry.get("remediate", True))

        rmap = cr.parse_review_map(entry["review_map"]) if entry.get("review_map") else None
        targets.append(
            RepoTarget(
                repo=slug,
                base=base,
                local_path=local_path,
                extra_rule_files=tuple(extra_rules),
                prompt_text=prompt_text,
                claude_model=entry.get("claude_model") or default_claude_model,
                claude_effort=entry.get("claude_effort") or default_claude_effort,
                gemini_model=entry.get("gemini_model") or default_gemini_model,
                review_map=rmap or default_map,
                check_cmd=str(check_cmd).strip() if check_cmd else None,
                check_mode=entry_mode,
                bootstrap_cmd=str(bootstrap_cmd).strip() if bootstrap_cmd else None,
                check_timeout_s=check_timeout_s,
                remediate=remediate_repo,
            )
        )

    return WatchConfig(
        owner=owner,
        repos=tuple(targets),
        local_roots=local_roots,
        claude_model=default_claude_model,
        claude_effort=default_claude_effort,
        gemini_model=default_gemini_model,
        review_map=default_map,
        max_reviews_per_tick=max_per_tick,
        budget=budget,
        enable_remediation=enable_remediation,
    )


def discover_local_checkouts(local_roots: tuple[Path, ...]) -> dict[str, Path]:
    """Scan `local_roots` (depth 1-2, including submodules) for git repos matching GitHub slugs."""
    found: dict[str, Path] = {}
    candidates: list[Path] = []
    for root in local_roots:
        if not root.is_dir():
            continue
        try:
            lvl1 = sorted(p for p in root.iterdir() if p.is_dir() and not p.name.startswith("."))
        except OSError:
            continue
        for child in lvl1:
            if (child / ".git").exists():
                candidates.append(child)
            try:
                for sub in sorted(p for p in child.iterdir() if p.is_dir() and not p.name.startswith(".")):
                    if (sub / ".git").exists():
                        candidates.append(sub)
            except OSError:
                continue

    for cand in candidates:
        slug = cr._repo_from_git_remote(cand)
        if slug and slug.lower() not in found:
            found[slug.lower()] = cand.resolve()
    return found


def resolve_local_repo(target: RepoTarget, discovered: dict[str, Path]) -> Path | None:
    if target.local_path is not None and (target.local_path / ".git").exists():
        return target.local_path.resolve()
    return discovered.get(target.repo.lower())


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
        query = f"is:pr is:open draft:false repo:{target.repo} author:{cfg.owner} {query_suffix}"
    else:
        query = f"is:pr is:open draft:false author:{cfg.owner} {query_suffix}"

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


def discover_remediation_prs(
    cfg: WatchConfig, *, only_repo: str | None = None
) -> list[tuple[RepoTarget, int, str]]:
    """Find open `cross-reviewed` PRs awaiting Stage 2 remediation in 1 Search query."""
    if not cfg.enable_remediation:
        return []
    return _search_prs(
        cfg,
        f"label:{cr.LABEL} -label:{cr.REMEDIATED} -label:{cr.REMEDIATION_FAILED}",
        only_repo=only_repo,
        sort="updated",
        order="asc",
    )


def discover_reviewed_open_prs(
    cfg: WatchConfig, *, only_repo: str | None = None
) -> list[tuple[RepoTarget, int]]:
    """Find open ready PRs across configured repos in 1 Search query (both pre-review and reviewed)."""
    items = _search_prs(cfg, "", only_repo=only_repo, sort="updated", order="desc")
    return [(t, num) for t, num, _ in items]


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
            stage = str(entry.get("stage") or "review")
            prov = str(entry.get("provider") or "model")
            phase = str(entry.get("phase") or "running")
            desc = f"{'Reviewing' if stage == 'review' else 'Remediating'} via {prov} ({phase})"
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
                active_desc = phase_map.get((target.repo.lower(), pr_num)) or (
                    "Cross-review or author remediation in progress"
                )
            state, desc, unresolved, changed = cr.sync_thread_status(
                pr_num,
                repo_slug=target.repo,
                base=target.base,
                dry_run=dry_run,
                active_phase_desc=active_desc,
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


def clone_pr_head(repo_slug: str, pr_number: int, dest: Path) -> None:
    """Shallow-fetch only `refs/pull/<pr_number>/head` over HTTPS using `gh` credentials."""
    dest.mkdir(parents=True, exist_ok=True)
    gh_bin = os.environ.get("GH", "gh")
    helper = f"!{gh_bin} auth git-credential"
    url = f"https://github.com/{repo_slug}.git"
    cr.run(["git", "-C", str(dest), "init", "-q"])
    cr.run(["git", "-C", str(dest), "remote", "add", "origin", url])
    cr.run(
        [
            "git",
            "-C",
            str(dest),
            "-c",
            "credential.helper=",
            "-c",
            f"credential.helper={helper}",
            "fetch",
            "--depth=1",
            "-q",
            "origin",
            f"refs/pull/{pr_number}/head",
        ],
        timeout=300,
    )
    cr.run(["git", "-C", str(dest), "checkout", "-q", "--detach", "FETCH_HEAD"])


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
    """Cross-process non-blocking provider & per-repo remediation locks via `flock`."""

    def __init__(self, locks_dir: Path, budget: SchedulerBudget) -> None:
        self.locks_dir = locks_dir
        self.budget = budget
        self.locks_dir.mkdir(parents=True, exist_ok=True)

    @contextlib.contextmanager
    def try_acquire(self, provider: str, *, repo_slug: str = "", is_remediate: bool = False):
        safe_prov = re.sub(r"[^A-Za-z0-9_.-]+", "-", provider or "model")
        repo_fh = None
        if is_remediate and repo_slug:
            safe_repo = re.sub(r"[^A-Za-z0-9_.-]+", "-", repo_slug.lower())
            repo_lock_path = self.locks_dir / f"repo-remediate-{safe_repo}.lock"
            rf = open(repo_lock_path, "a+", encoding="utf-8")
            try:
                fcntl.flock(rf.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                _write_lock_pid(rf)
                repo_fh = rf
            except BlockingIOError:
                rf.close()
                yield None
                return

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
            if repo_fh is not None:
                try:
                    _clear_lock_pid(repo_fh)
                    fcntl.flock(repo_fh.fileno(), fcntl.LOCK_UN)
                finally:
                    repo_fh.close()


class WorkScheduler:
    """Fair round-robin anti-starvation scheduler across repositories and model providers."""

    def __init__(self, budget: SchedulerBudget) -> None:
        self.budget = budget
        self._in_flight: dict[tuple[str, int], FleetWorkItem] = {}
        self._active_by_provider: dict[str, int] = {}
        self._active_rem_by_repo: dict[str, int] = {}
        self._cooldown_until: dict[WorkKey, float] = {}

    @property
    def active_count(self) -> int:
        return len(self._in_flight)

    def is_in_flight(self, repo_slug: str, pr_number: int) -> bool:
        return (repo_slug.lower(), pr_number) in self._in_flight

    def interleave_round_robin(self, items: list[FleetWorkItem]) -> list[FleetWorkItem]:
        """Order Stage 2 ahead of Stage 1, and interleave repositories round-robin (oldest first)."""
        ordered: list[FleetWorkItem] = []
        for stage_name in ("remediate", "review"):
            by_repo: dict[str, deque[FleetWorkItem]] = {}
            stage_items = [it for it in items if it.key.stage == stage_name]
            stage_items.sort(key=lambda it: (it.sort_ts or "", it.key.pr_number))
            for it in stage_items:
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
        repo_rem = dict(self._active_rem_by_repo)
        seen_prs = set(self._in_flight.keys())

        for item in self.interleave_round_robin(candidates):
            if len(self._in_flight) + len(admitted) >= cap:
                break
            pr_pair = (item.key.repo_slug.lower(), item.key.pr_number)
            if pr_pair in seen_prs:
                continue
            cd_until = self._cooldown_until.get(item.key, 0.0)
            if cd_until > now_monotonic:
                continue
            if prov_counts.get(item.provider, 0) >= self.budget.max_per_provider:
                continue
            rkey = item.key.repo_slug.lower()
            if item.key.stage == "remediate" and repo_rem.get(rkey, 0) >= self.budget.max_remediations_per_repo:
                continue

            admitted.append(item)
            seen_prs.add(pr_pair)
            prov_counts[item.provider] = prov_counts.get(item.provider, 0) + 1
            if item.key.stage == "remediate":
                repo_rem[rkey] = repo_rem.get(rkey, 0) + 1
        return admitted

    def mark_started(self, item: FleetWorkItem) -> None:
        pr_pair = (item.key.repo_slug.lower(), item.key.pr_number)
        self._in_flight[pr_pair] = item
        self._active_by_provider[item.provider] = self._active_by_provider.get(item.provider, 0) + 1
        if item.key.stage == "remediate":
            rkey = item.key.repo_slug.lower()
            self._active_rem_by_repo[rkey] = self._active_rem_by_repo.get(rkey, 0) + 1

    def mark_finished(self, item: FleetWorkItem, *, transient_error: bool, now_monotonic: float) -> None:
        pr_pair = (item.key.repo_slug.lower(), item.key.pr_number)
        self._in_flight.pop(pr_pair, None)
        self._active_by_provider[item.provider] = max(0, self._active_by_provider.get(item.provider, 1) - 1)
        if item.key.stage == "remediate":
            rkey = item.key.repo_slug.lower()
            self._active_rem_by_repo[rkey] = max(0, self._active_rem_by_repo.get(rkey, 1) - 1)
        if transient_error and self.budget.retry_cooldown_s > 0:
            self._cooldown_until[item.key] = now_monotonic + self.budget.retry_cooldown_s
        else:
            self._cooldown_until.pop(item.key, None)


def plan_daemon_dispatch(
    scheduler: WorkScheduler,
    snapshot: cr.PrSnapshot,
    policy: cr.RepoPolicy,
) -> str:
    """Pure daemon dispatch decision matching `CrossReviewSpec.daemonDispatch`."""
    if scheduler.is_in_flight(policy.repo_slug, snapshot.number):
        return "in_flight_skip"
    action = cr.plan_pr_action(snapshot, policy, allow_failed=False)
    if isinstance(action, cr.SkipAction):
        return "idle_skip"
    if isinstance(action, cr.ReviewAction):
        return "dispatch_review"
    if isinstance(action, cr.FastFinishRemediationAction):
        return "dispatch_fast_resolve" if action.threads_to_resolve else "dispatch_fast_clean"
    return "dispatch_remediate"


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
        verb = "Reviewing" if item.key.stage == "review" else "Remediating"
        with self._lock:
            self._jobs[key] = {
                "repo": item.key.repo_slug,
                "pr": item.key.pr_number,
                "stage": item.key.stage,
                "provider": item.provider,
                "phase": "starting",
                "phase_desc": f"{verb} via {item.provider} (starting)",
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
    """Execute one Stage 1 review item inside a worker thread. Returns (result_dict, transient_err)."""
    target = item.target
    pr_num = item.key.pr_number
    locks_dir = work_dir / "locks"
    checkouts_dir = work_dir / "checkouts"
    checkouts_dir.mkdir(parents=True, exist_ok=True)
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
            safe_slug = re.sub(r"[^A-Za-z0-9_.-]+", "-", target.repo)
            tmp_checkout = Path(tempfile.mkdtemp(prefix=f"{safe_slug}-pr-{pr_num}-", dir=str(checkouts_dir)))
            try:
                if tracker is not None:
                    tracker.update_phase(item, "cloning", "", f"Reviewing via {item.provider} (cloning)")
                log(f"{target.repo}#{pr_num}: cloning PR head for {item.provider} review ({item.reason})")
                clone_pr_head(target.repo, pr_num, tmp_checkout)
                code = cr.review_pr(
                    pr_num,
                    tmp_checkout,
                    base=target.base,
                    config_dir=tmp_checkout,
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
                log(f"{target.repo}#{pr_num}: clone/review error: {exc}", err=True)
                return {"repo": target.repo, "pr": pr_num, "stage": "review", "status": "error"}, True
            finally:
                shutil.rmtree(tmp_checkout, ignore_errors=True)
    finally:
        if need_status_recovery:
            try:
                cr.sync_thread_status(pr_num, repo_slug=target.repo, base=target.base)
            except Exception:  # noqa: BLE001
                pass


def _execute_remediate_item(
    item: FleetWorkItem,
    cfg: WatchConfig,
    work_dir: Path,
    slot_pool: ProviderSlotPool,
    *,
    stop_event: threading.Event | None = None,
    tracker: ActiveJobTracker | None = None,
) -> tuple[dict[str, Any], bool]:
    """Execute one Stage 2 remediation item inside a worker thread. Returns (result_dict, transient_err)."""
    target = item.target
    pr_num = item.key.pr_number
    locks_dir = work_dir / "locks"
    policy = target.to_policy(owner=cfg.owner, lock_dir=locks_dir, enable_remediation=cfg.enable_remediation)
    need_status_recovery = False

    def _on_phase(phase: str, sha: str, desc: str) -> None:
        if tracker is not None:
            tracker.update_phase(item, phase, sha, desc)

    try:
        with slot_pool.try_acquire(item.provider, repo_slug=target.repo, is_remediate=True) as slot:
            if slot is None:
                return {"repo": target.repo, "pr": pr_num, "stage": "remediate", "status": "slot_busy"}, False
            if stop_event is not None and stop_event.is_set():
                return {"repo": target.repo, "pr": pr_num, "stage": "remediate", "status": "interrupted"}, False
            pr_start = time.monotonic()
            log(
                f"{target.repo}#{pr_num}: starting {item.provider} author remediation "
                f"({'local worktree' if item.local_repo else 'ephemeral clone'}; {item.reason})"
            )
            outcome = cr.remediate_pr(
                pr_num,
                policy,
                local_repo=item.local_repo,
                work_dir=work_dir,
                snapshot=item.snapshot,
                apply_labels=True,
                dry_run=False,
                shutdown_event=stop_event,
                phase_cb=_on_phase,
            )
            elapsed = round(time.monotonic() - pr_start, 1)
            if outcome.status in ("remediated", "fast_remediated"):
                log(
                    f"{target.repo}#{pr_num}: {outcome.status} via {item.provider} in {elapsed}s "
                    f"(pushed={outcome.pushed_sha[:12] if outcome.pushed_sha else 'none'}, "
                    f"resolved={outcome.threads_resolved})"
                )
                return (
                    {
                        "repo": target.repo,
                        "pr": pr_num,
                        "stage": "remediate",
                        "status": outcome.status,
                        "author": item.provider,
                        "pushed_sha": outcome.pushed_sha,
                        "threads_resolved": outcome.threads_resolved,
                        "duration_s": elapsed,
                    },
                    False,
                )
            if outcome.status == "interrupted":
                need_status_recovery = True
                log(f"{target.repo}#{pr_num}: remediation interrupted by shutdown after {elapsed}s")
                return (
                    {
                        "repo": target.repo,
                        "pr": pr_num,
                        "stage": "remediate",
                        "status": "interrupted",
                        "author": item.provider,
                        "duration_s": elapsed,
                    },
                    False,
                )
            if outcome.status == "skipped":
                return (
                    {"repo": target.repo, "pr": pr_num, "stage": "remediate", "status": "skipped", "reason": outcome.reason},
                    False,
                )
            if outcome.status == "lock_busy":
                return {"repo": target.repo, "pr": pr_num, "stage": "remediate", "status": "slot_busy"}, False
            need_status_recovery = True
            log(f"{target.repo}#{pr_num}: remediation {outcome.status} in {elapsed}s: {outcome.reason}", err=True)
            return (
                {
                    "repo": target.repo,
                    "pr": pr_num,
                    "stage": "remediate",
                    "status": outcome.status,
                    "author": item.provider,
                    "reason": outcome.reason,
                    "duration_s": elapsed,
                },
                outcome.status == "failed",
            )
    finally:
        if need_status_recovery:
            try:
                cr.sync_thread_status(pr_num, repo_slug=target.repo, base=target.base)
            except Exception:  # noqa: BLE001
                pass


def _discover_stage_items(
    cfg: WatchConfig,
    work_dir: Path,
    discovered_locals: dict[str, Path],
    *,
    only_repo: str | None = None,
    dry_run: bool = False,
    skip_in_flight: set[tuple[str, int]] | None = None,
) -> tuple[
    list[FleetWorkItem],
    list[tuple[RepoTarget, cr.RepoPolicy, cr.PrSnapshot, cr.FastFinishRemediationAction]],
    list[dict[str, Any]],
    list[str],
    int,
    int,
]:
    """Discover and pre-route Stage 1 and Stage 2 items across the fleet."""
    locks_dir = work_dir / "locks"
    work_items: list[FleetWorkItem] = []
    fast_items: list[tuple[RepoTarget, cr.RepoPolicy, cr.PrSnapshot, cr.FastFinishRemediationAction]] = []
    early_results: list[dict[str, Any]] = []
    discovery_errors: list[str] = []

    try:
        raw_rev_candidates = discover_candidate_prs(cfg, only_repo=only_repo)
    except Exception as exc:  # noqa: BLE001
        log(f"Stage 1 candidate search error: {exc}", err=True)
        discovery_errors.append(f"review_search: {exc}")
        raw_rev_candidates = []

    try:
        raw_rem_candidates = discover_remediation_prs(cfg, only_repo=only_repo)
    except Exception as exc:  # noqa: BLE001
        log(f"Stage 2 remediation search error: {exc}", err=True)
        discovery_errors.append(f"remediation_search: {exc}")
        raw_rem_candidates = []

    for target, pr_num in raw_rev_candidates:
        if skip_in_flight and (target.repo.lower(), pr_num) in skip_in_flight:
            continue
        try:
            live_pr = json.loads(cr.fetch(f"repos/{target.repo}/pulls/{pr_num}"))
        except Exception as exc:  # noqa: BLE001
            log(f"{target.repo}#{pr_num}: failed to fetch live PR: {exc}", err=True)
            early_results.append({"repo": target.repo, "pr": pr_num, "stage": "review", "status": "fetch_error"})
            continue
        reviewer, reason = cr.route(
            live_pr,
            base=target.base,
            review_map=target.review_map,
            allow_failed=False,
            expected_owner=cfg.owner,
        )
        if reviewer not in ("gemini", "claude"):
            log(f"{target.repo}#{pr_num}: skip ({reason})")
            early_results.append({"repo": target.repo, "pr": pr_num, "stage": "review", "status": "skipped", "reason": reason})
            continue
        work_items.append(
            FleetWorkItem(
                key=WorkKey(repo_slug=target.repo, pr_number=pr_num, stage="review"),
                target=target,
                provider=reviewer,
                reason=reason,
                local_repo=resolve_local_repo(target, discovered_locals),
                sort_ts=str(live_pr.get("created_at") or ""),
            )
        )

    for target, pr_num, sort_ts in raw_rem_candidates:
        if not target.remediate:
            continue
        if skip_in_flight and (target.repo.lower(), pr_num) in skip_in_flight:
            continue
        policy = target.to_policy(owner=cfg.owner, lock_dir=locks_dir, enable_remediation=cfg.enable_remediation)
        try:
            snap = cr.fetch_pr_snapshot(target.repo, pr_num, expected_owner=cfg.owner)
        except Exception as exc:  # noqa: BLE001
            log(f"{target.repo}#{pr_num}: failed to fetch remediation snapshot: {exc}", err=True)
            early_results.append({"repo": target.repo, "pr": pr_num, "stage": "remediate", "status": "fetch_error"})
            continue
        action = cr.plan_pr_action(snap, policy)
        if isinstance(action, cr.FastFinishRemediationAction):
            fast_items.append((target, policy, snap, action))
        elif isinstance(action, cr.RemediateAction):
            work_items.append(
                FleetWorkItem(
                    key=WorkKey(repo_slug=target.repo, pr_number=pr_num, stage="remediate"),
                    target=target,
                    provider=action.author,
                    reason=action.reason,
                    local_repo=resolve_local_repo(target, discovered_locals),
                    snapshot=snap,
                    sort_ts=sort_ts,
                )
            )
        else:
            if not dry_run:
                log(f"{target.repo}#{pr_num}: remediation skip ({action.reason})")
            early_results.append(
                {"repo": target.repo, "pr": pr_num, "stage": "remediate", "status": "skipped", "reason": action.reason}
            )

    return work_items, fast_items, early_results, discovery_errors, len(raw_rev_candidates), len(raw_rem_candidates)


def run_tick(
    cfg: WatchConfig,
    work_dir: Path,
    *,
    only_repo: str | None = None,
    dry_run: bool = False,
    sync_threads: bool = True,
) -> dict[str, Any]:
    """Run one bounded-parallel discovery, review, and remediation pass (`--once`)."""
    started = time.monotonic()
    summary: dict[str, Any] = {
        "timestamp": _now_iso(),
        "candidates": 0,
        "remediation_candidates": 0,
        "reviewed": 0,
        "remediated": 0,
        "fast_remediated": 0,
        "escalated": 0,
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

    discovered_locals = discover_local_checkouts(cfg.local_roots)
    work_items, fast_items, early_results, disc_errors, rev_cnt, rem_cnt = _discover_stage_items(
        cfg,
        work_dir,
        discovered_locals,
        only_repo=only_repo,
        dry_run=dry_run,
    )
    if disc_errors:
        summary["discovery_errors"] = disc_errors
    summary["candidates"] = rev_cnt
    summary["remediation_candidates"] = rem_cnt
    for er in early_results:
        if er["status"] == "skipped":
            summary["skipped"] += 1
        else:
            summary["failed"] += 1
        summary["results"].append(er)

    for target, policy, snap, fast_act in fast_items:
        outcome = cr.remediate_pr(
            snap.number,
            policy,
            snapshot=snap,
            apply_labels=True,
            dry_run=dry_run,
        )
        if outcome.status in ("fast_remediated", "dry_run"):
            summary["fast_remediated"] += 1
            summary["results"].append(
                {
                    "repo": target.repo,
                    "pr": snap.number,
                    "stage": "remediate",
                    "status": "would_fast_remediate" if dry_run else "fast_remediated",
                    "threads_resolved": outcome.threads_resolved,
                }
            )
        else:
            summary["failed"] += 1
            summary["results"].append({"repo": target.repo, "pr": snap.number, "stage": "remediate", "status": outcome.status})

    if not work_items and not fast_items and rev_cnt == 0 and rem_cnt == 0:
        log(f"tick: 0 actionable PRs across {len(cfg.repos)} configured repo(s)")
    else:
        if sync_threads:
            summary["thread_statuses_updated"] += _run_thread_sync()

        scheduler = WorkScheduler(cfg.budget)
        admitted = scheduler.select_dispatchable(
            work_items,
            now_monotonic=time.monotonic(),
            max_total=cfg.max_reviews_per_tick,
        )
        if len(admitted) < len(work_items):
            log(f"tick: dispatching {len(admitted)}/{len(work_items)} queued PR job(s) within tick budget")

        if dry_run:
            for item in admitted:
                model_name = (
                    cr.selected_claude_model(override=item.target.claude_model)
                    if item.provider == "claude"
                    else cr.selected_gemini_model(override=item.target.gemini_model)
                )
                if item.key.stage == "review":
                    log(f"{item.target.repo}#{item.key.pr_number}: would review via {item.provider} ({model_name}; {item.reason})")
                    summary["reviewed"] += 1
                    summary["results"].append(
                        {"repo": item.target.repo, "pr": item.key.pr_number, "stage": "review", "status": "would_review", "reviewer": item.provider}
                    )
                else:
                    log(f"{item.target.repo}#{item.key.pr_number}: would remediate via {item.provider} ({model_name}; {item.reason})")
                    summary["remediated"] += 1
                    summary["results"].append(
                        {"repo": item.target.repo, "pr": item.key.pr_number, "stage": "remediate", "status": "would_remediate", "author": item.provider}
                    )
        elif admitted:
            slot_pool = ProviderSlotPool(work_dir / "locks", cfg.budget)
            chained_reviews: list[FleetWorkItem] = []

            with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, len(admitted))) as pool:
                fut_map = {}
                for item in admitted:
                    fn = _execute_review_item if item.key.stage == "review" else _execute_remediate_item
                    fut = pool.submit(fn, item, cfg, work_dir, slot_pool)
                    fut_map[fut] = item
                for fut in concurrent.futures.as_completed(fut_map):
                    item = fut_map[fut]
                    res, _ = fut.result()
                    summary["results"].append(res)
                    st = res.get("status")
                    if st == "reviewed":
                        summary["reviewed"] += 1
                        if cfg.enable_remediation and item.target.remediate:
                            chained_reviews.append(item)
                    elif st == "remediated":
                        summary["remediated"] += 1
                    elif st == "fast_remediated":
                        summary["fast_remediated"] += 1
                    elif st == "escalated":
                        summary["escalated"] += 1
                    elif st in ("skipped", "slot_busy"):
                        summary["skipped"] += 1
                    else:
                        summary["failed"] += 1

            # Immediate Stage 1 -> Stage 2 chaining within the same tick when findings were posted
            if chained_reviews:
                chain_work: list[FleetWorkItem] = []
                locks_dir = work_dir / "locks"
                for rev_item in chained_reviews:
                    t = rev_item.target
                    pol = t.to_policy(owner=cfg.owner, lock_dir=locks_dir, enable_remediation=cfg.enable_remediation)
                    try:
                        snap = cr.fetch_pr_snapshot(t.repo, rev_item.key.pr_number, expected_owner=cfg.owner)
                        act = cr.plan_pr_action(snap, pol)
                    except Exception as exc:  # noqa: BLE001
                        log(f"{t.repo}#{rev_item.key.pr_number}: post-review snapshot error: {exc}", err=True)
                        continue
                    if isinstance(act, cr.RemediateAction):
                        chain_work.append(
                            FleetWorkItem(
                                key=WorkKey(repo_slug=t.repo, pr_number=rev_item.key.pr_number, stage="remediate"),
                                target=t,
                                provider=act.author,
                                reason=act.reason,
                                local_repo=rev_item.local_repo,
                                snapshot=snap,
                            )
                        )
                    elif isinstance(act, cr.FastFinishRemediationAction):
                        out_fast = cr.remediate_pr(rev_item.key.pr_number, pol, snapshot=snap, apply_labels=True)
                        if out_fast.status == "fast_remediated":
                            summary["fast_remediated"] += 1

                if chain_work:
                    with concurrent.futures.ThreadPoolExecutor(max_workers=len(chain_work)) as pool:
                        futs = [pool.submit(_execute_remediate_item, cw, cfg, work_dir, slot_pool) for cw in chain_work]
                        for fut in concurrent.futures.as_completed(futs):
                            res, _ = fut.result()
                            summary["results"].append(res)
                            if res.get("status") == "remediated":
                                summary["remediated"] += 1
                            elif res.get("status") == "escalated":
                                summary["escalated"] += 1
                            elif res.get("status") not in ("skipped", "slot_busy"):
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
    """Non-blocking continuous fleet supervisor dispatching across provider slots."""
    stop_event = threading.Event()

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

    log(
        f"watcher daemon starting: {len(cfg.repos)} repo(s), local_roots={[str(p) for p in cfg.local_roots]}, "
        f"workers={cfg.budget.max_workers}, per_provider={cfg.budget.max_per_provider}, "
        f"interval={interval_s}s, remediation={'on' if cfg.enable_remediation else 'off'}"
    )

    with concurrent.futures.ThreadPoolExecutor(max_workers=cfg.budget.max_workers) as executor:
        next_poll_at = 0.0
        discovered_locals: dict[str, Path] = {}
        last_local_scan = 0.0

        while not stop_event.is_set():
            now = time.monotonic()

            done_futs = [f for f in active_futures if f.done()]
            immediate_recheck = False
            for fut in done_futs:
                item = active_futures.pop(fut)
                try:
                    res, transient_err = fut.result()
                except Exception as exc:  # noqa: BLE001
                    log(f"{item.target.repo}#{item.key.pr_number}: worker crash: {exc}", err=True)
                    res = {"repo": item.target.repo, "pr": item.key.pr_number, "stage": item.key.stage, "status": "error"}
                    transient_err = True
                scheduler.mark_finished(item, transient_error=transient_err, now_monotonic=now)
                tracker.finish_job(item, res)
                if item.key.stage == "review" and res.get("status") == "reviewed":
                    immediate_recheck = True

            if now >= next_poll_at or immediate_recheck:
                if now - last_local_scan >= 300.0 or not discovered_locals:
                    discovered_locals = discover_local_checkouts(cfg.local_roots)
                    last_local_scan = now
                try:
                    work_items, fast_items, _, _, _, _ = _discover_stage_items(
                        cfg,
                        work_dir,
                        discovered_locals,
                        only_repo=only_repo,
                        dry_run=dry_run,
                        skip_in_flight=set(scheduler._in_flight.keys()),
                    )
                    for _, policy, snap, _ in fast_items:
                        if scheduler.is_in_flight(policy.repo_slug, snap.number):
                            continue
                        out_fast = cr.remediate_pr(
                            snap.number,
                            policy,
                            snapshot=snap,
                            apply_labels=True,
                            dry_run=dry_run,
                            shutdown_event=stop_event,
                        )
                        recent_results.appendleft(
                            {
                                "repo": policy.repo_slug,
                                "pr": snap.number,
                                "stage": "remediate",
                                "status": out_fast.status,
                                "finished_at": _now_iso(),
                            }
                        )
                    admitted = scheduler.select_dispatchable(work_items, now_monotonic=now)
                    for item in admitted:
                        if dry_run:
                            log(f"dry-run: would dispatch {item.key.stage} for {item.target.repo}#{item.key.pr_number} via {item.provider}")
                            continue
                        scheduler.mark_started(item)
                        tracker.start_job(item)
                        fn = _execute_review_item if item.key.stage == "review" else _execute_remediate_item
                        fut = executor.submit(
                            fn,
                            item,
                            cfg,
                            work_dir,
                            slot_pool,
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
                        res = {"repo": item.target.repo, "pr": item.key.pr_number, "stage": item.key.stage, "status": "interrupted"}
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


def _provider_slot_usage(locks_dir: Path, budget: SchedulerBudget) -> dict[str, dict[str, int]]:
    out: dict[str, dict[str, int]] = {}
    for prov in ("claude", "gemini"):
        busy = 0
        for idx in range(budget.max_per_provider):
            if _is_lock_held(locks_dir / f"slot-{prov}-{idx}.lock"):
                busy += 1
        out[prov] = {"busy": busy, "capacity": budget.max_per_provider}
    return out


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
    slots = _provider_slot_usage(locks_dir, cfg.budget)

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
                label_set = set(labels)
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

                rec = {
                    "repo": target.repo,
                    "pr": num,
                    "title": title,
                    "labels": labels,
                    "author_model": author_fam or "",
                    "url": url,
                }
                if cr.FAILED in label_set or cr.REMEDIATION_FAILED in label_set:
                    rec["blocker"] = cr.FAILED if cr.FAILED in label_set else cr.REMEDIATION_FAILED
                    escalated.append(rec)
                elif cr.LABEL in label_set and cr.REMEDIATED in label_set:
                    ready.append(rec)
                elif author_fam is None:
                    untracked.append(rec)
                elif cr.LABEL not in label_set:
                    rec["next_stage"] = "review"
                    rec["provider"] = mapping[author_fam]
                    queued.append(rec)
                elif cfg.enable_remediation and target.remediate:
                    rec["next_stage"] = "remediate"
                    rec["provider"] = author_fam
                    queued.append(rec)
                else:
                    ready.append(rec)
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
            "provider_slots": slots,
        },
        "in_flight": in_flight,
        "queued": queued,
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
            lines.append(
                f"  {ref:<32} {j['stage']:<9} ({j['provider']})  {j['phase']:<10} {_fmt_elapsed(j['elapsed_s']):<8} {j['url']}"
            )
    else:
        lines.append("  none")

    lines.append(f"QUEUED ({len(report['queued'])})")
    if report["queued"]:
        for q in report["queued"]:
            ref = f"{q['repo']}#{q['pr']}"
            lines.append(f"  {ref:<32} {q['next_stage']:<9} ({q['provider']})  {q['url']}")
    else:
        lines.append("  none")

    lines.append(f"NEEDS OPERATOR ({len(report['escalated'])})")
    if report["escalated"]:
        for e in report["escalated"]:
            ref = f"{e['repo']}#{e['pr']}"
            lines.append(f"  {ref:<32} {e['blocker']:<26} {e['url']}")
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
            lines.append(f"  {ref:<32} {rec.get('stage', '?'):<9}  {rec.get('status', '?')}{dur}")

    return "\n".join(lines)


_SHELL_BUILTINS = frozenset({"true", "false", "cd", "export", "env", "set", "test", "["})


def _extract_leading_binary(cmd_str: str) -> str:
    """Extract the first executable token from a shell check command, skipping `VAR=val` prefixes."""
    tokens = cmd_str.strip().split()
    for tok in tokens:
        if "=" in tok and not tok.startswith(("./", "/")):
            continue
        return tok.strip("\"'")
    return ""


def run_doctor(cfg: WatchConfig, work_dir: Path, *, offline: bool = False) -> dict[str, Any]:
    """Run deterministic host, sandbox, AppArmor, CLI, and repository check-command preflight."""
    checks: list[dict[str, Any]] = []

    def _add(name: str, status: str, detail: str) -> None:
        checks.append({"name": name, "status": status, "detail": detail})

    # 1. Process sandbox & AppArmor profile
    if sys.platform == "linux":
        nnp = _read_proc_no_new_privs("self")
        aa = _read_proc_apparmor("self")
        if "unprivileged_userns" in aa:
            _add("process_apparmor", "fail", f"confined by AppArmor '{aa}' (Playwright userns will fail)")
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

        # 2. bwrap mount-namespace probe
        cr._BWRAP_AVAILABLE = None
        if cr._can_use_bwrap():
            _add("bwrap_sandbox", "ok", "bwrap mount-namespace isolation works")
        else:
            _add("bwrap_sandbox", "fail", "bwrap is missing or blocked from creating user/mount namespaces")

        # 3. Cached Playwright Chromium sandbox smoke test (when present on host)
        pw_cache = Path.home() / ".cache" / "ms-playwright"
        shells = sorted(pw_cache.glob("chromium_headless_shell-*/chrome-*/chrome-headless-shell"))
        if not shells:
            shells = sorted(pw_cache.glob("chromium_headless_shell-*/chrome-*/headless_shell"))
        if not shells:
            shells = sorted(pw_cache.glob("chromium-*/chrome-*/chrome"))
        if shells:
            chrome_bin = shells[-1]
            try:
                cproc = subprocess.run(
                    [str(chrome_bin), "--headless", "--dump-dom", "about:blank"],
                    capture_output=True,
                    text=True,
                    timeout=10,
                    check=False,
                )
                if cproc.returncode == 0:
                    _add("playwright_sandbox", "ok", f"{chrome_bin.name} launched cleanly with Chromium sandbox")
                else:
                    err_tail = (cproc.stderr or cproc.stdout or "").strip()[-200:]
                    _add("playwright_sandbox", "fail", f"{chrome_bin} exited {cproc.returncode}: {err_tail}")
            except (OSError, subprocess.TimeoutExpired) as exc:
                _add("playwright_sandbox", "fail", f"{chrome_bin} failed: {exc}")
        else:
            _add("playwright_sandbox", "skip", "no cached Playwright chromium_headless_shell under ~/.cache/ms-playwright")
    else:
        _add("host_platform", "ok", f"non-Linux platform ({sys.platform})")

    # 4. GitHub CLI & auth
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

    # 5. Model CLIs (`claude` and `agy`)
    for env_var, default_bin, req_flags in (
        ("CLAUDE", "claude", ("--json-schema", "--permission-mode")),
        ("AGY", "agy", ("--json-schema", "--mode")),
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

    # 6. Repository check-command resolution across local checkouts
    discovered = discover_local_checkouts(cfg.local_roots)
    locks_dir = work_dir / "locks"
    missing_specs: list[str] = []
    missing_bins: list[str] = []
    verified_count = 0
    headless_count = 0
    for target in cfg.repos:
        local_dir = resolve_local_repo(target, discovered)
        policy = target.to_policy(owner=cfg.owner, lock_dir=locks_dir, enable_remediation=cfg.enable_remediation)
        if local_dir is None:
            headless_count += 1
            continue

        def _read_local_base(rel: str, _ld: Path = local_dir, _base: str = target.base) -> str | None:
            txt = cr._git_show_file(_ld, f"origin/{_base}", rel)
            if txt is not None:
                return txt
            return cr._git_show_file(_ld, "HEAD", rel)

        spec = cr.resolve_check_spec(policy, _read_local_base)
        if policy.remediate_enabled and spec.mode is cr.CheckMode.STRICT and spec.source is cr.CheckSource.MISSING:
            missing_specs.append(target.repo)
            continue
        if spec.command:
            lead = _extract_leading_binary(spec.command)
            if lead and lead not in _SHELL_BUILTINS:
                if lead.startswith("./"):
                    if not (local_dir / lead[2:]).exists() and _read_local_base(lead[2:]) is None:
                        missing_bins.append(f"{target.repo}:{lead}")
                        continue
                elif not shutil.which(lead) and not (local_dir / ".venv" / "bin" / lead).exists():
                    missing_bins.append(f"{target.repo}:{lead}")
                    continue
        verified_count += 1

    if missing_specs or missing_bins:
        problems = []
        if missing_specs:
            problems.append(f"missing strict check command: {', '.join(missing_specs)}")
        if missing_bins:
            problems.append(f"missing check binary: {', '.join(missing_bins)}")
        _add("repo_check_specs", "fail", "; ".join(problems))
    else:
        _add(
            "repo_check_specs",
            "ok",
            f"{verified_count} local repo(s) verified, {headless_count} remote-only repo(s)",
        )

    ok = not any(c["status"] == "fail" for c in checks)
    return {"ok": ok, "timestamp": _now_iso(), "checks": checks}


def format_doctor_report(report: dict[str, Any]) -> str:
    lines = [f"DOCTOR   {'PASS' if report['ok'] else 'FAIL'} ({report['timestamp']})"]
    for c in report["checks"]:
        tag = c["status"].upper()
        lines.append(f"  [{tag:<4}] {c['name']:<20} {c['detail']}")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Deployable cross-model PR review & remediation watcher.")
    p.add_argument(
        "--config",
        default=os.environ.get("CROSS_REVIEW_CONFIG", ""),
        help="Path to watch-repos.json (or set CROSS_REVIEW_CONFIG)",
    )
    p.add_argument(
        "--work-dir",
        default="",
        help="Ephemeral checkout/lock/status directory (or set CROSS_REVIEW_WORK_DIR)",
    )
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--once", action="store_true", help="Run one bounded-parallel pass and exit (default)")
    mode.add_argument("--daemon", action="store_true", help="Run non-blocking continuous supervisor until SIGTERM/SIGINT")
    mode.add_argument(
        "--ensure-labels",
        action="store_true",
        help="Create all 4 cross-review and remediation labels on configured repos",
    )
    mode.add_argument(
        "--sync-thread-status",
        action="store_true",
        help="Only sync cross-review/threads commit statuses on open cross-reviewed PRs",
    )
    mode.add_argument(
        "--status",
        action="store_true",
        help="Show live fleet daemon health, in-flight phases, queued/escalated/ready PRs, and recent runs",
    )
    mode.add_argument(
        "--doctor",
        action="store_true",
        help="Verify host sandbox/AppArmor, bwrap, Playwright Chromium, gh/claude/agy CLIs, and repo check commands",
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
    p.add_argument("--dry-run", action="store_true", help="Discover and route PRs without cloning, editing, or posting")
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
                    log(f"dry-run: would ensure lifecycle labels on {target.repo}")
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
