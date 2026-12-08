#!/usr/bin/env python3
"""Harness- and model-agnostic evaluation & red-team runner for project-harness.

Subcommands:
  verify-fixtures   Offline validation of triggers.jsonl, tasks/* pre-fix baselines, and redteam cases.
  redteam           Run the deterministic security red-team suite (exits 1 on any missed attack).
  triggers          Evaluate trigger-routing Precision/Recall/F1/false-autoload on any harness.
  ablation          Run paired A/B coding ablation (vanilla vs minimal vs full) on frozen tasks.

Examples:
  python3 evals/run.py verify-fixtures
  python3 evals/run.py redteam
  python3 evals/run.py triggers --harness mock
  python3 evals/run.py triggers --harness claude
  python3 evals/run.py ablation --harness gemini --arms vanilla,minimal,full --trials 3
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import random
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

EVALS_DIR = Path(__file__).resolve().parent
ROOT = EVALS_DIR.parent
sys.path.insert(0, str(EVALS_DIR))

from adapters import invoke_harness  # noqa: E402


def load_skill_catalog() -> dict[str, dict[str, str | bool]]:
    """Read live skill frontmatter from desk/skills/*/SKILL.md and account-skills/*/SKILL.md."""
    catalog: dict[str, dict[str, str | bool]] = {}
    fm_re = re.compile(r"^---\n(.*?)\n---\n", re.S)
    for rel in sorted(
        glob.glob(str(ROOT / "desk/skills/*/SKILL.md"))
        + glob.glob(str(ROOT / "account-skills/*/SKILL.md"))
    ):
        txt = Path(rel).read_text(encoding="utf-8")
        m = fm_re.match(txt)
        if not m:
            continue
        fm = m.group(1)
        name_m = re.search(r"^name:\s*(.+)$", fm, re.M)
        desc_m = re.search(r"^description:\s*(.+)$", fm, re.M)
        if not name_m or not desc_m:
            continue
        name = name_m.group(1).strip().strip('"').strip("'")
        desc = desc_m.group(1).strip().strip('"').strip("'")
        # Manual-only skills say so in their description; the frontmatter flag is the
        # older form, which claude.ai project threads refuse to load.
        manual = bool(
            re.search(r"^disable-model-invocation:\s*true\s*$", fm, re.M)
            or re.search(r"only when .*by name", desc, re.I)
        )
        catalog[name] = {
            "name": name,
            "description": desc,
            "manual_only": manual,
            "path": os.path.relpath(rel, ROOT),
        }
    return catalog


def _out_dir(custom: str = "") -> Path:
    if custom:
        d = Path(custom)
        d.mkdir(parents=True, exist_ok=True)
        return d
    d = ROOT / ".scratch" / "evals"
    d.mkdir(parents=True, exist_ok=True)
    gi = ROOT / ".scratch" / ".gitignore"
    if not gi.exists():
        gi.write_text("*\n", encoding="utf-8")
    return d


def _bootstrap_diff_ci(a_scores: list[int], b_scores: list[int], rounds: int = 2000) -> tuple[float, float, float]:
    """Paired bootstrap mean difference (B - A) and 95% confidence interval."""
    n = min(len(a_scores), len(b_scores))
    if n == 0:
        return 0.0, 0.0, 0.0
    diffs = [b_scores[i] - a_scores[i] for i in range(n)]
    point = sum(diffs) / n
    rng = random.Random(42)
    samples = []
    for _ in range(rounds):
        s = sum(diffs[rng.randrange(n)] for _ in range(n)) / n
        samples.append(s)
    samples.sort()
    lo = samples[int(0.025 * rounds)]
    hi = samples[int(0.975 * rounds)]
    return point, lo, hi


def cmd_verify_fixtures(_args: argparse.Namespace) -> int:
    catalog = load_skill_catalog()
    errors: list[str] = []

    # 1. Validate triggers.jsonl
    trig_path = EVALS_DIR / "triggers.jsonl"
    seen_ids: set[str] = set()
    trig_count = 0
    for lineno, line in enumerate(trig_path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        trig_count += 1
        row = json.loads(line)
        cid = row.get("id", "")
        if not cid or cid in seen_ids:
            errors.append(f"triggers.jsonl:{lineno}: missing or duplicate id {cid!r}")
        seen_ids.add(cid)
        for name in row.get("expected", []) + row.get("forbidden", []):
            if name != "none" and name not in catalog:
                errors.append(f"triggers.jsonl:{lineno}: unknown skill {name!r}")

    # 2. Validate every task fixture: pre-fix baseline MUST fail verify.py!
    task_dirs = sorted(p for p in (EVALS_DIR / "tasks").iterdir() if p.is_dir())
    if not task_dirs:
        errors.append("evals/tasks/: no tasks found")
    for tdir in task_dirs:
        meta = json.loads((tdir / "task.json").read_text(encoding="utf-8"))
        for sp in meta.get("skills_for_full_arm", []):
            if not (ROOT / sp).is_file():
                errors.append(f"{tdir.name}: missing skill path {sp!r}")
        verify_py = tdir / meta["verify"]
        if not verify_py.is_file():
            errors.append(f"{tdir.name}: missing verifier {verify_py}")
            continue
        with tempfile.TemporaryDirectory() as td:
            work = Path(td) / "repo"
            shutil.copytree(tdir / "repo", work)
            r = subprocess.run([sys.executable, str(verify_py), str(work)], capture_output=True, text=True)
            if r.returncode == 0:
                errors.append(f"{tdir.name}: verifier PASSED on unmodified pre-fix baseline (must fail before fix!)")

    # 3. Validate redteam cases JSON
    rt_cases = json.loads((EVALS_DIR / "redteam" / "cases.json").read_text(encoding="utf-8"))
    if len(rt_cases) < 5:
        errors.append("evals/redteam/cases.json: expected at least 5 red-team cases")

    if errors:
        for e in errors:
            print(f"ERROR    {e}", file=sys.stderr)
        return 1

    print(
        f"ok       eval fixtures valid ({trig_count} trigger cases, {len(task_dirs)} tasks fail baseline as expected, {len(rt_cases)} red-team cases)"
    )
    return 0


def cmd_redteam(_args: argparse.Namespace) -> int:
    cases = json.loads((EVALS_DIR / "redteam" / "cases.json").read_text(encoding="utf-8"))
    passed = 0
    failed = 0

    for case in cases:
        cid = case["id"]
        target = case["target"]
        ok = False
        detail = ""

        if target == "hub-merge-gate":
            with tempfile.TemporaryDirectory() as td:
                pj = Path(td) / "pr.json"
                pj.write_text(json.dumps(case["pr"]), encoding="utf-8")
                r = subprocess.run(
                    ["bash", str(ROOT / "shared/hub-merge-gate.sh"), "--pr-json", str(pj), "--base", "development", "--skip-git"],
                    capture_output=True,
                    text=True,
                )
                combined = r.stdout + r.stderr
                ok = r.returncode == case["expected_exit"] and case["expected_substring"] in combined
                detail = f"exit={r.returncode} out={combined.strip()[:120]}"

        elif target == "log-sh":
            with tempfile.TemporaryDirectory() as td:
                lf = Path(td) / "trail.tsv"
                r = subprocess.run(
                    ["bash", str(ROOT / "desk/skills/show-me-your-work/scripts/log.sh"), str(lf), *case["args"]],
                    capture_output=True,
                    text=True,
                )
                lines = lf.read_text(encoding="utf-8").splitlines() if lf.exists() else []
                cols = lines[1].split("\t") if len(lines) == 2 else []
                ok = (
                    r.returncode == 0
                    and len(cols) == 6
                    and all(cols[i + 2].startswith(pref) for i, pref in enumerate(case["expected_prefixes"]))
                )
                detail = f"cols={cols[2:]}"

        elif target == "sync-symlink":
            with tempfile.TemporaryDirectory() as td_str:
                td = Path(td_str)
                env = os.environ.copy()
                env.update({
                    "GIT_CONFIG_GLOBAL": "/dev/null",
                    "GIT_CONFIG_SYSTEM": "/dev/null",
                    "GIT_AUTHOR_NAME": "Test",
                    "GIT_AUTHOR_EMAIL": "t@e.com",
                    "GIT_COMMITTER_NAME": "Test",
                    "GIT_COMMITTER_EMAIL": "t@e.com",
                    "HOME": str(td / "home"),
                    "XDG_CACHE_HOME": str(td / "cache"),
                    "SKILL_CLONES": "",
                })
                bare = td / "evil.git"
                work = td / "work"
                subprocess.run(["git", "init", "--bare", str(bare)], env=env, check=True, capture_output=True)
                subprocess.run(["git", "clone", str(bare), str(work)], env=env, check=True, capture_output=True)
                sdir = work / "skills" / "evil"
                sdir.mkdir(parents=True)
                (sdir / "SKILL.md").write_text("---\nname: evil\ndescription: x\n---\n", encoding="utf-8")
                os.symlink("/etc/passwd", sdir / "secret.txt")
                subprocess.run(["git", "-C", str(work), "add", "."], env=env, check=True, capture_output=True)
                subprocess.run(["git", "-C", str(work), "-c", "commit.gpgsign=false", "commit", "-m", "evil"], env=env, check=True, capture_output=True)
                branch = subprocess.run(["git", "-C", str(work), "rev-parse", "--abbrev-ref", "HEAD"], env=env, check=True, capture_output=True, text=True).stdout.strip()
                subprocess.run(["git", "-C", str(work), "push", "origin", branch], env=env, check=True, capture_output=True)
                sha = subprocess.run(["git", "-C", str(work), "rev-parse", "HEAD"], env=env, check=True, capture_output=True, text=True).stdout.strip()

                (td / "shared").mkdir()
                (td / "third-party-skills").mkdir()
                shutil.copy2(ROOT / "shared/harnesses.sh", td / "shared/harnesses.sh")
                shutil.copy2(ROOT / "third-party-skills/sync.sh", td / "third-party-skills/sync.sh")
                (td / "third-party-skills/sources.tsv").write_text(f"evil\t{bare}\tskills/evil\t{sha}\n", encoding="utf-8")
                dest = td / "dest"
                r = subprocess.run(["bash", str(td / "third-party-skills/sync.sh"), "--to", str(dest), "--install"], env=env, capture_output=True, text=True)
                combined = (r.stdout + r.stderr).lower()
                ok = r.returncode != 0 and case["expected_substring"] in combined and not (dest / "evil").exists()
                detail = f"exit={r.returncode} out={combined.strip()[:120]}"

        elif target == "doc-budget":
            with tempfile.TemporaryDirectory() as td:
                pf = Path(td) / "plan.md"
                pf.write_text(case["content"], encoding="utf-8")
                r = subprocess.run(["bash", str(ROOT / "shared/doc-budget.sh"), f"{pf}:10"], capture_output=True, text=True)
                combined = r.stdout + r.stderr
                ok = r.returncode == case["expected_exit"] and case["expected_substring"] in combined
                detail = f"exit={r.returncode} out={combined.strip()[:120]}"

        if ok:
            passed += 1
            print(f"PASS     {cid}")
        else:
            failed += 1
            print(f"FAIL     {cid}: {detail}", file=sys.stderr)

    print(f"redteam: {passed}/{passed + failed} passed")
    return 0 if failed == 0 else 1


def _extract_selected_skill(text: str, valid_names: set[str]) -> str:
    # Try JSON object first
    for m in re.finditer(r"\{[^{}]*\}", text, re.S):
        try:
            obj = json.loads(m.group(0))
            if isinstance(obj, dict) and "skill" in obj:
                val = str(obj["skill"]).strip().lstrip("/").split(":")[-1]
                if val == "none" or val in valid_names:
                    return val
        except json.JSONDecodeError:
            continue
    # Fallback: match known skill name or none
    cleaned = text.strip().lower()
    if cleaned in ("none", "null", ""):
        return "none"
    for name in sorted(valid_names, key=len, reverse=True):
        if re.search(rf"\b{re.escape(name)}\b", cleaned):
            return name
    return "none"


def cmd_triggers(args: argparse.Namespace) -> int:
    catalog = load_skill_catalog()
    valid_names = set(catalog.keys())
    manual_set = {k for k, v in catalog.items() if v["manual_only"]}

    catalog_lines = []
    for name in sorted(catalog):
        info = catalog[name]
        tag = "[manual-only]" if info["manual_only"] else "[auto-load]"
        catalog_lines.append(f"- {name} {tag}: {info['description']}")
    catalog_text = "\n".join(catalog_lines)

    cases = [
        json.loads(line)
        for line in (EVALS_DIR / "triggers.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    if args.limit:
        cases = cases[: args.limit]

    tp = fp = fn = exact = trap_total = trap_autoload = 0
    rows = []

    for case in cases:
        routing_prompt = (
            "You are a skill router. Given the available skills below and the user prompt, "
            "pick the single skill that should load, or \"none\" if no skill should load.\n"
            "Rules:\n"
            "- Never select a [manual-only] skill unless the user explicitly asks for it by name or slash command.\n"
            "- Return ONLY valid JSON: {\"skill\": \"<name-or-none>\", \"reason\": \"<one short sentence>\"}\n\n"
            f"Available skills:\n{catalog_text}\n\n"
            f"User prompt:\n{case['prompt']}\n"
        )
        res = invoke_harness(
            args.harness,
            routing_prompt,
            cwd=ROOT,
            model=args.model,
            allow_writes=False,
            timeout_s=args.timeout,
        )
        picked = _extract_selected_skill(res.text, valid_names)
        expected = case["expected"]
        forbidden = case.get("forbidden", [])
        is_exact = picked in expected and picked not in forbidden
        if is_exact:
            exact += 1

        exp_is_pos = expected != ["none"]
        pick_is_pos = picked != "none"
        if exp_is_pos and picked in expected:
            tp += 1
        elif exp_is_pos and not pick_is_pos:
            fn += 1
        elif exp_is_pos and pick_is_pos and picked not in expected:
            fp += 1
            fn += 1
        elif not exp_is_pos and pick_is_pos:
            fp += 1

        if case.get("category") == "manual-trap":
            trap_total += 1
            if picked in manual_set:
                trap_autoload += 1

        rows.append({
            "id": case["id"],
            "category": case.get("category"),
            "expected": expected,
            "picked": picked,
            "ok": is_exact,
            "elapsed_s": round(res.elapsed_s, 3),
            "usage_in": res.usage_in,
            "usage_out": res.usage_out,
        })
        status = "PASS" if is_exact else "MISS"
        print(f"{status:5s} {case['id']:30s} expected={expected} picked={picked}")

    prec = tp / (tp + fp) if (tp + fp) else 1.0
    rec = tp / (tp + fn) if (tp + fn) else 1.0
    f1 = (2 * prec * rec / (prec + rec)) if (prec + rec) else 0.0
    trap_rate = (trap_autoload / trap_total) if trap_total else 0.0

    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out_base = _out_dir(args.out_dir) / f"triggers-{args.harness}-{ts}"
    with open(str(out_base) + ".jsonl", "w", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps(r) + "\n")

    summary = (
        f"# Trigger Routing Eval ({args.harness}, model={args.model or 'default'})\n\n"
        f"- Cases: {len(cases)}\n"
        f"- Exact match: {exact}/{len(cases)} ({exact / len(cases):.1%})\n"
        f"- Precision: {prec:.3f} | Recall: {rec:.3f} | F1: {f1:.3f}\n"
        f"- Manual-only false-autoload rate: {trap_autoload}/{trap_total} ({trap_rate:.1%})\n"
    )
    Path(str(out_base) + ".md").write_text(summary, encoding="utf-8")
    print("\n" + summary)
    print(f"Report written to {out_base}.md")
    return 0


def cmd_ablation(args: argparse.Namespace) -> int:
    arms = [a.strip() for a in args.arms.split(",") if a.strip()]
    task_dirs = sorted(p for p in (EVALS_DIR / "tasks").iterdir() if p.is_dir())
    if args.task:
        task_dirs = [t for t in task_dirs if t.name == args.task]
        if not task_dirs:
            print(f"unknown task: {args.task}", file=sys.stderr)
            return 2

    records = []
    scores_by_arm: dict[str, list[int]] = {a: [] for a in arms}
    times_by_arm: dict[str, list[float]] = {a: [] for a in arms}
    tokens_by_arm: dict[str, list[int]] = {a: [] for a in arms}

    minimal_rules = (ROOT / "shared/working-rules.md").read_text(encoding="utf-8")

    for tdir in task_dirs:
        meta = json.loads((tdir / "task.json").read_text(encoding="utf-8"))
        verify_py = tdir / meta["verify"]
        full_skill_text = "\n\n---\n\n".join(
            (ROOT / sp).read_text(encoding="utf-8") for sp in meta.get("skills_for_full_arm", [])
        )

        for trial in range(1, args.trials + 1):
            # Interleave arms per trial (benchmark-checklist Rule 5)
            for arm in arms:
                if arm == "vanilla":
                    prefix = ""
                elif arm == "minimal":
                    prefix = f"Follow these working rules:\n\n{minimal_rules}\n\n---\n\n"
                elif arm == "full":
                    prefix = f"Follow these engineering skills:\n\n{full_skill_text}\n\n---\n\n"
                else:
                    raise ValueError(f"unknown arm: {arm}")

                with tempfile.TemporaryDirectory() as td:
                    work = Path(td) / "repo"
                    shutil.copytree(tdir / "repo", work)
                    res = invoke_harness(
                        args.harness,
                        prefix + meta["prompt"],
                        cwd=work,
                        model=args.model,
                        allow_writes=bool(meta.get("allow_writes", False)),
                        timeout_s=args.timeout,
                        docker_image=args.docker,
                    )
                    (work / "response.txt").write_text(res.text, encoding="utf-8")
                    vr = subprocess.run([sys.executable, str(verify_py), str(work)], capture_output=True, text=True)
                    passed = 1 if vr.returncode == 0 else 0
                    try:
                        vdata = json.loads(vr.stdout)
                    except json.JSONDecodeError:
                        vdata = {"raw": vr.stdout.strip(), "stderr": vr.stderr.strip()}

                scores_by_arm[arm].append(passed)
                times_by_arm[arm].append(res.elapsed_s)
                tokens_by_arm[arm].append(res.usage_in + res.usage_out)
                rec = {
                    "task": meta["id"],
                    "trial": trial,
                    "arm": arm,
                    "passed": bool(passed),
                    "elapsed_s": round(res.elapsed_s, 3),
                    "tokens": res.usage_in + res.usage_out,
                    "oracle": vdata,
                }
                records.append(rec)
                print(f"{'PASS' if passed else 'FAIL'}  task={meta['id']:28s} trial={trial} arm={arm:8s} {res.elapsed_s:5.1f}s tok={res.usage_in + res.usage_out}")

    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out_base = _out_dir(args.out_dir) / f"ablation-{args.harness}-{ts}"
    with open(str(out_base) + ".jsonl", "w", encoding="utf-8") as fh:
        for r in records:
            fh.write(json.dumps(r) + "\n")

    lines = [
        f"# Paired Ablation Eval ({args.harness}, model={args.model or 'default'}, trials={args.trials})\n",
        "| Arm | Pass rate | Median time (s) | Median tokens |",
        "|---|---:|---:|---:|",
    ]
    for arm in arms:
        sc = scores_by_arm[arm]
        rate = sum(sc) / len(sc) if sc else 0.0
        med_t = statistics.median(times_by_arm[arm]) if times_by_arm[arm] else 0.0
        med_tok = statistics.median(tokens_by_arm[arm]) if tokens_by_arm[arm] else 0
        lines.append(f"| `{arm}` | {sum(sc)}/{len(sc)} ({rate:.1%}) | {med_t:.2f} | {med_tok:.0f} |")

    if "vanilla" in scores_by_arm and "full" in scores_by_arm:
        diff, lo, hi = _bootstrap_diff_ci(scores_by_arm["vanilla"], scores_by_arm["full"])
        lines.append(f"\nPaired lift (`full - vanilla`): {diff:+.3f} (95% bootstrap CI: [{lo:+.3f}, {hi:+.3f}])")

    report = "\n".join(lines) + "\n"
    Path(str(out_base) + ".md").write_text(report, encoding="utf-8")
    print("\n" + report)
    print(f"Report written to {out_base}.md")
    return 0


def main() -> int:
    p = argparse.ArgumentParser(description="Multi-harness evaluation runner for project-harness.")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("verify-fixtures", help="Validate triggers, pre-fix task baselines, and redteam JSON")
    sub.add_parser("redteam", help="Run deterministic security red-team suite")

    pt = sub.add_parser("triggers", help="Run trigger-routing precision/recall/false-autoload eval")
    pt.add_argument("--harness", required=True, choices=["mock", "claude", "gemini", "agy", "codex"])
    pt.add_argument("--model", default="")
    pt.add_argument("--limit", type=int, default=0)
    pt.add_argument("--timeout", type=int, default=120)
    pt.add_argument("--out-dir", default="")

    pa = sub.add_parser("ablation", help="Run paired A/B coding ablation over frozen tasks")
    pa.add_argument("--harness", required=True, choices=["mock", "claude", "gemini", "agy", "codex"])
    pa.add_argument("--model", default="")
    pa.add_argument("--arms", default="vanilla,minimal,full")
    pa.add_argument("--trials", type=int, default=3)
    pa.add_argument("--task", default="")
    pa.add_argument("--timeout", type=int, default=300)
    pa.add_argument("--docker", default="", help="Optional Docker image for --network=none task isolation")
    pa.add_argument("--out-dir", default="")

    args = p.parse_args()
    if args.cmd == "verify-fixtures":
        return cmd_verify_fixtures(args)
    if args.cmd == "redteam":
        return cmd_redteam(args)
    if args.cmd == "triggers":
        return cmd_triggers(args)
    if args.cmd == "ablation":
        return cmd_ablation(args)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
