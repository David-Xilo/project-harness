#!/usr/bin/env python3
"""Deployable single-process cross-model PR review and Stage-2 remediation reconciler.

Uses ONE batched GraphQL sweep across configured repositories (zero REST `/search/issues`
polling) backed by a lightweight stdlib SQLite WAL state cache (`state.db`):
  1. Sweep all open ready PRs across configured repos in 1 batched GraphQL query (chunks of 25),
     tracking `rateLimit` and backing off exponentially on 403/rate-limit/network errors.
  2. Automatically prune merged/closed PRs from `state.db` (only for repos whose sweep succeeded)
     and skip unchanged idle PRs with zero extra GitHub API calls.
  3. Reconcile only new/changed (`dirty`) PRs via full trust-bounded `fetch_pr_snapshot`,
     Lean-verified `plan_pr_action`, and inline `cross-review/threads` commit-status sync.
  4. Dispatch from the `prs` table as a bounded priority queue (`escalate_protected` ->
     Stage-1 `review` -> Stage-2 `remediate` across disjoint repos) using adaptive 20s active /
     60s idle cadence.

usage:
  python3 -I shared/cross-review/watch.py --config CONFIG.json [--once | --daemon | --status | --doctor]
                                          [--interval 20] [--idle-interval 60] [--work-dir DIR]
                                          [--json] [--live] [--offline] [--repo OWNER/REPO]
                                          [--dry-run] [--ensure-labels] [--sync-thread-status]
"""

from __future__ import annotations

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
from pathlib import Path
import random
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import threading
import time
from typing import Any

HERE = Path(__file__).resolve().parent


def _load_sibling(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, HERE / filename)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


cr = _load_sibling("crossreview", "crossreview.py")
st = _load_sibling("crossreview_state", "state.py")

DEFAULT_INTERVAL_S = 20
DEFAULT_IDLE_INTERVAL_S = 60
DEFAULT_MAX_REVIEWS_PER_TICK = 4
DEFAULT_MAX_WORKERS = 4
DEFAULT_MAX_PER_PROVIDER = 2
DEFAULT_MAX_REMEDIATIONS = 1
DEFAULT_RETRY_COOLDOWN_S = 300
CONTENTION_COOLDOWN_S = 30
LOW_QUOTA_THRESHOLD = 500
LOW_QUOTA_MIN_INTERVAL_S = 120
SWEEP_BATCH_SIZE = 25
BACKOFF_STEPS_S = (30, 60, 120, 300)
_REPO_SLUG_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_RATE_LIMIT_ERR_RE = re.compile(
    r"rate[ _-]?limit|secondary rate limit|abuse|HTTP 403|HTTP 429|HTTP 50[234]",
    re.IGNORECASE,
)


class SweepError(RuntimeError):
    """Raised when a batched GraphQL sweep fails or hits GitHub rate limiting."""

    def __init__(self, message: str, *, rate_limited: bool = False) -> None:
        super().__init__(message)
        self.rate_limited = rate_limited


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
    head_sha: str = ""


@dataclass(frozen=True)
class SweepResult:
    prs: list[st.SweepPr]
    succeeded_repos: set[str]
    failed_repos: dict[str, str]
    rate_limit: dict[str, Any]
    reviews_posted_by_pr: dict[tuple[str, int], bool] = field(default_factory=dict)


def _now_iso() -> str:
    return st.now_iso()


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


def _pr_selection_fields(*, include_reviews: bool) -> str:
    extra = ""
    if include_reviews:
        extra = (
            " timelineItems(last: 20, itemTypes: [UNLABELED_EVENT]) { "
            "nodes { ... on UnlabeledEvent { createdAt label { name } } } } "
            "reviews(last: 20) { nodes { body state submittedAt author { login } } } "
        )
    return (
        "number title url updatedAt isDraft mergeable mergeStateStatus baseRefName headRefOid body "
        "author { login } "
        "labels(first: 50) { nodes { name } } "
        "reviewThreads(first: 50) { totalCount pageInfo { hasNextPage endCursor } nodes { isResolved } } "
        f"{extra}"
        "commits(last: 1) { nodes { commit { oid "
        f"status {{ context(name: {json.dumps(cr.THREAD_STATUS_CONTEXT)}) {{ state description }} }} "
        "statusCheckRollup { state } "
        "} } }"
    )


def _graphql_raw(query: str) -> dict[str, Any]:
    try:
        raw = cr.gh("graphql", "-f", f"query={query}")
    except subprocess.CalledProcessError as exc:
        err_txt = (exc.stderr or exc.stdout or str(exc)).strip()
        if _RATE_LIMIT_ERR_RE.search(err_txt):
            raise SweepError(err_txt[:300], rate_limited=True) from None
        # `gh api graphql` exits non-zero whenever the JSON payload contains any `errors` entry,
        # even when other aliased repos in the batch succeeded in `data`. Parse `exc.stdout` first
        # so per-repo errors can be isolated by `sweep_open_prs` without aborting healthy repos.
        stdout_txt = (exc.stdout or "").strip()
        if stdout_txt:
            try:
                parsed_partial = json.loads(stdout_txt)
            except json.JSONDecodeError:
                parsed_partial = None
            if isinstance(parsed_partial, dict) and isinstance(parsed_partial.get("data"), dict):
                partial_errors = parsed_partial.get("errors") or []
                partial_err_str = json.dumps(partial_errors)
                if _RATE_LIMIT_ERR_RE.search(partial_err_str):
                    raise SweepError(f"GitHub GraphQL error: {partial_err_str[:300]}", rate_limited=True) from None
                return parsed_partial
        raise SweepError(err_txt[:300], rate_limited=False) from None
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise SweepError(f"invalid GraphQL JSON response: {exc}") from None
    if not isinstance(parsed, dict):
        raise SweepError("GraphQL response was not a JSON object")
    errors = parsed.get("errors") or []
    if errors:
        err_str = json.dumps(errors)
        if _RATE_LIMIT_ERR_RE.search(err_str) or not parsed.get("data"):
            raise SweepError(f"GitHub GraphQL error: {err_str[:300]}", rate_limited=bool(_RATE_LIMIT_ERR_RE.search(err_str)))
    return parsed


def _paginate_pr_unresolved_threads(repo_slug: str, pr_number: int, cursor: str) -> int:
    """Count remaining unresolved review threads beyond the initial sweep page (`reviewThreads(first: 50)`)."""
    owner, name = repo_slug.split("/", 1)
    extra_unresolved = 0
    cur: str | None = cursor
    while cur:
        q = (
            f"query {{ repository(owner: {json.dumps(owner)}, name: {json.dumps(name)}) {{ "
            f"pullRequest(number: {int(pr_number)}) {{ "
            f"reviewThreads(first: 100, after: {json.dumps(cur)}) {{ "
            "pageInfo { hasNextPage endCursor } nodes { isResolved } } } } }"
        )
        resp = _graphql_raw(q)
        pr_obj = ((resp.get("data") or {}).get("repository") or {}).get("pullRequest") or {}
        rt_conn = pr_obj.get("reviewThreads") or {}
        for t in rt_conn.get("nodes") or []:
            if isinstance(t, dict) and not t.get("isResolved"):
                extra_unresolved += 1
        pinfo = rt_conn.get("pageInfo") or {}
        cur = str(pinfo.get("endCursor") or "") if pinfo.get("hasNextPage") else None
    return extra_unresolved


def _parse_swept_pr_node(
    repo_slug: str,
    node: dict[str, Any],
    *,
    expected_owner: str,
    include_reviews: bool,
) -> tuple[st.SweepPr | None, bool]:
    if not isinstance(node, dict):
        return None, False
    if bool(node.get("isDraft")):
        return None, False
    author_login = str(((node.get("author") or {}).get("login")) or "").strip()
    if expected_owner and author_login.lower() != expected_owner.strip().lower():
        return None, False
    number = node.get("number")
    if not isinstance(number, int) or number <= 0:
        return None, False

    head_sha = str(node.get("headRefOid") or "")
    labels = tuple(
        sorted(
            str(lbl.get("name") or "")
            for lbl in (((node.get("labels") or {}).get("nodes")) or [])
            if isinstance(lbl, dict) and lbl.get("name")
        )
    )
    rt_obj = node.get("reviewThreads") or {}
    t_nodes = rt_obj.get("nodes") or []
    unresolved = sum(1 for t in t_nodes if isinstance(t, dict) and not t.get("isResolved"))
    rt_pinfo = rt_obj.get("pageInfo") or {}
    if rt_pinfo.get("hasNextPage") and rt_pinfo.get("endCursor"):
        unresolved += _paginate_pr_unresolved_threads(repo_slug, number, str(rt_pinfo["endCursor"]))
    tc_raw = rt_obj.get("totalCount")
    total_threads = int(tc_raw) if isinstance(tc_raw, int) and not isinstance(tc_raw, bool) else len(t_nodes)

    st_state, st_desc, rollup_state = "", "", ""
    c_nodes = ((node.get("commits") or {}).get("nodes")) or []
    if c_nodes:
        commit = (c_nodes[0] or {}).get("commit") or {}
        commit_oid = str(commit.get("oid") or "")
        if not commit_oid or not head_sha or commit_oid == head_sha:
            ctx = (commit.get("status") or {}).get("context")
            if isinstance(ctx, dict) and ctx.get("state"):
                st_state = str(ctx["state"]).lower()
                st_desc = str(ctx.get("description") or "")
            rollup = commit.get("statusCheckRollup")
            if isinstance(rollup, dict) and rollup.get("state"):
                rollup_state = str(rollup["state"]).upper()

    trusted_posted = False
    if include_reviews:
        unlabeled_evs = ((node.get("timelineItems") or {}).get("nodes")) or []
        last_unlabeled = max(
            (
                str(ev.get("createdAt") or "")
                for ev in unlabeled_evs
                if isinstance(ev, dict) and ((ev.get("label") or {}).get("name") in cr.STOP_LABELS)
            ),
            default="",
        )
        revs_raw = [r for r in (((node.get("reviews") or {}).get("nodes")) or []) if isinstance(r, dict)]
        eff_owner = expected_owner or (repo_slug.split("/", 1)[0] if "/" in repo_slug else "")
        trusted_posted = any(
            cr._is_trusted_posted_review(r, expected_owner=eff_owner, since_ts=last_unlabeled)[0]
            for r in revs_raw
        )

    sp = st.SweepPr(
        repo=repo_slug,
        pr_number=number,
        title=str(node.get("title") or ""),
        url=str(node.get("url") or f"https://github.com/{repo_slug}/pull/{number}"),
        author_login=author_login,
        base_ref=str(node.get("baseRefName") or ""),
        head_sha=head_sha,
        is_draft=False,
        updated_at=str(node.get("updatedAt") or ""),
        body=str(node.get("body") or ""),
        labels=labels,
        unresolved_threads=unresolved,
        live_status_state=st_state,
        live_status_desc=st_desc,
        rollup_state=rollup_state,
        total_review_threads=total_threads,
        mergeable=str(node.get("mergeable") or "").upper(),
        merge_state_status=str(node.get("mergeStateStatus") or "").upper(),
    )
    return sp, trusted_posted


def _paginate_repo_open_prs(
    target: RepoTarget,
    cursor: str,
    *,
    expected_owner: str,
    include_reviews: bool,
) -> tuple[list[st.SweepPr], dict[tuple[str, int], bool], dict[str, Any]]:
    owner, name = target.repo.split("/", 1)
    fields = _pr_selection_fields(include_reviews=include_reviews)
    extra_prs: list[st.SweepPr] = []
    extra_trusted: dict[tuple[str, int], bool] = {}
    last_rl: dict[str, Any] = {}
    cur: str | None = cursor
    while cur:
        q = (
            "query { rateLimit { cost remaining resetAt } "
            f"repo: repository(owner: {json.dumps(owner)}, name: {json.dumps(name)}) {{ "
            f"pullRequests(states: [OPEN], first: 30, after: {json.dumps(cur)}, "
            f"orderBy: {{field: UPDATED_AT, direction: DESC}}) {{ "
            f"pageInfo {{ hasNextPage endCursor }} nodes {{ {fields} }} }} }} }}"
        )
        resp = _graphql_raw(q)
        data = resp.get("data") or {}
        if isinstance(data.get("rateLimit"), dict):
            last_rl = data["rateLimit"]
        pr_conn = ((data.get("repo") or {}).get("pullRequests")) or {}
        for node in pr_conn.get("nodes") or []:
            sp, trp = _parse_swept_pr_node(
                target.repo, node, expected_owner=expected_owner, include_reviews=include_reviews
            )
            if sp is not None:
                extra_prs.append(sp)
                extra_trusted[(sp.repo.lower(), sp.pr_number)] = trp
        pinfo = pr_conn.get("pageInfo") or {}
        cur = str(pinfo.get("endCursor") or "") if pinfo.get("hasNextPage") else None
    return extra_prs, extra_trusted, last_rl


def sweep_open_prs(
    cfg: WatchConfig,
    *,
    only_repo: str | None = None,
    include_reviews: bool = False,
) -> SweepResult:
    """Fetch all open ready owner PRs across configured repos using batched GraphQL (zero Search API)."""
    targets = cfg.repos
    if only_repo:
        target_one = cfg.by_slug().get(only_repo.lower())
        if target_one is None:
            raise ValueError(f"--repo {only_repo!r} is not listed in config")
        targets = (target_one,)

    fields = _pr_selection_fields(include_reviews=include_reviews)
    all_prs: list[st.SweepPr] = []
    succeeded: set[str] = set()
    failed: dict[str, str] = {}
    trusted_map: dict[tuple[str, int], bool] = {}
    rate_limit: dict[str, Any] = {}

    for start in range(0, len(targets), SWEEP_BATCH_SIZE):
        chunk = targets[start : start + SWEEP_BATCH_SIZE]
        alias_map: dict[str, RepoTarget] = {}
        repo_queries: list[str] = []
        for idx, target in enumerate(chunk):
            owner, name = target.repo.split("/", 1)
            alias = f"r{idx}"
            alias_map[alias] = target
            repo_queries.append(
                f"{alias}: repository(owner: {json.dumps(owner)}, name: {json.dumps(name)}) {{ "
                "pullRequests(states: [OPEN], first: 15, orderBy: {field: UPDATED_AT, direction: DESC}) { "
                f"pageInfo {{ hasNextPage endCursor }} nodes {{ {fields} }} }} }}"
            )
        query = "query { rateLimit { cost remaining resetAt } " + " ".join(repo_queries) + " }"
        resp = _graphql_raw(query)
        data = resp.get("data") or {}
        if isinstance(data.get("rateLimit"), dict):
            rate_limit = data["rateLimit"]

        err_by_alias: dict[str, str] = {}
        for err in resp.get("errors") or []:
            if not isinstance(err, dict):
                continue
            epath = err.get("path") or []
            if epath and isinstance(epath[0], str):
                err_by_alias[epath[0]] = str(err.get("message") or "GraphQL repo error")

        for alias, target in alias_map.items():
            repo_obj = data.get(alias)
            if not isinstance(repo_obj, dict) or alias in err_by_alias:
                failed[target.repo] = err_by_alias.get(alias, "repository unavailable in GraphQL response")
                continue
            pr_conn = repo_obj.get("pullRequests") or {}
            repo_ok = True
            try:
                for node in pr_conn.get("nodes") or []:
                    sp, trp = _parse_swept_pr_node(
                        target.repo, node, expected_owner=cfg.owner, include_reviews=include_reviews
                    )
                    if sp is not None:
                        all_prs.append(sp)
                        trusted_map[(sp.repo.lower(), sp.pr_number)] = trp
            except SweepError as exc:
                if exc.rate_limited:
                    raise
                failed[target.repo] = str(exc)
                repo_ok = False
            pinfo = pr_conn.get("pageInfo") or {}
            if repo_ok and pinfo.get("hasNextPage") and pinfo.get("endCursor"):
                try:
                    more_prs, more_trp, more_rl = _paginate_repo_open_prs(
                        target,
                        str(pinfo["endCursor"]),
                        expected_owner=cfg.owner,
                        include_reviews=include_reviews,
                    )
                    all_prs.extend(more_prs)
                    trusted_map.update(more_trp)
                    if more_rl:
                        rate_limit = more_rl
                except SweepError as exc:
                    if exc.rate_limited:
                        raise
                    failed[target.repo] = str(exc)
                    repo_ok = False
            if repo_ok:
                succeeded.add(target.repo.lower())

    return SweepResult(
        prs=all_prs,
        succeeded_repos=succeeded,
        failed_repos=failed,
        rate_limit=rate_limit,
        reviews_posted_by_pr=trusted_map,
    )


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
        st_res = lock_path.stat()
    except OSError:
        return False
    inodes = flock_inodes if flock_inodes is not None else _proc_locks_flock_inodes()
    if inodes is not None and (os.major(st_res.st_dev), os.minor(st_res.st_dev), st_res.st_ino) in inodes:
        return True
    try:
        txt = lock_path.read_text(encoding="utf-8", errors="replace").strip()
        return _is_pid_alive(int(txt)) if txt else False
    except (OSError, ValueError):
        return False


def _is_pr_locked(locks_dir: Path, repo_slug: str, pr_number: int) -> bool:
    slug = re.sub(r"[^A-Za-z0-9_.-]+", "-", repo_slug or "repo")
    return _is_lock_held(locks_dir / f"cross-review-{slug}-pr-{pr_number}.lock")


def sync_open_pr_thread_statuses(
    cfg: WatchConfig,
    *,
    work_dir: Path | None = None,
    only_repo: str | None = None,
    dry_run: bool = False,
) -> int:
    """One-shot thread-status sync across open PRs using batched GraphQL (zero Search API)."""
    sweep = sweep_open_prs(cfg, only_repo=only_repo, include_reviews=False)
    locks_dir = (work_dir / "locks") if work_dir is not None else None
    by_slug = cfg.by_slug()
    updated = 0
    for sp in sweep.prs:
        target = by_slug.get(sp.repo.lower())
        if target is None:
            continue
        try:
            active_desc: str | None = None
            if locks_dir is not None and _is_pr_locked(locks_dir, target.repo, sp.pr_number):
                active_desc = "Cross-model review in progress"
            state, desc, unresolved, changed = cr.sync_thread_status(
                sp.pr_number,
                repo_slug=target.repo,
                base=target.base,
                dry_run=dry_run,
                active_phase_desc=active_desc,
                expected_owner=cfg.owner,
            )
            if changed:
                prefix = "would set" if dry_run else "set"
                log(
                    f"{target.repo}#{sp.pr_number}: {prefix} {cr.THREAD_STATUS_CONTEXT}={state} "
                    f"({desc}; unresolved={unresolved})"
                )
                updated += 1
        except Exception as exc:  # noqa: BLE001
            log(f"{target.repo}#{sp.pr_number}: thread status sync error: {exc}", err=True)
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
    """Cross-process non-blocking provider and remediation slots via `flock`."""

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
    """Fair round-robin anti-starvation scheduler enforcing per-provider and disjoint-repo remediation caps."""

    def __init__(self, budget: SchedulerBudget) -> None:
        self.budget = budget
        self._in_flight: dict[tuple[str, int], FleetWorkItem] = {}
        self._active_by_provider: dict[str, int] = {}
        self._active_remediations: int = 0
        self._active_remediation_repos: set[str] = set()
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
        rem_repos = set(self._active_remediation_repos)
        seen_prs = set(self._in_flight.keys())

        escalations = [c for c in candidates if c.key.stage == "escalate_protected"]
        reviews = [c for c in candidates if c.key.stage == "review"]
        remediations = [c for c in candidates if c.key.stage == "remediate"]
        unblocks = [c for c in candidates if c.key.stage == "unblock"]
        ordered = (
            self.interleave_round_robin(escalations)
            + self.interleave_round_robin(reviews)
            + self.interleave_round_robin(remediations)
            + self.interleave_round_robin(unblocks)
        )

        for item in ordered:
            if len(self._in_flight) + len(admitted) >= cap:
                break
            rkey = item.key.repo_slug.lower()
            pr_pair = (rkey, item.key.pr_number)
            if pr_pair in seen_prs:
                continue
            cd_until = self._cooldown_until.get(item.key, 0.0)
            if cd_until > now_monotonic:
                continue
            if item.key.stage in ("remediate", "unblock"):
                if rem_count >= self.budget.max_remediations:
                    continue
                if rkey in rem_repos:
                    continue
                if prov_counts.get(item.provider, 0) >= self.budget.max_per_provider:
                    continue
                rem_count += 1
                rem_repos.add(rkey)
                prov_counts[item.provider] = prov_counts.get(item.provider, 0) + 1
            elif item.key.stage == "review":
                if prov_counts.get(item.provider, 0) >= self.budget.max_per_provider:
                    continue
                prov_counts[item.provider] = prov_counts.get(item.provider, 0) + 1

            admitted.append(item)
            seen_prs.add(pr_pair)
        return admitted

    def mark_started(self, item: FleetWorkItem) -> None:
        rkey = item.key.repo_slug.lower()
        pr_pair = (rkey, item.key.pr_number)
        self._in_flight[pr_pair] = item
        if item.key.stage in ("remediate", "unblock"):
            self._active_remediations += 1
            self._active_remediation_repos.add(rkey)
            self._active_by_provider[item.provider] = self._active_by_provider.get(item.provider, 0) + 1
        elif item.key.stage == "review":
            self._active_by_provider[item.provider] = self._active_by_provider.get(item.provider, 0) + 1

    def mark_finished(self, item: FleetWorkItem, *, transient_error: bool, now_monotonic: float) -> None:
        rkey = item.key.repo_slug.lower()
        pr_pair = (rkey, item.key.pr_number)
        self._in_flight.pop(pr_pair, None)
        if item.key.stage in ("remediate", "unblock"):
            self._active_remediations = max(0, self._active_remediations - 1)
            self._active_remediation_repos.discard(rkey)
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
    """Pure 3-stage daemon dispatch decision matching `CrossReviewSpec.daemonDispatch`."""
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
    if isinstance(action, cr.UnblockAction):
        return "dispatch_unblock"
    if isinstance(action, cr.EscalateProtectedAction):
        return "dispatch_escalate_protected"
    return "dispatch_review"


def _state_db_path(work_dir: Path) -> Path:
    return work_dir / "state.db"


class PollBackoff:
    """Adaptive poll cadence + exponential backoff with jitter on sweep or rate-limit errors."""

    def __init__(self, *, active_interval_s: int = DEFAULT_INTERVAL_S, idle_interval_s: int = DEFAULT_IDLE_INTERVAL_S) -> None:
        self.active_interval_s = max(10, int(active_interval_s))
        self.idle_interval_s = max(self.active_interval_s, int(idle_interval_s))
        self.consecutive_errors = 0

    def next_delay_after_success(self, *, has_work: bool, graphql_remaining: int | None = None) -> float:
        self.consecutive_errors = 0
        base = float(self.active_interval_s if has_work else self.idle_interval_s)
        if graphql_remaining is not None and graphql_remaining < LOW_QUOTA_THRESHOLD:
            return max(base, float(LOW_QUOTA_MIN_INTERVAL_S))
        return base

    def next_delay_after_error(self, *, jitter: bool = True) -> float:
        self.consecutive_errors += 1
        idx = min(self.consecutive_errors - 1, len(BACKOFF_STEPS_S) - 1)
        delay = float(BACKOFF_STEPS_S[idx])
        if jitter:
            delay += random.uniform(1.0, 8.0)
        return delay


def _reconcile_one_pr(
    row: st.PrRecord,
    target: RepoTarget,
    cfg: WatchConfig,
    store: st.StateStore,
    *,
    locks_dir: Path,
    scheduler: WorkScheduler | None = None,
    dry_run: bool = False,
) -> tuple[str, int]:
    """Fetch full PR snapshot for one `dirty` row, sync commit status if drifted, and persist phase.

    Returns `(new_phase, status_updated_int)`.
    """
    if scheduler is not None and scheduler.is_in_flight(target.repo, row.pr_number):
        return row.phase, 0
    if _is_pr_locked(locks_dir, target.repo, row.pr_number):
        return row.phase, 0

    policy = target.to_policy(owner=cfg.owner, lock_dir=locks_dir, default_remediate=cfg.remediate)
    snap = cr.fetch_pr_snapshot(target.repo, row.pr_number, expected_owner=cfg.owner)
    action = cr.plan_pr_action(snap, policy, allow_failed=False, remediate_enabled=policy.remediate_enabled)

    mapping = dict(target.review_map or cfg.review_map or cr.DEFAULT_REVIEW_MAP)
    author_fam, _ = cr._author_family_from_body(snap.body, mapping)
    reviewer_fam = mapping.get(author_fam, "") if author_fam else ""
    trusted_posted = (
        (reviewer_fam in snap.trusted_reviews_since_reset)
        if reviewer_fam
        else bool(snap.trusted_reviews_since_reset)
    )

    pr_meta = {
        "labels": snap.labels,
        "body": snap.body,
        "baseRefName": snap.base_ref,
        "isDraft": snap.is_draft,
        "unaddressed_off_diff": len(snap.off_diff_findings),
        "trusted_review_posted": trusted_posted,
    }
    desired_state, desired_desc = cr._desired_gate_status(
        snap.total_unresolved_threads,
        pr_meta,
        base=target.base,
        active_phase_desc=None,
    )
    status_updated = 0
    status_sync_failed = False
    live_state, live_desc = snap.live_thread_status or ("", "")
    if snap.head_sha and (live_state, live_desc) != (desired_state, desired_desc):
        if dry_run:
            log(
                f"{target.repo}#{row.pr_number}: would set {cr.THREAD_STATUS_CONTEXT}={desired_state} "
                f"({desired_desc}; unresolved={snap.total_unresolved_threads})"
            )
            status_updated = 1
        else:
            try:
                cr.post_commit_status(target.repo, snap.head_sha, desired_state, desired_desc)
                live_state, live_desc = desired_state, desired_desc
                status_updated = 1
                log(
                    f"{target.repo}#{row.pr_number}: set {cr.THREAD_STATUS_CONTEXT}={desired_state} "
                    f"({desired_desc}; unresolved={snap.total_unresolved_threads})"
                )
            except Exception as exc:  # noqa: BLE001
                status_sync_failed = True
                log(f"{target.repo}#{row.pr_number}: status sync error: {exc}", err=True)

    phase: str
    provider = ""
    reason = ""
    if isinstance(action, (cr.ReviewAction, cr.HealReviewedAction)):
        phase = "queued_review"
        provider = action.reviewer
        reason = action.reason
    elif isinstance(action, cr.EscalateProtectedAction):
        phase = "queued_escalate"
        provider = action.author
        reason = action.reason
    elif isinstance(action, cr.RemediateAction):
        phase = "queued_remediate"
        provider = action.author
        reason = action.reason
    elif isinstance(action, cr.UnblockAction):
        phase = "queued_unblock"
        provider = action.author
        reason = action.reason
    else:
        assert isinstance(action, cr.SkipAction)
        if action.stage == cr.PrStage.READY:
            if author_fam and cr.LABEL in snap.labels and not trusted_posted:
                phase = "waiting"
                reason = "cross-reviewed with 0 reviews posted"
            elif snap.is_conflicting:
                phase = "waiting"
                reason = "merge conflict with base branch"
            elif snap.is_behind_strict:
                phase = "waiting"
                reason = "branch behind base (update required)"
            elif snap.is_mergeable_unknown:
                phase = "waiting"
                reason = "mergeability check pending"
            elif snap.failing_checks:
                phase = "waiting"
                reason = f"CI failing: {', '.join(c.name for c in snap.failing_checks[:3])}"
            elif snap.pending_checks:
                phase = "waiting"
                reason = f"CI pending: {', '.join(c.name for c in snap.pending_checks[:3])}"
            else:
                phase = "ready"
                reason = action.reason
        elif action.stage in (
            cr.PrStage.REVIEW_FAILED,
            cr.PrStage.REMEDIATION_FAILED,
            cr.PrStage.UNBLOCK_FAILED,
            cr.PrStage.NEEDS_AUTHOR,
        ):
            phase = "waiting"
            if cr.FAILED in snap.labels:
                reason = cr.FAILED
            elif cr.REMEDIATION_FAILED in snap.labels:
                parts: list[str] = []
                if snap.total_unresolved_threads > 0:
                    parts.append(f"{snap.total_unresolved_threads} unresolved")
                if snap.is_conflicting:
                    parts.append("merge conflict")
                if snap.failing_checks:
                    parts.append(f"CI failing: {', '.join(c.name for c in snap.failing_checks[:2])}")
                suffix = f" ({'; '.join(parts)})" if parts else ""
                reason = f"{cr.REMEDIATION_FAILED}{suffix}"
            elif cr.UNBLOCK_FAILED in snap.labels:
                parts = []
                if snap.is_conflicting:
                    parts.append("merge conflict")
                elif snap.is_behind_strict:
                    parts.append("behind base")
                if snap.failing_checks:
                    parts.append(f"CI failing: {', '.join(c.name for c in snap.failing_checks[:2])}")
                suffix = f" ({'; '.join(parts)})" if parts else ""
                reason = f"{cr.UNBLOCK_FAILED}{suffix}"
            elif author_fam and cr.LABEL in snap.labels and not trusted_posted:
                reason = "cross-reviewed with 0 reviews posted"
            elif snap.pending_trusted_ci_checks:
                reason = f"CI pending: {', '.join(c.name for c in snap.pending_trusted_ci_checks[:3])}"
            elif snap.is_mergeable_unknown:
                reason = "mergeability check pending"
            elif snap.total_unresolved_threads > 0:
                n = snap.total_unresolved_threads
                reason = f"{n} unresolved thread{'s' if n != 1 else ''}"
            elif snap.off_diff_findings:
                n = len(snap.off_diff_findings)
                reason = f"{n} unaddressed off-diff finding{'s' if n != 1 else ''}"
            elif snap.is_conflicting:
                reason = "merge conflict with base branch"
            elif snap.is_behind_strict:
                reason = "branch behind base (update required)"
            elif snap.failing_codeql_checks:
                n = len(snap.codeql_findings) or len(snap.failing_codeql_checks)
                reason = f"CodeQL failing ({n} alert{'s' if n != 1 else ''})"
            elif snap.failing_checks:
                reason = f"CI failing: {', '.join(c.name for c in snap.failing_checks[:3])}"
            elif snap.pending_checks:
                reason = f"CI pending: {', '.join(c.name for c in snap.pending_checks[:3])}"
            else:
                reason = action.reason
        else:
            phase = "untracked"
            reason = action.reason

    # Recompute fingerprint with post-sync live status so the next identical sweep skips with 0 API calls.
    updated_sp = st.SweepPr(
        repo=target.repo,
        pr_number=row.pr_number,
        title=snap.title or row.title,
        url=row.url,
        author_login=snap.author_login,
        base_ref=snap.base_ref,
        head_sha=snap.head_sha,
        is_draft=snap.is_draft,
        updated_at=row.updated_at,
        body=snap.body,
        labels=tuple(sorted(snap.labels)),
        unresolved_threads=snap.total_unresolved_threads,
        live_status_state=live_state,
        live_status_desc=live_desc,
        rollup_state=snap.ci_rollup_state,
        total_review_threads=snap.total_review_threads,
        mergeable=snap.mergeable,
        merge_state_status=snap.merge_state_status,
    )
    new_fp = (
        ""
        if status_sync_failed
        else updated_sp.fingerprint(
            remediate_enabled=policy.remediate_enabled,
            base_branch=target.base,
        )
    )
    store.set_reconciled(
        target.repo,
        row.pr_number,
        phase=phase,
        provider=provider,
        author_model=author_fam or "",
        reason=reason,
        review_posted=trusted_posted,
        unresolved_threads=snap.total_unresolved_threads,
        live_status_state=live_state,
        live_status_desc=live_desc,
        ci_rollup_state=snap.ci_rollup_state,
        failing_checks=tuple(c.name for c in snap.failing_checks),
        pending_checks=tuple(c.name for c in snap.pending_checks),
        mergeable=snap.mergeable,
        merge_state_status=snap.merge_state_status,
        head_sha=snap.head_sha,
        labels=tuple(sorted(snap.labels)),
        fingerprint=new_fp,
    )
    return phase, status_updated


def reconcile_dirty_prs(
    cfg: WatchConfig,
    work_dir: Path,
    store: st.StateStore,
    *,
    scheduler: WorkScheduler | None = None,
    only_repo: str | None = None,
    dry_run: bool = False,
) -> tuple[int, int, list[dict[str, Any]]]:
    """Reconcile all `dirty` PR rows in `state.db`. Returns `(reconciled_count, statuses_updated, errors)`."""
    locks_dir = work_dir / "locks"
    by_slug = cfg.by_slug()
    allowed_repos = {only_repo.lower()} if only_repo else set(by_slug.keys())
    dirty_rows = store.list_dirty(only_repo=only_repo, allowed_repos=allowed_repos)
    reconciled = 0
    statuses_updated = 0
    errors: list[dict[str, Any]] = []
    for row in dirty_rows:
        target = by_slug.get(row.repo.lower())
        if target is None:
            continue
        try:
            _phase, st_upd = _reconcile_one_pr(
                row,
                target,
                cfg,
                store,
                locks_dir=locks_dir,
                scheduler=scheduler,
                dry_run=dry_run,
            )
            reconciled += 1
            statuses_updated += st_upd
        except Exception as exc:  # noqa: BLE001
            log(f"{target.repo}#{row.pr_number}: reconcile error: {exc}", err=True)
            errors.append({"repo": target.repo, "pr": row.pr_number, "stage": "reconcile", "status": "fetch_error"})
    return reconciled, statuses_updated, errors


def _work_items_from_store(
    cfg: WatchConfig,
    store: st.StateStore,
    *,
    now_epoch: float,
    only_repo: str | None = None,
) -> list[FleetWorkItem]:
    by_slug = cfg.by_slug()
    allowed_repos = {only_repo.lower()} if only_repo else set(by_slug.keys())
    rows = store.list_prs(
        phases=("queued_escalate", "queued_review", "queued_remediate", "queued_unblock"),
        only_repo=only_repo,
        allowed_repos=allowed_repos,
    )
    items: list[FleetWorkItem] = []
    for row in rows:
        if row.next_eligible_at > now_epoch:
            continue
        target = by_slug.get(row.repo.lower())
        if target is None:
            continue
        if row.phase == "queued_escalate":
            stage = "escalate_protected"
        elif row.phase == "queued_remediate":
            stage = "remediate"
        elif row.phase == "queued_unblock":
            stage = "unblock"
        else:
            stage = "review"
        items.append(
            FleetWorkItem(
                key=WorkKey(repo_slug=target.repo, pr_number=row.pr_number, stage=stage),
                target=target,
                provider=row.provider,
                reason=row.reason,
                sort_ts=row.updated_at,
                head_sha=row.head_sha,
            )
        )
    return items


def _active_phase_name(stage: str) -> str:
    if stage == "remediate":
        return "remediating"
    if stage == "unblock":
        return "unblocking"
    if stage == "escalate_protected":
        return "escalating"
    return "reviewing"


def _emit_phase_update(
    item: FleetWorkItem,
    store: st.StateStore | None,
    phase: str,
    head_sha: str,
    desc: str,
    *,
    dry_run: bool = False,
) -> None:
    if store is not None and not dry_run:
        try:
            store.update_active_phase(
                item.target.repo,
                item.key.pr_number,
                phase_desc=f"{phase}: {desc}" if desc else phase,
                head_sha=head_sha,
            )
        except Exception as exc:  # noqa: BLE001
            log(f"state.db phase update error: {exc}", err=True)
    if not dry_run and head_sha and desc:
        try:
            cr.post_commit_status(item.target.repo, head_sha, "pending", desc[:140])
        except Exception as exc:  # noqa: BLE001
            log(f"{item.target.repo}#{item.key.pr_number}: pending status update error: {exc}", err=True)


def _execute_review_item(
    item: FleetWorkItem,
    cfg: WatchConfig,
    work_dir: Path,
    slot_pool: ProviderSlotPool,
    *,
    store: st.StateStore | None = None,
    stop_event: threading.Event | None = None,
) -> tuple[dict[str, Any], bool]:
    target = item.target
    pr_num = item.key.pr_number
    locks_dir = work_dir / "locks"
    need_status_recovery = False

    def _on_phase(phase: str, sha: str, desc: str) -> None:
        _emit_phase_update(item, store, phase, sha, desc)

    try:
        if _is_pr_locked(locks_dir, target.repo, pr_num):
            return {"repo": target.repo, "pr": pr_num, "stage": "review", "status": "slot_busy", "detail": "PR lock held"}, False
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
                return {"repo": target.repo, "pr": pr_num, "stage": "review", "status": "error", "detail": str(exc)}, True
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
    store: st.StateStore | None = None,
    stop_event: threading.Event | None = None,
) -> tuple[dict[str, Any], bool]:
    target = item.target
    pr_num = item.key.pr_number
    locks_dir = work_dir / "locks"
    policy = target.to_policy(owner=cfg.owner, lock_dir=locks_dir, default_remediate=cfg.remediate)
    need_status_recovery = False
    posted_pending = False

    def _on_phase(phase: str, sha: str, desc: str) -> None:
        nonlocal posted_pending
        if sha and desc:
            posted_pending = True
        _emit_phase_update(item, store, phase, sha, desc)

    try:
        if _is_pr_locked(locks_dir, target.repo, pr_num):
            return {
                "repo": target.repo,
                "pr": pr_num,
                "stage": item.key.stage,
                "status": "slot_busy",
                "detail": "PR lock held",
            }, False
        with contextlib.ExitStack() as stack:
            if item.key.stage in ("remediate", "unblock"):
                rem_slot = stack.enter_context(slot_pool.try_acquire_remediation())
                if rem_slot is None:
                    return {"repo": target.repo, "pr": pr_num, "stage": item.key.stage, "status": "slot_busy"}, False
                prov_slot = stack.enter_context(slot_pool.try_acquire(item.provider))
                if prov_slot is None:
                    return {"repo": target.repo, "pr": pr_num, "stage": item.key.stage, "status": "slot_busy"}, False
            if stop_event is not None and stop_event.is_set():
                return {"repo": target.repo, "pr": pr_num, "stage": item.key.stage, "status": "interrupted"}, False
            pr_start = time.monotonic()
            local_repo = (local_checkouts or {}).get(target.repo.lower())
            exp_stage = (
                "unblock"
                if item.key.stage == "unblock"
                else ("remediate" if item.key.stage == "remediate" else None)
            )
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
                    expected_stage=exp_stage,
                    shutdown_event=stop_event,
                    phase_cb=_on_phase,
                )
                elapsed = round(time.monotonic() - pr_start, 1)
                res_stage = "unblock" if item.key.stage == "unblock" else "remediate"
                if outcome.status == "interrupted":
                    need_status_recovery = True
                    log(f"{target.repo}#{pr_num}: {res_stage} interrupted by shutdown after {elapsed}s")
                elif outcome.status == "error":
                    need_status_recovery = True
                    log(
                        f"{target.repo}#{pr_num}: {res_stage} transient error via {item.provider} "
                        f"in {elapsed}s ({outcome.detail})",
                        err=True,
                    )
                    return (
                        {
                            "repo": target.repo,
                            "pr": pr_num,
                            "stage": res_stage,
                            "status": "error",
                            "author": item.provider,
                            "duration_s": elapsed,
                            "detail": outcome.detail,
                        },
                        True,
                    )
                elif outcome.status in ("failed", "check_failed"):
                    need_status_recovery = True
                    log(
                        f"{target.repo}#{pr_num}: {res_stage} {outcome.status} via {item.provider} "
                        f"in {elapsed}s ({outcome.detail})",
                        err=True,
                    )
                else:
                    if outcome.status == "skipped" and posted_pending:
                        need_status_recovery = True
                    log(
                        f"{target.repo}#{pr_num}: {outcome.status} via {item.provider} in {elapsed}s"
                        + (f" ({outcome.commit_sha[:7]})" if outcome.commit_sha else "")
                    )
                return (
                    {
                        "repo": target.repo,
                        "pr": pr_num,
                        "stage": res_stage,
                        "status": outcome.status,
                        "author": item.provider,
                        "duration_s": elapsed,
                        "detail": outcome.detail,
                        **({"commit_sha": outcome.commit_sha[:12]} if outcome.commit_sha else {}),
                    },
                    False,
                )
            except Exception as exc:  # noqa: BLE001
                need_status_recovery = True
                res_stage = "unblock" if item.key.stage == "unblock" else "remediate"
                if stop_event is not None and stop_event.is_set():
                    return {"repo": target.repo, "pr": pr_num, "stage": res_stage, "status": "interrupted"}, False
                log(f"{target.repo}#{pr_num}: {res_stage} error: {exc}", err=True)
                return {"repo": target.repo, "pr": pr_num, "stage": res_stage, "status": "error", "detail": str(exc)}, True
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
    store: st.StateStore | None = None,
    stop_event: threading.Event | None = None,
) -> tuple[dict[str, Any], bool]:
    if item.key.stage in ("remediate", "unblock", "escalate_protected"):
        return _execute_remediate_item(
            item,
            cfg,
            work_dir,
            slot_pool,
            local_checkouts=local_checkouts,
            store=store,
            stop_event=stop_event,
        )
    return _execute_review_item(
        item,
        cfg,
        work_dir,
        slot_pool,
        store=store,
        stop_event=stop_event,
    )


def _sweep_and_reconcile(
    cfg: WatchConfig,
    work_dir: Path,
    store: st.StateStore,
    *,
    scheduler: WorkScheduler | None = None,
    only_repo: str | None = None,
    dry_run: bool = False,
    update_daemon_pid: bool = True,
) -> tuple[SweepResult, int, int, int, int, list[dict[str, Any]]]:
    """Run one batched GraphQL sweep -> SQLite upsert/prune -> dirty PR reconciliation."""
    sweep = sweep_open_prs(cfg, only_repo=only_repo, include_reviews=False)
    for slug, err_msg in sorted(sweep.failed_repos.items()):
        log(f"sweep warning for {slug}: {err_msg}", err=True)

    remediate_by_repo = {r.repo.lower(): cfg.is_remediate_enabled(r) for r in cfg.repos}
    base_by_repo = {r.repo.lower(): r.base for r in cfg.repos}
    configured_repos = {r.repo.lower() for r in cfg.repos}
    dirty_cnt, unchanged_cnt, pruned_cnt = store.apply_sweep(
        sweep.prs,
        succeeded_repos=sweep.succeeded_repos,
        remediate_by_repo=remediate_by_repo,
        base_by_repo=base_by_repo,
        configured_repos=configured_repos,
    )
    if pruned_cnt:
        log(f"pruned {pruned_cnt} closed/merged PR(s) from state.db")
    reconciled_cnt, statuses_upd, rec_errors = reconcile_dirty_prs(
        cfg,
        work_dir,
        store,
        scheduler=scheduler,
        only_repo=only_repo,
        dry_run=dry_run,
    )
    meta_updates: dict[str, Any] = {
        "last_sweep_at": _now_iso(),
        "last_sweep_error": "",
        "backoff_until": "",
        "remediate_enabled": "1" if cfg.any_remediate_enabled() else "0",
    }
    if update_daemon_pid:
        meta_updates["pid"] = os.getpid()
    if sweep.rate_limit:
        meta_updates["graphql_cost"] = sweep.rate_limit.get("cost", "")
        meta_updates["graphql_remaining"] = sweep.rate_limit.get("remaining", "")
        meta_updates["graphql_reset_at"] = sweep.rate_limit.get("resetAt", "")
    store.set_meta(meta_updates)
    return sweep, dirty_cnt, unchanged_cnt, pruned_cnt, statuses_upd, rec_errors


def run_tick(
    cfg: WatchConfig,
    work_dir: Path,
    *,
    only_repo: str | None = None,
    dry_run: bool = False,
    sync_threads: bool = True,
) -> dict[str, Any]:
    """Run one batched-GraphQL sweep, reconcile dirty PRs, and execute bounded work (`--once`)."""
    del sync_threads  # Thread status sync happens inline during dirty-PR reconciliation.
    started = time.monotonic()
    summary: dict[str, Any] = {
        "timestamp": _now_iso(),
        "candidates": 0,
        "reviewed": 0,
        "remediated": 0,
        "unblocked": 0,
        "escalated": 0,
        "skipped": 0,
        "failed": 0,
        "pruned": 0,
        "unchanged_skipped": 0,
        "thread_statuses_updated": 0,
        "dry_run": dry_run,
        "results": [],
    }

    scheduler = WorkScheduler(cfg.budget)
    daemon_running = (not dry_run) and _is_lock_held(work_dir / "watch-daemon.lock")
    with st.StateStore(None if dry_run else _state_db_path(work_dir)) as store:
        if not daemon_running:
            store.recover_interrupted()
        try:
            sweep, dirty_cnt, unchanged_cnt, pruned_cnt, st_upd, rec_errors = _sweep_and_reconcile(
                cfg,
                work_dir,
                store,
                scheduler=scheduler,
                only_repo=only_repo,
                dry_run=dry_run,
                update_daemon_pid=(not daemon_running),
            )
            summary["pruned"] = pruned_cnt
            summary["unchanged_skipped"] = unchanged_cnt
            summary["thread_statuses_updated"] = st_upd
            if sweep.failed_repos:
                summary["failed_repos"] = sweep.failed_repos
            for er in rec_errors:
                summary["failed"] += 1
                summary["results"].append(er)
        except SweepError as exc:
            log(f"tick sweep error: {exc}", err=True)
            summary["discovery_errors"] = [str(exc)]
            store.set_meta({"last_sweep_error": str(exc)[:300]})
            summary["duration_s"] = round(time.monotonic() - started, 2)
            return summary

        work_items = _work_items_from_store(cfg, store, now_epoch=time.time(), only_repo=only_repo)
        summary["candidates"] = len(work_items)

        if not work_items:
            log(
                f"tick: 0 actionable PRs across {len(cfg.repos)} repo(s) "
                f"(dirty={dirty_cnt}, unchanged={unchanged_cnt}, pruned={pruned_cnt})"
            )
        else:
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
                    elif item.key.stage == "unblock":
                        log(f"{item.target.repo}#{item.key.pr_number}: would unblock via {item.provider} ({item.reason})")
                        summary["unblocked"] += 1
                        summary["results"].append(
                            {
                                "repo": item.target.repo,
                                "pr": item.key.pr_number,
                                "stage": "unblock",
                                "status": "would_unblock",
                                "author": item.provider,
                            }
                        )
                    else:
                        model_name = (
                            cr.selected_claude_model(override=item.target.claude_model)
                            if item.provider == "claude"
                            else cr.selected_gemini_model(override=item.target.gemini_model)
                        )
                        log(
                            f"{item.target.repo}#{item.key.pr_number}: would review via {item.provider} "
                            f"({model_name}; {item.reason})"
                        )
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
                for item in admitted:
                    scheduler.mark_started(item)
                    store.mark_active(
                        item.target.repo,
                        item.key.pr_number,
                        phase=_active_phase_name(item.key.stage),
                        provider=item.provider,
                        phase_desc=f"{_active_phase_name(item.key.stage)} via {item.provider}",
                        head_sha=item.head_sha,
                    )
                with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, len(admitted))) as pool:
                    fut_map = {
                        pool.submit(
                            _execute_work_item,
                            item,
                            cfg,
                            work_dir,
                            slot_pool,
                            local_checkouts=local_checkouts,
                            store=store,
                        ): item
                        for item in admitted
                    }
                    for fut in concurrent.futures.as_completed(fut_map):
                        item = fut_map[fut]
                        res, transient_err = fut.result()
                        status_s = str(res.get("status") or "unknown")
                        contention_cool = (not transient_err) and status_s in ("slot_busy", "skipped", "failed")
                        eff_cooldown = (
                            float(cfg.budget.retry_cooldown_s)
                            if transient_err
                            else (float(CONTENTION_COOLDOWN_S) if contention_cool else 0.0)
                        )
                        scheduler.mark_finished(item, transient_error=transient_err, now_monotonic=time.monotonic())
                        store.mark_finished(
                            item.target.repo,
                            item.key.pr_number,
                            stage=str(res.get("stage") or item.key.stage),
                            provider=item.provider,
                            status=status_s,
                            duration_s=res.get("duration_s"),
                            detail=str(res.get("detail") or ""),
                            transient_error=transient_err,
                            cooldown_s=eff_cooldown,
                            apply_cooldown=(transient_err or contention_cool),
                        )
                        summary["results"].append(res)
                        if status_s == "reviewed":
                            summary["reviewed"] += 1
                        elif status_s == "remediated":
                            summary["remediated"] += 1
                        elif status_s == "unblocked":
                            summary["unblocked"] += 1
                        elif status_s in ("escalated_protected", "escalated"):
                            summary["escalated"] += 1
                        elif status_s in ("skipped", "slot_busy"):
                            summary["skipped"] += 1
                        else:
                            summary["failed"] += 1

        if not daemon_running:
            store.set_meta({"mode": "once"})
    summary["duration_s"] = round(time.monotonic() - started, 2)
    return summary


def run_daemon(
    cfg: WatchConfig,
    work_dir: Path,
    *,
    interval_s: int = DEFAULT_INTERVAL_S,
    idle_interval_s: int = DEFAULT_IDLE_INTERVAL_S,
    thread_sync_interval_s: int = DEFAULT_INTERVAL_S,
    only_repo: str | None = None,
    dry_run: bool = False,
    no_thread_sync: bool = False,
) -> int:
    """Single-process level-triggered GraphQL + SQLite reconciler daemon."""
    del thread_sync_interval_s, no_thread_sync  # Thread sync is unified into the single reconciler loop.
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

    scheduler = WorkScheduler(cfg.budget)
    slot_pool = ProviderSlotPool(work_dir / "locks", cfg.budget)
    backoff = PollBackoff(active_interval_s=interval_s, idle_interval_s=idle_interval_s)
    active_futures: dict[concurrent.futures.Future, FleetWorkItem] = {}
    local_checkouts = discover_local_checkouts(cfg.local_roots) if cfg.any_remediate_enabled() else {}

    with st.StateStore(None if dry_run else _state_db_path(work_dir)) as store:
        recovered = store.recover_interrupted()
        if recovered:
            log(f"recovered {recovered} previously in-flight PR(s) in state.db for clean re-reconciliation")
        store.set_meta(
            {
                "pid": os.getpid(),
                "mode": "daemon",
                "remediate_enabled": "1" if cfg.any_remediate_enabled() else "0",
            }
        )

        rem_mode_note = (
            f", remediate=on(max={cfg.budget.max_remediations}, disjoint_repos=1, local_checkouts={len(local_checkouts)})"
            if cfg.any_remediate_enabled()
            else ", remediate=off"
        )
        log(
            f"reconciler daemon starting: {len(cfg.repos)} repo(s), "
            f"workers={cfg.budget.max_workers}, per_provider={cfg.budget.max_per_provider}"
            f"{rem_mode_note}, cadence={backoff.active_interval_s}s/{backoff.idle_interval_s}s"
        )

        with concurrent.futures.ThreadPoolExecutor(max_workers=cfg.budget.max_workers) as executor:
            next_poll_at = 0.0
            last_graphql_remaining: int | None = None
            scope_repos = {only_repo.lower()} if only_repo else {r.repo.lower() for r in cfg.repos}

            while not stop_event.is_set():
                now_mono = time.monotonic()

                done_futs = [f for f in active_futures if f.done()]
                any_substantive_finished = False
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
                            "detail": str(exc),
                        }
                        transient_err = True
                    status_s = str(res.get("status") or "unknown")
                    contention_cool = (not transient_err) and status_s in ("slot_busy", "skipped", "failed")
                    eff_cooldown = (
                        float(cfg.budget.retry_cooldown_s)
                        if transient_err
                        else (float(CONTENTION_COOLDOWN_S) if contention_cool else 0.0)
                    )
                    if status_s in ("reviewed", "remediated", "unblocked", "escalated_protected", "escalated"):
                        any_substantive_finished = True
                    scheduler.mark_finished(item, transient_error=transient_err, now_monotonic=now_mono)
                    store.mark_finished(
                        item.target.repo,
                        item.key.pr_number,
                        stage=str(res.get("stage") or item.key.stage),
                        provider=item.provider,
                        status=status_s,
                        duration_s=res.get("duration_s"),
                        detail=str(res.get("detail") or ""),
                        transient_error=transient_err,
                        cooldown_s=eff_cooldown,
                        apply_cooldown=(transient_err or contention_cool),
                    )
                if any_substantive_finished:
                    # Trigger a prompt post-completion sweep only when healthy and GraphQL quota is ample.
                    quota_ok = last_graphql_remaining is None or last_graphql_remaining >= LOW_QUOTA_THRESHOLD
                    if backoff.consecutive_errors == 0 and quota_ok:
                        next_poll_at = min(next_poll_at, time.monotonic() + 2.0)

                if now_mono >= next_poll_at:
                    try:
                        sweep, _dirty, _unchanged, _pruned, _st_upd, _errs = _sweep_and_reconcile(
                            cfg,
                            work_dir,
                            store,
                            scheduler=scheduler,
                            only_repo=only_repo,
                            dry_run=dry_run,
                        )
                        work_items = _work_items_from_store(cfg, store, now_epoch=time.time(), only_repo=only_repo)
                        if any(it.key.stage in ("remediate", "unblock") for it in work_items) and cfg.local_roots:
                            local_checkouts = discover_local_checkouts(cfg.local_roots)
                        admitted = scheduler.select_dispatchable(work_items, now_monotonic=now_mono)
                        for item in admitted:
                            if dry_run:
                                log(
                                    f"dry-run: would dispatch {item.key.stage} for "
                                    f"{item.target.repo}#{item.key.pr_number} via {item.provider}"
                                )
                                continue
                            scheduler.mark_started(item)
                            store.mark_active(
                                item.target.repo,
                                item.key.pr_number,
                                phase=_active_phase_name(item.key.stage),
                                provider=item.provider,
                                phase_desc=f"{_active_phase_name(item.key.stage)} via {item.provider} (starting)",
                                head_sha=item.head_sha,
                            )
                            fut = executor.submit(
                                _execute_work_item,
                                item,
                                cfg,
                                work_dir,
                                slot_pool,
                                local_checkouts=local_checkouts,
                                store=store,
                                stop_event=stop_event,
                            )
                            active_futures[fut] = item

                        rl_rem_raw = sweep.rate_limit.get("remaining")
                        rl_rem = int(rl_rem_raw) if isinstance(rl_rem_raw, int) else None
                        if rl_rem is not None:
                            last_graphql_remaining = rl_rem
                        has_work = bool(active_futures) or store.has_active_or_queued(
                            now_epoch=time.time(), allowed_repos=scope_repos
                        )
                        delay_s = backoff.next_delay_after_success(has_work=has_work, graphql_remaining=rl_rem)
                    except SweepError as exc:
                        delay_s = backoff.next_delay_after_error(jitter=True)
                        backoff_until = dt.datetime.fromtimestamp(
                            time.time() + delay_s, tz=dt.timezone.utc
                        ).strftime("%Y-%m-%dT%H:%M:%SZ")
                        log(
                            f"sweep {'rate-limited' if exc.rate_limited else 'error'}: {exc}; "
                            f"backing off {delay_s:.1f}s until {backoff_until}",
                            err=True,
                        )
                        store.set_meta(
                            {
                                "last_sweep_error": str(exc)[:300],
                                "backoff_until": backoff_until,
                            }
                        )
                    except Exception as exc:  # noqa: BLE001
                        delay_s = backoff.next_delay_after_error(jitter=True)
                        log(f"daemon tick error: {exc}; backing off {delay_s:.1f}s", err=True)
                        store.set_meta({"last_sweep_error": str(exc)[:300]})

                    next_poll_at = time.monotonic() + delay_s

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
                        store.mark_finished(
                            item.target.repo,
                            item.key.pr_number,
                            stage=str(res.get("stage") or item.key.stage),
                            provider=item.provider,
                            status=str(res.get("status") or "interrupted"),
                            duration_s=res.get("duration_s"),
                            detail=str(res.get("detail") or ""),
                            transient_error=transient_err,
                            cooldown_s=float(cfg.budget.retry_cooldown_s),
                        )

        store.set_meta({"mode": "daemon_stopped"})
    log("reconciler daemon stopped cleanly")
    return 0


def default_work_dir(cfg_path: Path | None = None) -> Path:
    if os.environ.get("CROSS_REVIEW_WORK_DIR"):
        return Path(os.environ["CROSS_REVIEW_WORK_DIR"])
    if cfg_path is not None:
        try:
            # Compare resolved paths on both sides: on macOS /etc is a link to /private/etc.
            if cfg_path.resolve().is_relative_to(Path("/etc").resolve()):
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


def _query_systemd_unit(unit: str = "cross-review-watch.service", *, user_scope: bool) -> dict[str, Any] | None:
    cmd = ["systemctl"]
    if user_scope:
        cmd.append("--user")
    cmd.extend(
        [
            "show",
            unit,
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


def _inspect_systemd_daemon(unit: str = "cross-review-watch.service") -> dict[str, Any]:
    fallback: dict[str, Any] = {
        "scope": "",
        "systemd_state": "unknown",
        "main_pid": 0,
        "kill_mode": "",
        "apparmor": "unavailable",
    }
    if not shutil.which("systemctl"):
        return fallback
    user_info = _query_systemd_unit(unit, user_scope=True)
    if user_info and user_info["systemd_state"] == "active":
        return user_info
    sys_info = _query_systemd_unit(unit, user_scope=False)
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


def _find_split_brain_workflows(cfg: WatchConfig) -> tuple[list[str], str]:
    """Check all watched repos in batched GraphQL queries for active `.github/workflows/cross-review.yml`."""
    conflicting: list[str] = []
    for start in range(0, len(cfg.repos), SWEEP_BATCH_SIZE):
        chunk = cfg.repos[start : start + SWEEP_BATCH_SIZE]
        fields: list[str] = []
        alias_map: dict[str, str] = {}
        for idx, target in enumerate(chunk):
            owner, name = target.repo.split("/", 1)
            alias = f"r{idx}"
            alias_map[alias] = target.repo
            expr = f"{target.base}:.github/workflows/cross-review.yml"
            fields.append(
                f"{alias}: repository(owner: {json.dumps(owner)}, name: {json.dumps(name)}) {{ "
                f"wf: object(expression: {json.dumps(expr)}) {{ ... on Blob {{ text }} }} "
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


def _status_from_live_sweep(
    cfg: WatchConfig,
    *,
    only_repo: str | None = None,
    in_flight_keys: set[tuple[str, int]] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], dict[str, Any], str]:
    queued: list[dict[str, Any]] = []
    queued_rem: list[dict[str, Any]] = []
    escalated: list[dict[str, Any]] = []
    ready: list[dict[str, Any]] = []
    untracked: list[dict[str, Any]] = []
    rate_limit: dict[str, Any] = {}
    github_error = ""
    skip_keys = in_flight_keys or set()
    by_slug = cfg.by_slug()

    try:
        sweep = sweep_open_prs(cfg, only_repo=only_repo, include_reviews=True)
        rate_limit = sweep.rate_limit
        if sweep.failed_repos:
            github_error = "; ".join(f"{k}: {v}" for k, v in sorted(sweep.failed_repos.items())[:3])
        for sp in sweep.prs:
            target = by_slug.get(sp.repo.lower())
            if target is None or (sp.repo.lower(), sp.pr_number) in skip_keys:
                continue
            mapping = dict(target.review_map or cfg.review_map or cr.DEFAULT_REVIEW_MAP)
            author_fam, _ = cr._author_family_from_body(sp.body, mapping)
            label_set = set(sp.labels)
            has_review = bool(sweep.reviews_posted_by_pr.get((sp.repo.lower(), sp.pr_number), False))
            rec: dict[str, Any] = {
                "repo": target.repo,
                "pr": sp.pr_number,
                "title": sp.title,
                "labels": list(sp.labels),
                "author_model": author_fam or "",
                "unresolved_threads": sp.unresolved_threads,
                "review_posted": True if has_review else False,
                "ci_rollup_state": sp.rollup_state,
                "mergeable": sp.mergeable,
                "merge_state_status": sp.merge_state_status,
                "url": sp.url,
            }
            is_conflicting = sp.mergeable == "CONFLICTING" or sp.merge_state_status == "DIRTY"
            is_unknown_merge = (not is_conflicting) and (sp.mergeable == "UNKNOWN" or sp.merge_state_status == "UNKNOWN")
            is_behind = (not is_conflicting) and (not is_unknown_merge) and sp.merge_state_status == "BEHIND"
            if cr.FAILED in label_set:
                rec["blocker"] = cr.FAILED
                escalated.append(rec)
            elif cr.LABEL in label_set:
                if author_fam and not has_review:
                    rec["blocker"] = "cross-reviewed with 0 reviews posted"
                    escalated.append(rec)
                elif sp.unresolved_threads > 0 or sp.live_status_state == "failure":
                    has_stage2_stop = any(lbl in label_set for lbl in cr.STAGE2_STOP_LABELS)
                    if (
                        cfg.is_remediate_enabled(target)
                        and author_fam
                        and has_review
                        and not has_stage2_stop
                        and sp.rollup_state not in cr.PENDING_STATUS_STATES
                        and not is_unknown_merge
                    ):
                        rec["next_stage"] = "remediate"
                        rec["provider"] = author_fam
                        rec["reason"] = (
                            f"{sp.unresolved_threads} unresolved thread{'s' if sp.unresolved_threads != 1 else ''}"
                            if sp.unresolved_threads > 0
                            else (sp.live_status_desc or "off-diff finding(s)")
                        )
                        queued_rem.append(rec)
                    else:
                        if cr.REMEDIATION_FAILED in label_set:
                            suffix = f" ({sp.unresolved_threads} unresolved)" if sp.unresolved_threads > 0 else ""
                            rec["blocker"] = f"{cr.REMEDIATION_FAILED}{suffix}"
                        elif sp.unresolved_threads > 0:
                            rec["blocker"] = (
                                f"{sp.unresolved_threads} unresolved thread{'s' if sp.unresolved_threads != 1 else ''}"
                            )
                        else:
                            rec["blocker"] = sp.live_status_desc or "cross-review/threads failing"
                        escalated.append(rec)
                elif cr.REMEDIATION_FAILED in label_set:
                    rec["blocker"] = cr.REMEDIATION_FAILED
                    escalated.append(rec)
                elif cr.UNBLOCK_FAILED in label_set:
                    rec["blocker"] = cr.UNBLOCK_FAILED
                    escalated.append(rec)
                elif sp.rollup_state in cr.PENDING_STATUS_STATES:
                    rec["blocker"] = "CI check pending"
                    escalated.append(rec)
                elif is_unknown_merge:
                    rec["blocker"] = "mergeability check pending"
                    escalated.append(rec)
                elif is_conflicting or is_behind or sp.rollup_state in cr.FAILING_STATUS_STATES:
                    has_unblock_stop = any(lbl in label_set for lbl in cr.UNBLOCK_STOP_LABELS)
                    if cfg.is_remediate_enabled(target) and author_fam and has_review and not has_unblock_stop:
                        rec["next_stage"] = "unblock"
                        rec["provider"] = author_fam
                        rec["reason"] = (
                            "merge conflict with base"
                            if is_conflicting
                            else ("behind base branch" if is_behind else "CI check failing")
                        )
                        queued_rem.append(rec)
                    else:
                        rec["blocker"] = (
                            "merge conflict with base"
                            if is_conflicting
                            else ("branch behind base" if is_behind else "CI check failing")
                        )
                        escalated.append(rec)
                else:
                    ready.append(rec)
            elif author_fam is None or sp.base_ref != target.base:
                untracked.append(rec)
            else:
                rec["next_stage"] = "review"
                rec["provider"] = mapping[author_fam]
                queued.append(rec)
    except Exception as exc:  # noqa: BLE001
        github_error = str(exc)

    return queued, queued_rem, escalated, ready, untracked, rate_limit, github_error


def collect_fleet_status(
    cfg: WatchConfig,
    work_dir: Path,
    *,
    only_repo: str | None = None,
    offline: bool = False,
    live: bool = False,
) -> dict[str, Any]:
    """Build a read-only fleet status snapshot from local `state.db` (0 API calls) or `--live` GraphQL sweep."""
    if only_repo and only_repo.lower() not in cfg.by_slug():
        raise ValueError(f"--repo {only_repo!r} is not listed in config")

    now_dt = dt.datetime.now(dt.timezone.utc)
    locks_dir = work_dir / "locks"
    daemon_locked = _is_lock_held(work_dir / "watch-daemon.lock")
    once_locked = _is_lock_held(work_dir / "watch.lock")
    sysd = _inspect_systemd_daemon()
    remediate_enabled = cfg.any_remediate_enabled()
    slots = _provider_slot_usage(locks_dir, cfg.budget, include_remediate=remediate_enabled)

    db_path = _state_db_path(work_dir)
    meta: dict[str, str] = {}
    recent: list[dict[str, Any]] = []
    db_prs: list[st.PrRecord] = []
    has_db = db_path.is_file()

    allowed_repos = {only_repo.lower()} if only_repo else {r.repo.lower() for r in cfg.repos}
    if has_db:
        try:
            with st.StateStore(db_path, read_only=True) as store:
                meta = store.get_meta()
                db_prs = store.list_prs(only_repo=only_repo, allowed_repos=allowed_repos)
                recent = [
                    {
                        "repo": ev.repo,
                        "pr": ev.pr_number,
                        "stage": ev.stage,
                        "provider": ev.provider,
                        "status": ev.status,
                        **({"duration_s": ev.duration_s} if ev.duration_s is not None else {}),
                        **({"detail": ev.detail} if ev.detail else {}),
                        "finished_at": ev.ts,
                    }
                    for ev in store.list_events(limit=10, only_repo=only_repo)
                ]
        except sqlite3.Error as exc:
            meta = {"last_sweep_error": f"state.db read error: {exc}"}
            has_db = False

    in_flight: list[dict[str, Any]] = []
    in_flight_keys: set[tuple[str, int]] = set()
    queued: list[dict[str, Any]] = []
    queued_remediation: list[dict[str, Any]] = []
    escalated: list[dict[str, Any]] = []
    ready: list[dict[str, Any]] = []
    untracked: list[dict[str, Any]] = []
    github_error = meta.get("last_sweep_error", "")
    rate_limit: dict[str, Any] = {}
    if meta.get("graphql_remaining"):
        try:
            rate_limit["remaining"] = int(meta["graphql_remaining"])
        except ValueError:
            pass
    if meta.get("graphql_reset_at"):
        rate_limit["resetAt"] = meta["graphql_reset_at"]

    for row in db_prs:
        if row.phase in st.ACTIVE_PHASES:
            pr_locked = _is_pr_locked(locks_dir, row.repo, row.pr_number)
            if not (daemon_locked or once_locked or pr_locked):
                continue
            started_dt = _parse_iso_utc(row.started_at)
            elapsed_s = round((now_dt - started_dt).total_seconds(), 1) if started_dt else None
            stage = (
                "remediate"
                if row.phase == "remediating"
                else (
                    "unblock"
                    if row.phase == "unblocking"
                    else ("escalate" if row.phase == "escalating" else "review")
                )
            )
            in_flight_keys.add((row.repo.lower(), row.pr_number))
            in_flight.append(
                {
                    "repo": row.repo,
                    "pr": row.pr_number,
                    "stage": stage,
                    "provider": row.provider,
                    "phase": row.phase_desc or row.phase,
                    "title": row.title,
                    "started_at": row.started_at,
                    "elapsed_s": elapsed_s,
                    "url": row.url,
                }
            )

    use_live = live or (not has_db and not offline)
    source = "live_graphql" if use_live else ("state.db" if has_db else "offline_empty")

    if use_live:
        queued, queued_remediation, escalated, ready, untracked, live_rl, live_err = _status_from_live_sweep(
            cfg, only_repo=only_repo, in_flight_keys=in_flight_keys
        )
        if live_rl:
            rate_limit = live_rl
        github_error = live_err
    elif has_db:
        for row in db_prs:
            if (row.repo.lower(), row.pr_number) in in_flight_keys:
                continue
            rec: dict[str, Any] = {
                "repo": row.repo,
                "pr": row.pr_number,
                "title": row.title,
                "labels": list(row.labels),
                "author_model": row.author_model,
                "unresolved_threads": row.unresolved_threads,
                "review_posted": True if row.review_posted else False,
                "ci_rollup_state": row.ci_rollup_state,
                "failing_checks": list(row.failing_checks),
                "pending_checks": list(row.pending_checks),
                "mergeable": row.mergeable,
                "merge_state_status": row.merge_state_status,
                "url": row.url,
            }
            if row.phase in ("queued_review", "dirty"):
                rec["next_stage"] = "review" if row.phase == "queued_review" else "reconcile"
                rec["provider"] = row.provider or "pending"
                queued.append(rec)
            elif row.phase in ("queued_remediate", "queued_unblock", "queued_escalate"):
                rec["next_stage"] = (
                    "escalate"
                    if row.phase == "queued_escalate"
                    else ("unblock" if row.phase == "queued_unblock" else "remediate")
                )
                rec["provider"] = row.provider
                rec["reason"] = (
                    f"{row.unresolved_threads} unresolved thread{'s' if row.unresolved_threads != 1 else ''}"
                    if row.unresolved_threads > 0 and row.phase == "queued_remediate"
                    else row.reason
                )
                queued_remediation.append(rec)
            elif row.phase == "ready":
                ready.append(rec)
            elif row.phase == "waiting":
                rec["blocker"] = row.reason or "needs author / operator"
                escalated.append(rec)
            else:
                untracked.append(rec)

    return {
        "timestamp": _now_iso(),
        "source": source,
        "daemon": {
            "running": daemon_locked or sysd["systemd_state"] == "active",
            "lock_held": daemon_locked,
            "systemd_state": sysd["systemd_state"],
            "main_pid": sysd["main_pid"],
            "kill_mode": sysd["kill_mode"],
            "apparmor": sysd["apparmor"],
            "last_status_at": meta.get("last_sweep_at", ""),
            "remediate_enabled": remediate_enabled,
            "backoff_until": meta.get("backoff_until", ""),
            "graphql_rate_limit": rate_limit,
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
    rl = d.get("graphql_rate_limit") or {}
    rl_str = f" | graphql: {rl['remaining']}/5000" if "remaining" in rl else ""
    src_str = f" | src: {report.get('source', 'state.db')}"
    lines = [
        f"DAEMON   {state_word} ({pid_part}{aa_part}) | slots: {slot_str} | last sweep: {poll_str}{rl_str}{src_str}"
    ]
    if d.get("backoff_until"):
        lines.append(f"BACKOFF  until {d['backoff_until']}")
    if report.get("github_error"):
        lines.append(f"GITHUB   error ({report['github_error']})")

    lines.append(f"IN FLIGHT ({len(report['in_flight'])})")
    if report["in_flight"]:
        for j in report["in_flight"]:
            ref = f"{j['repo']}#{j['pr']}"
            stage = str(j.get("stage") or "review")
            phase_txt = str(j.get("phase") or "running")[:20]
            lines.append(
                f"  {ref:<32} {stage:<10} ({j['provider']})  {phase_txt:<20} {_fmt_elapsed(j['elapsed_s']):<8} {j['url']}"
            )
    else:
        lines.append("  none")

    lines.append(f"QUEUED FOR REVIEW ({len(report['queued'])})")
    if report["queued"]:
        for q in report["queued"]:
            ref = f"{q['repo']}#{q['pr']}"
            lines.append(f"  {ref:<32} {q.get('next_stage', 'review'):<9} ({q['provider']})  {q['url']}")
    else:
        lines.append("  none")

    qrem = report.get("queued_remediation") or []
    if qrem or d.get("remediate_enabled"):
        lines.append(f"QUEUED FOR REMEDIATION ({len(qrem)})")
        if qrem:
            for q in qrem:
                ref = f"{q['repo']}#{q['pr']}"
                reason = str(q.get("reason") or "")[:24]
                lines.append(
                    f"  {ref:<32} {q.get('next_stage', 'remediate'):<9} ({q['provider']})  {reason:<24} {q['url']}"
                )
        else:
            lines.append("  none")

    lines.append(f"NEEDS AUTHOR / OPERATOR ({len(report['escalated'])})")
    if report["escalated"]:
        for e in report["escalated"]:
            ref = f"{e['repo']}#{e['pr']}"
            lines.append(f"  {ref:<32} {e['blocker']:<34} {e['url']}")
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
    """Run deterministic host, AppArmor, systemd unit, SQLite store, split-brain workflow, and CLI preflight."""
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

        sysd = _inspect_systemd_daemon("cross-review-watch.service")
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

        legacy_timer = _inspect_systemd_daemon("cross-review-threads.timer")
        if legacy_timer["systemd_state"] == "active":
            _add(
                "legacy_threads_timer",
                "warn",
                "legacy cross-review-threads.timer is still active (re-run install-systemd.sh to retire it; "
                "the reconciler daemon now syncs thread statuses inline)",
            )
    else:
        _add("host_platform", "ok", f"non-Linux platform ({sys.platform})")

    db_path = _state_db_path(work_dir)
    if db_path.is_file():
        try:
            with st.StateStore(db_path, read_only=True) as store:
                prs_cnt = len(store.list_prs(allowed_repos={r.repo.lower() for r in cfg.repos}))
                meta = store.get_meta()
            _add(
                "state_db",
                "ok",
                f"{db_path} readable ({prs_cnt} open PR(s) tracked, last_sweep={meta.get('last_sweep_at') or 'never'})",
            )
        except sqlite3.Error as exc:
            _add("state_db", "fail", f"{db_path} unreadable: {exc}")
    else:
        _add("state_db", "ok", f"{db_path} will initialize on first daemon/tick run")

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

    if rem_on:
        local_map = discover_local_checkouts(cfg.local_roots)
        matched = sum(1 for r in cfg.repos if r.repo.lower() in local_map)
        _add(
            "stage2_remediation",
            "ok",
            f"enabled (max_remediations={cfg.budget.max_remediations}, disjoint_repos=1, "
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
        lines.append(f"  [{tag:<4}] {c['name']:<21} {c['detail']}")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Single-process cross-model PR review & remediation reconciler.")
    p.add_argument(
        "--config",
        default=os.environ.get("CROSS_REVIEW_CONFIG", ""),
        help="Path to watch-repos.json (or set CROSS_REVIEW_CONFIG)",
    )
    p.add_argument(
        "--work-dir",
        default="",
        help="SQLite state.db, lock, and ephemeral checkout directory (or set CROSS_REVIEW_WORK_DIR)",
    )
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--once", action="store_true", help="Run one batched-GraphQL reconcile pass and exit (default)")
    mode.add_argument("--daemon", action="store_true", help="Run continuous reconciler daemon until SIGTERM/SIGINT")
    mode.add_argument(
        "--ensure-labels",
        action="store_true",
        help="Create Stage-1 and Stage-2 stop labels on configured repos",
    )
    mode.add_argument(
        "--sync-thread-status",
        action="store_true",
        help="One-shot sync of cross-review/threads commit statuses across open PRs",
    )
    mode.add_argument(
        "--status",
        action="store_true",
        help="Show live fleet status instantly from local state.db (pass --live for a fresh GraphQL sweep)",
    )
    mode.add_argument(
        "--doctor",
        action="store_true",
        help="Verify host AppArmor, systemd unit, state.db, split-brain workflows, and gh/claude/agy readiness",
    )
    p.add_argument("--json", action="store_true", dest="json_output", help="Emit JSON output for --status or --doctor")
    p.add_argument("--live", action="store_true", help="Run a fresh batched GraphQL sweep in --status mode")
    p.add_argument("--offline", action="store_true", help="Skip live GitHub API calls in --status or --doctor")
    p.add_argument(
        "--interval",
        type=int,
        default=int(os.environ.get("CROSS_REVIEW_INTERVAL", str(DEFAULT_INTERVAL_S))),
        help=f"Seconds between sweeps when work is active/queued in --daemon mode (default {DEFAULT_INTERVAL_S})",
    )
    p.add_argument(
        "--idle-interval",
        type=int,
        default=int(os.environ.get("CROSS_REVIEW_IDLE_INTERVAL", str(DEFAULT_IDLE_INTERVAL_S))),
        help=f"Seconds between sweeps when all PRs are idle/ready in --daemon mode (default {DEFAULT_IDLE_INTERVAL_S})",
    )
    p.add_argument(
        "--thread-sync-interval",
        type=int,
        default=DEFAULT_INTERVAL_S,
        help=argparse.SUPPRESS,
    )
    p.add_argument(
        "--no-thread-sync",
        action="store_true",
        help=argparse.SUPPRESS,
    )
    p.add_argument("--repo", default="", help="Restrict this run to one configured owner/repo")
    p.add_argument("--dry-run", action="store_true", help="Reconcile and preview actions without invoking models or posting")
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
            report = collect_fleet_status(
                cfg, work_dir, only_repo=only_repo, offline=args.offline, live=args.live
            )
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
        if args.idle_interval < args.interval:
            print("error: --idle-interval must be >= --interval", file=sys.stderr)
            return 2
        try:
            with watcher_lock(work_dir, "watch-daemon.lock"):
                return run_daemon(
                    cfg,
                    work_dir,
                    interval_s=args.interval,
                    idle_interval_s=args.idle_interval,
                    only_repo=only_repo,
                    dry_run=args.dry_run,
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
            )
    except cr.LockBusyError:
        log("tick skipped: another --once watcher tick holds watch.lock")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
