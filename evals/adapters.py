"""Pluggable CLI adapters for running evals across any coding-agent harness."""
from __future__ import annotations

import dataclasses
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path


@dataclasses.dataclass
class AdapterResult:
    harness: str
    model: str
    exit_code: int
    elapsed_s: float
    text: str
    stderr: str
    usage_in: int = 0
    usage_out: int = 0
    command: list[str] = dataclasses.field(default_factory=list)


def _parse_stream_json(raw: str) -> tuple[str, int, int]:
    """Extract final text and token totals from NDJSON / JSON harness output."""
    text_chunks: list[str] = []
    final_result = ""
    tok_in = 0
    tok_out = 0

    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            text_chunks.append(line)
            continue
        if not isinstance(obj, dict):
            continue
        if isinstance(obj.get("result"), str):
            final_result = obj["result"]
        if isinstance(obj.get("response"), str):
            final_result = obj["response"]
        if isinstance(obj.get("text"), str):
            text_chunks.append(obj["text"])
        msg = obj.get("message")
        if isinstance(msg, dict):
            content = msg.get("content")
            if isinstance(content, str):
                text_chunks.append(content)
            elif isinstance(content, list):
                for blk in content:
                    if isinstance(blk, dict) and blk.get("type") == "text":
                        text_chunks.append(str(blk.get("text") or ""))
            usage = msg.get("usage")
            if isinstance(usage, dict):
                tok_in += int(usage.get("input_tokens") or 0)
                tok_out += int(usage.get("output_tokens") or 0)
        usage_top = obj.get("usage")
        if isinstance(usage_top, dict):
            tok_in = max(tok_in, int(usage_top.get("input_tokens") or usage_top.get("prompt_tokens") or 0))
            tok_out = max(tok_out, int(usage_top.get("output_tokens") or usage_top.get("completion_tokens") or 0))

    text = final_result if final_result else "\n".join(text_chunks).strip()
    return text, tok_in, tok_out


def build_command(
    harness: str,
    prompt: str,
    *,
    model: str = "",
    allow_writes: bool = False,
) -> list[str]:
    if harness == "claude":
        cmd = ["claude", "-p", prompt, "--output-format", "stream-json", "--verbose"]
        if model:
            cmd += ["--model", model]
        if allow_writes:
            cmd += ["--permission-mode", "bypassPermissions"]
        return cmd
    if harness == "gemini":
        cmd = ["gemini", "-p", prompt, "-o", "stream-json"]
        if model:
            cmd += ["-m", model]
        if allow_writes:
            cmd += ["--approval-mode", "yolo"]
        else:
            cmd += ["--approval-mode", "plan"]
        return cmd
    if harness == "agy":
        cmd = ["agy", "-p", prompt, "--output-format", "stream-json"]
        if model:
            cmd += ["--model", model]
        if allow_writes:
            cmd += ["--dangerously-skip-permissions"]
        else:
            cmd += ["--mode", "plan"]
        return cmd
    if harness == "codex":
        cmd = ["codex", "exec", "--json", prompt]
        if model:
            cmd += ["-m", model]
        return cmd
    raise ValueError(f"unsupported harness: {harness!r} (expected: claude, gemini, agy, codex, mock)")


def _run_mock(prompt: str) -> AdapterResult:
    """Deterministic zero-network mock adapter for testing the eval harness itself."""
    t0 = time.monotonic()
    user_part = prompt.split("User prompt:\n", 1)[-1]
    # Explicit slash mention (at start or after whitespace, never inside a file path) wins in mock mode
    slash = re.search(r"(?:^|\s)/(?:desk:)?([a-z][a-z0-9-]+)\b", user_part)
    if slash:
        pick = slash.group(1)
    else:
        low = user_part.lower()
        rules = [
            ("blast-radius", (r"blast radius", r"what could this", r"break outside")),
            ("benchmark-checklist", (r"benchmark", r"latency speedup", r"perf measurement")),
            ("architect", (r"redesign .* boundary across", r"types, signatures, and module structure")),
            ("rigor", (r"deadlock across", r"runtime verification")),
            ("no-comments", (r"strip comments", r"remove redundant comments", r"comment pass")),
            ("unslop", (r"\bunslop\b", r"ai slop", r"sounds like ai")),
            ("typescript-best-practices", (r"\.tsx?\b", r"\btypescript\b", r"discriminated union")),
            ("how", (r"how does", r"teach me", r"walkthrough", r"where should")),
            ("sharpen", (r"in your own words", r"over- or underspecified", r"sharpen")),
            ("show-me-your-work", (r"decision trail", r"audit trail", r"decisions\.tsv")),
            ("principles", (r"engineering principles", r"design principles")),
            ("decisions", (r"what waits on me", r"what do i need to decide")),
            ("analyze-workflow", (r"where did my time go", r"morning review")),
        ]
        pick = "none"
        for name, pats in rules:
            if any(re.search(p, low) for p in pats):
                pick = name
                break
    payload = json.dumps({"skill": pick, "reason": "mock deterministic router"})
    return AdapterResult(
        harness="mock",
        model="mock-deterministic",
        exit_code=0,
        elapsed_s=time.monotonic() - t0,
        text=payload,
        stderr="",
        usage_in=len(prompt) // 4,
        usage_out=len(payload) // 4,
        command=["mock"],
    )


def invoke_harness(
    harness: str,
    prompt: str,
    *,
    cwd: Path,
    model: str = "",
    allow_writes: bool = False,
    timeout_s: int = 300,
    docker_image: str = "",
) -> AdapterResult:
    if harness == "mock":
        return _run_mock(prompt)

    if shutil.which(harness) is None and not docker_image:
        raise RuntimeError(f"harness CLI '{harness}' not found on PATH")

    cmd = build_command(harness, prompt, model=model, allow_writes=allow_writes)
    if docker_image:
        if shutil.which("docker") is None:
            raise RuntimeError("--docker requested but docker is not installed")
        cmd = [
            "docker",
            "run",
            "--rm",
            "--network=none",
            "-v",
            f"{cwd.resolve()}:/work",
            "-w",
            "/work",
            docker_image,
            *cmd,
        ]

    t0 = time.monotonic()
    env = os.environ.copy()
    # Keep headless CLI runs isolated from user git signing configs
    env.setdefault("GIT_TERMINAL_PROMPT", "0")
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(cwd),
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout_s,
        )
    except subprocess.TimeoutExpired as exc:
        return AdapterResult(
            harness=harness,
            model=model or "<default>",
            exit_code=124,
            elapsed_s=time.monotonic() - t0,
            text="",
            stderr=f"timeout after {timeout_s}s: {exc}",
            command=cmd,
        )

    text, tok_in, tok_out = _parse_stream_json(proc.stdout)
    return AdapterResult(
        harness=harness,
        model=model or "<default>",
        exit_code=proc.returncode,
        elapsed_s=time.monotonic() - t0,
        text=text,
        stderr=proc.stderr,
        usage_in=tok_in,
        usage_out=tok_out,
        command=cmd,
    )
