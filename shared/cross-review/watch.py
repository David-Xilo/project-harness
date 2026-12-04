#!/usr/bin/env python3
"""Deployable cross-model PR review watcher (runs locally or on a cloud server).

Polls GitHub via one Search API query per tick across any number of configured
repositories and submodules, clones each unreviewed ready PR head into an ephemeral
temporary directory over HTTPS (using `gh` credentials — no local working trees or
SSH keys required), runs the paired read-only reviewer (`agy` or `claude`), posts
inline review comments, and applies `cross-reviewed` / `cross-review-failed`.

usage:
  python3 -I shared/cross-review/watch.py --config CONFIG.json [--once | --daemon]
                                          [--interval 60] [--work-dir DIR]
                                          [--repo OWNER/REPO] [--dry-run]
                                          [--ensure-labels]
"""
from __future__ import annotations

import argparse
import contextlib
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
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent


def _load_crossreview():
    spec = importlib.util.spec_from_file_location("crossreview", HERE / "crossreview.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


cr = _load_crossreview()

DEFAULT_INTERVAL_S = 60
DEFAULT_THREAD_SYNC_INTERVAL_S = 30
DEFAULT_MAX_REVIEWS_PER_TICK = 4
_REPO_SLUG_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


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


@dataclass(frozen=True)
class WatchConfig:
    owner: str
    repos: tuple[RepoTarget, ...]
    claude_model: str | None = None
    claude_effort: str | None = None
    gemini_model: str | None = None
    review_map: dict[str, str] = field(default_factory=lambda: dict(cr.DEFAULT_REVIEW_MAP))
    max_reviews_per_tick: int = DEFAULT_MAX_REVIEWS_PER_TICK

    def by_slug(self) -> dict[str, RepoTarget]:
        return {r.repo.lower(): r for r in self.repos}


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
    default_claude_model = (raw.get("claude_model") or None)
    default_claude_effort = (raw.get("claude_effort") or None)
    default_gemini_model = (raw.get("gemini_model") or None)
    max_per_tick = int(raw.get("max_reviews_per_tick") or DEFAULT_MAX_REVIEWS_PER_TICK)
    if max_per_tick < 1:
        raise ValueError(f"{path}: max_reviews_per_tick must be >= 1")

    raw_repos = raw.get("repos")
    if not isinstance(raw_repos, list) or not raw_repos:
        raise ValueError(f"{path}: 'repos' must be a non-empty list")

    cfg_dir = path.resolve().parent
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

        rmap = cr.parse_review_map(entry["review_map"]) if entry.get("review_map") else None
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
    )


def _slug_from_repository_url(url: str) -> str:
    m = re.search(r"/repos/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)$", (url or "").strip())
    return m.group(1) if m else ""


def discover_candidate_prs(
    cfg: WatchConfig, *, only_repo: str | None = None
) -> list[tuple[RepoTarget, int]]:
    """Find open, non-draft, unlabelled PRs by `cfg.owner` across all configured repos in 1 query."""
    by_slug = cfg.by_slug()
    if only_repo:
        target = by_slug.get(only_repo.lower())
        if target is None:
            raise ValueError(f"--repo {only_repo!r} is not listed in config")
        by_slug = {only_repo.lower(): target}
        query = (
            f"is:pr is:open draft:false repo:{target.repo} author:{cfg.owner} "
            f"-label:{cr.LABEL} -label:{cr.FAILED}"
        )
    else:
        query = (
            f"is:pr is:open draft:false author:{cfg.owner} "
            f"-label:{cr.LABEL} -label:{cr.FAILED}"
        )

    encoded = urllib.parse.quote(query, safe="")
    raw = cr.gh(f"search/issues?q={encoded}&sort=updated&order=desc&per_page=100")
    data = json.loads(raw)
    candidates: list[tuple[RepoTarget, int]] = []
    for item in data.get("items") or []:
        slug = _slug_from_repository_url(str(item.get("repository_url") or ""))
        target = by_slug.get(slug.lower())
        if target is None:
            continue
        number = item.get("number")
        if isinstance(number, int) and number > 0:
            candidates.append((target, number))
    return candidates


def discover_reviewed_open_prs(
    cfg: WatchConfig, *, only_repo: str | None = None
) -> list[tuple[RepoTarget, int]]:
    """Find open `cross-reviewed` PRs by `cfg.owner` across configured repos in 1 query."""
    by_slug = cfg.by_slug()
    if only_repo:
        target = by_slug.get(only_repo.lower())
        if target is None:
            raise ValueError(f"--repo {only_repo!r} is not listed in config")
        by_slug = {only_repo.lower(): target}
        query = f"is:pr is:open repo:{target.repo} author:{cfg.owner} label:{cr.LABEL}"
    else:
        query = f"is:pr is:open author:{cfg.owner} label:{cr.LABEL}"

    encoded = urllib.parse.quote(query, safe="")
    raw = cr.gh(f"search/issues?q={encoded}&sort=updated&order=desc&per_page=100")
    data = json.loads(raw)
    found: list[tuple[RepoTarget, int]] = []
    for item in data.get("items") or []:
        slug = _slug_from_repository_url(str(item.get("repository_url") or ""))
        target = by_slug.get(slug.lower())
        if target is None:
            continue
        number = item.get("number")
        if isinstance(number, int) and number > 0:
            found.append((target, number))
    return found


def sync_open_pr_thread_statuses(
    cfg: WatchConfig,
    *,
    only_repo: str | None = None,
    dry_run: bool = False,
) -> int:
    """Sync `cross-review/threads` commit status for all open `cross-reviewed` PRs."""
    prs = discover_reviewed_open_prs(cfg, only_repo=only_repo)
    if not prs:
        return 0
    updated = 0
    for target, pr_num in prs:
        try:
            state, desc, unresolved, changed = cr.sync_thread_status(
                pr_num,
                repo_slug=target.repo,
                dry_run=dry_run,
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
    with open(lock_path, "w", encoding="utf-8") as f:
        try:
            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise cr.LockBusyError(f"another process holds {lock_name}") from None
        try:
            yield
        finally:
            fcntl.flock(f.fileno(), fcntl.LOCK_UN)


def _write_status(work_dir: Path, payload: dict[str, Any]) -> None:
    work_dir.mkdir(parents=True, exist_ok=True)
    tmp = work_dir / "status.json.tmp"
    dst = work_dir / "status.json"
    tmp.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    tmp.replace(dst)


def run_tick(
    cfg: WatchConfig,
    work_dir: Path,
    *,
    only_repo: str | None = None,
    dry_run: bool = False,
    sync_threads: bool = True,
) -> dict[str, Any]:
    """Run one discovery + review tick. Returns structured summary dict."""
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
                return sync_open_pr_thread_statuses(cfg, only_repo=only_repo, dry_run=dry_run)
        except cr.LockBusyError:
            log("tick: skipped thread status sync (another sync holds thread-sync.lock)")
            return 0
        except Exception as exc:  # noqa: BLE001
            log(f"tick: thread status sync error: {exc}", err=True)
            summary["thread_status_sync_error"] = str(exc)
            return 0

    candidates = discover_candidate_prs(cfg, only_repo=only_repo)
    summary["candidates"] = len(candidates)
    if not candidates:
        log(f"tick: 0 unreviewed ready PRs across {len(cfg.repos)} configured repo(s)")
    else:
        if sync_threads:
            summary["thread_statuses_updated"] += _run_thread_sync()
        locks_dir = work_dir / "locks"
        checkouts_dir = work_dir / "checkouts"
        checkouts_dir.mkdir(parents=True, exist_ok=True)

        reviewed_this_tick = 0
        for target, pr_num in candidates:
            if reviewed_this_tick >= cfg.max_reviews_per_tick:
                log(f"tick: reached max_reviews_per_tick={cfg.max_reviews_per_tick}; deferring remaining PRs")
                break

            # Quick live pre-route before paying clone cost (handles base-branch mismatch,
            # missing Author-model, or labels applied since Search index updated).
            try:
                live_pr = json.loads(cr.fetch(f"repos/{target.repo}/pulls/{pr_num}"))
            except Exception as exc:  # noqa: BLE001
                log(f"{target.repo}#{pr_num}: failed to fetch live PR: {exc}", err=True)
                summary["failed"] += 1
                summary["results"].append({"repo": target.repo, "pr": pr_num, "status": "fetch_error"})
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
                summary["skipped"] += 1
                summary["results"].append(
                    {"repo": target.repo, "pr": pr_num, "status": "skipped", "reason": reason}
                )
                continue

            if dry_run:
                model_name = (
                    cr.selected_claude_model(override=target.claude_model)
                    if reviewer == "claude"
                    else cr.selected_gemini_model(override=target.gemini_model)
                )
                log(f"{target.repo}#{pr_num}: would review via {reviewer} ({model_name}; {reason})")
                summary["reviewed"] += 1
                summary["results"].append(
                    {"repo": target.repo, "pr": pr_num, "status": "would_review", "reviewer": reviewer}
                )
                reviewed_this_tick += 1
                continue

            pr_start = time.monotonic()
            safe_slug = re.sub(r"[^A-Za-z0-9_.-]+", "-", target.repo)
            tmp_checkout = Path(
                tempfile.mkdtemp(prefix=f"{safe_slug}-pr-{pr_num}-", dir=str(checkouts_dir))
            )
            try:
                log(f"{target.repo}#{pr_num}: cloning PR head for {reviewer} review ({reason})")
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
                )
                elapsed = round(time.monotonic() - pr_start, 1)
                if code == 0:
                    log(f"{target.repo}#{pr_num}: done via {reviewer} in {elapsed}s")
                    summary["reviewed"] += 1
                    summary["results"].append(
                        {"repo": target.repo, "pr": pr_num, "status": "reviewed", "reviewer": reviewer, "duration_s": elapsed}
                    )
                else:
                    log(f"{target.repo}#{pr_num}: review failed via {reviewer} in {elapsed}s", err=True)
                    summary["failed"] += 1
                    summary["results"].append(
                        {"repo": target.repo, "pr": pr_num, "status": "failed", "reviewer": reviewer, "duration_s": elapsed}
                    )
                reviewed_this_tick += 1
            except Exception as exc:  # noqa: BLE001
                log(f"{target.repo}#{pr_num}: clone/review error: {exc}", err=True)
                summary["failed"] += 1
                summary["results"].append({"repo": target.repo, "pr": pr_num, "status": "error"})
            finally:
                shutil.rmtree(tmp_checkout, ignore_errors=True)

    if sync_threads:
        summary["thread_statuses_updated"] += _run_thread_sync()
    summary["duration_s"] = round(time.monotonic() - started, 2)
    if not dry_run:
        _write_status(work_dir, summary)
    return summary


def default_work_dir() -> Path:
    if os.environ.get("CROSS_REVIEW_WORK_DIR"):
        return Path(os.environ["CROSS_REVIEW_WORK_DIR"])
    xdg = os.environ.get("XDG_CACHE_HOME")
    if xdg:
        return Path(xdg) / "project-harness-cross-review"
    return Path.home() / ".cache" / "project-harness-cross-review"


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Deployable cross-model PR review watcher.")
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
    mode.add_argument("--once", action="store_true", help="Run one poll tick and exit (default)")
    mode.add_argument("--daemon", action="store_true", help="Poll continuously until SIGTERM/SIGINT")
    mode.add_argument(
        "--ensure-labels",
        action="store_true",
        help="Create cross-reviewed and cross-review-failed labels on all configured repos",
    )
    mode.add_argument(
        "--sync-thread-status",
        action="store_true",
        help="Only sync cross-review/threads commit statuses on open cross-reviewed PRs",
    )
    p.add_argument(
        "--interval",
        type=int,
        default=int(os.environ.get("CROSS_REVIEW_INTERVAL", str(DEFAULT_INTERVAL_S))),
        help=f"Seconds between review ticks in --daemon mode (default {DEFAULT_INTERVAL_S})",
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
        help="Skip thread-status syncing during --once/--daemon ticks (use when a separate --sync-thread-status timer runs)",
    )
    p.add_argument("--repo", default="", help="Restrict this run to one configured owner/repo")
    p.add_argument("--dry-run", action="store_true", help="Discover and route PRs without cloning or posting")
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
                    log(f"dry-run: would ensure labels on {target.repo}")
                else:
                    cr.ensure_stop_labels(target.repo)
                    log(f"labels ok: {target.repo}")
            except Exception as exc:  # noqa: BLE001
                log(f"labels failed on {target.repo}: {exc}", err=True)
                failed = 1
        return failed

    work_dir = Path(args.work_dir) if args.work_dir else default_work_dir()
    only_repo = args.repo.strip() or None

    if args.sync_thread_status:
        try:
            with watcher_lock(work_dir, "thread-sync.lock"):
                sync_open_pr_thread_statuses(cfg, only_repo=only_repo, dry_run=args.dry_run)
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
        stop_event = threading.Event()

        def _handle_stop(signum, _frame):
            log(f"received signal {signum}; shutting down after current tick")
            stop_event.set()

        signal.signal(signal.SIGTERM, _handle_stop)
        signal.signal(signal.SIGINT, _handle_stop)

        sync_thread: threading.Thread | None = None
        if not args.no_thread_sync:

            def _thread_sync_loop() -> None:
                while not stop_event.is_set():
                    try:
                        with watcher_lock(work_dir, "thread-sync.lock"):
                            sync_open_pr_thread_statuses(cfg, only_repo=only_repo, dry_run=args.dry_run)
                    except cr.LockBusyError:
                        log("sync skipped: another thread-status sync holds thread-sync.lock")
                    except Exception as exc:  # noqa: BLE001
                        log(f"background thread status sync error: {exc}", err=True)
                    stop_event.wait(args.thread_sync_interval)

            sync_thread = threading.Thread(
                target=_thread_sync_loop, name="cross-review-thread-sync", daemon=True
            )
            sync_thread.start()

        log(
            f"watcher daemon starting: {len(cfg.repos)} repo(s), interval={args.interval}s, "
            f"thread_sync={'off' if args.no_thread_sync else f'{args.thread_sync_interval}s'}, work_dir={work_dir}"
        )
        while not stop_event.is_set():
            try:
                with watcher_lock(work_dir, "watch.lock"):
                    run_tick(
                        cfg,
                        work_dir,
                        only_repo=only_repo,
                        dry_run=args.dry_run,
                        sync_threads=False,
                    )
            except cr.LockBusyError:
                log("tick skipped: another watcher instance holds watch.lock")
            except Exception as exc:  # noqa: BLE001
                log(f"tick error: {exc}", err=True)
            stop_event.wait(args.interval)
        if sync_thread is not None:
            sync_thread.join(timeout=5)
        log("watcher daemon stopped cleanly")
        return 0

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
        log("tick skipped: another watcher tick is still running")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
