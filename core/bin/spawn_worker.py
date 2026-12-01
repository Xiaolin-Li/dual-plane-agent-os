#!/usr/bin/env python3
"""Tier-3 cross-platform isolated specialist session spawner (stdlib only).

Spawns a standalone headless worker session (GitHub Copilot CLI, Claude Code, or
OpenAI Codex CLI) against a validated .work/brief.json, then checks .work/receipt.json
on exit. Works identically on Linux, macOS, Windows, and cloud VMs.
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import shutil
import subprocess
import sys
import uuid

SCRIPT_DIR = pathlib.Path(__file__).resolve().parent
VERIFIER_DIR = SCRIPT_DIR.parent / "verifiers"
sys.path.insert(0, str(VERIFIER_DIR))
import check_artifact  # noqa: E402

STRIP_ENV_PREFIXES = (
    "COPILOT_SESSION",
    "COPILOT_AGENT_SESSION",
    "COPILOT_CUSTOM_INSTRUCTIONS",
    "CLAUDECODE",
)


def clean_child_env(base_env: dict[str, str] | None = None) -> dict[str, str]:
    """Strip parent session env vars so standalone child workers never collide with parent locks."""
    src = os.environ if base_env is None else base_env
    return {
        k: v
        for k, v in src.items()
        if not k.upper().startswith(STRIP_ENV_PREFIXES)
    }


def detect_harness(preferred: str) -> str:
    if preferred != "auto":
        return preferred
    for candidate in ("copilot", "claude", "codex"):
        if shutil.which(candidate):
            return candidate
    raise RuntimeError("No supported CLI harness found on PATH (copilot, claude, or codex).")


def build_command(
    harness: str,
    *,
    prompt: str,
    model: str | None,
    effort: str | None,
    agent: str | None,
    session_id: str,
) -> list[str]:
    if harness == "copilot":
        cmd = ["copilot", "-p", prompt, "--yolo"]
        if model:
            cmd += ["--model", model]
        if effort:
            cmd += ["--reasoning-effort", effort]
        cmd += ["--context", "long_context"]
        if agent:
            cmd += ["--agent", agent]
        return cmd

    if harness == "claude":
        cmd = ["claude", "-p", prompt, "--dangerously-skip-permissions"]
        if model:
            cmd += ["--model", model]
        return cmd

    if harness == "codex":
        cmd = ["codex", "exec", prompt]
        if model:
            cmd += ["--model", model]
        return cmd

    raise ValueError(f"Unsupported harness: {harness}")


def compose_worker_prompt(brief_path: pathlib.Path, receipt_path: pathlib.Path) -> str:
    return (
        f"Read the build brief at {brief_path} and execute it strictly within its stated work_dir and non_goals. "
        f"Run all declared acceptance_checks against actual code/artifacts. "
        f"Write a valid receipt JSON matching the Dual-Plane Artifact Contract to {receipt_path} "
        f"(fields: mission_id, round, status, deliverables, commits_or_prs, checks_executed, verified_facts, open_unknowns, state_fingerprint)."
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Spawn an isolated Tier-3 technical specialist session.")
    parser.add_argument("--brief", required=True, type=pathlib.Path, help="Path to brief.json")
    parser.add_argument("--receipt", type=pathlib.Path, default=None, help="Output receipt.json path")
    parser.add_argument("--harness", choices=["auto", "copilot", "claude", "codex"], default="auto")
    parser.add_argument("--model", type=str, default=None, help="Optional model ID override")
    parser.add_argument("--effort", type=str, default="xhigh", help="Reasoning effort override (Copilot CLI)")
    parser.add_argument("--agent", type=str, default="deep-builder", help="Agent persona name (Copilot CLI)")
    parser.add_argument("--dry-run", action="store_true", help="Validate brief and print command without running")
    parser.add_argument("--timeout", type=int, default=3600)
    args = parser.parse_args(argv)

    brief_path = args.brief.resolve()
    errors = check_artifact.validate_artifact("brief", brief_path)
    if errors:
        for e in errors:
            print(f"BRIEF ERROR: {e}", file=sys.stderr)
        return 1

    brief = json.loads(brief_path.read_text(encoding="utf-8"))
    work_dir = pathlib.Path(brief["work_dir"]).resolve()
    receipt_path = (args.receipt or (brief_path.parent / "receipt.json")).resolve()
    model = args.model or brief.get("model") or "gpt-6.2-astra"
    session_id = str(uuid.uuid4())

    harness = detect_harness(args.harness)
    prompt = compose_worker_prompt(brief_path, receipt_path)
    cmd = build_command(
        harness,
        prompt=prompt,
        model=model,
        effort=args.effort,
        agent=args.agent,
        session_id=session_id,
    )

    plan = {
        "session_id": session_id,
        "harness": harness,
        "work_dir": str(work_dir),
        "brief": str(brief_path),
        "receipt": str(receipt_path),
        "command": cmd,
    }
    if args.dry_run:
        print(json.dumps(plan, indent=2))
        return 0

    if not work_dir.exists():
        print(f"ERROR: work_dir does not exist: {work_dir}", file=sys.stderr)
        return 1

    proc = subprocess.run(
        cmd,
        cwd=str(work_dir),
        env=clean_child_env(),
        timeout=args.timeout,
        check=False,
    )
    rec_errors = check_artifact.validate_artifact("receipt", receipt_path)
    summary = {
        "session_id": session_id,
        "worker_exit_code": proc.returncode,
        "receipt_valid": len(rec_errors) == 0,
        "receipt_errors": rec_errors,
        "receipt_path": str(receipt_path),
    }
    print(json.dumps(summary, indent=2))
    return 0 if (proc.returncode == 0 and len(rec_errors) == 0) else 1


if __name__ == "__main__":
    sys.exit(main())
