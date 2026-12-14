#!/usr/bin/env python3
"""Tier-3 cross-platform isolated specialist session spawner (stdlib only).

Spawns a standalone headless worker session (GitHub Copilot CLI, Claude Code, or
OpenAI Codex CLI) against a validated .work/brief.json, then checks .work/receipt.json
on exit. Works identically on Linux, macOS, Windows, and cloud VMs.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import pathlib
import shutil
import subprocess
import sys
import uuid

SCRIPT_DIR = pathlib.Path(__file__).resolve().parent
CORE_DIR = SCRIPT_DIR.parent
if CORE_DIR.name == "optional":  # Repository layout; installed workers live under core/bin.
    CORE_DIR = CORE_DIR.parent / "core"
VERIFIER_DIR = CORE_DIR / "verifiers"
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


def _clean_setting(val: object) -> str | None:
    if isinstance(val, str):
        s = val.strip()
        if s and s != "inherit":
            return s
    return None


def resolve_copilot_builder_defaults(
    role: str = "deep-builder",
    *,
    copilot_home: pathlib.Path | None = None,
) -> tuple[str | None, str | None, str | None]:
    """Read (model, effort, context_tier) from settings.json -> models.default.json.

    Returns None for any field set to 'inherit' so sentinel values are never passed to CLI flags.
    """
    ch = copilot_home
    if ch is None:
        env_ch = os.environ.get("COPILOT_HOME", "").strip()
        ch = pathlib.Path(env_ch).expanduser() if env_ch else (pathlib.Path.home() / ".copilot")

    settings_path = ch / "settings.json"
    s_agents: dict = {}
    s_ctx: str | None = None
    if settings_path.exists():
        try:
            sdata = json.loads(settings_path.read_text(encoding="utf-8-sig"))
            s_agents = (sdata.get("subagents") or {}).get("agents") or {}
            s_ctx = _clean_setting(sdata.get("contextTier"))
        except Exception:
            pass

    if role in s_agents and isinstance(s_agents[role], dict):
        rcfg = s_agents[role]
        return (
            _clean_setting(rcfg.get("model")),
            _clean_setting(rcfg.get("effortLevel")),
            _clean_setting(rcfg.get("contextTier")) or s_ctx,
        )

    for preset_cand in (
        CORE_DIR / "models.default.json",
        pathlib.Path.home() / ".agent-os" / "core" / "models.default.json",
    ):
        if preset_cand.exists():
            try:
                pdata = json.loads(preset_cand.read_text(encoding="utf-8-sig"))
                pcfg = ((pdata.get("subagents") or {}).get("agents") or {}).get(role) or {}
                return (
                    _clean_setting(pcfg.get("model")),
                    _clean_setting(pcfg.get("effortLevel")),
                    _clean_setting(pcfg.get("contextTier")) or _clean_setting(pdata.get("contextTier")),
                )
            except Exception:
                pass
    return None, None, "long_context"


def build_command(
    harness: str,
    *,
    prompt: str,
    model: str | None,
    effort: str | None,
    agent: str | None,
    session_id: str,
    context_tier: str | None = "long_context",
) -> list[str]:
    clean_model = _clean_setting(model)
    clean_effort = _clean_setting(effort)
    clean_ctx = _clean_setting(context_tier)

    if harness == "copilot":
        cmd = ["copilot", "-p", prompt, "--yolo"]
        if clean_model:
            cmd += ["--model", clean_model]
        if clean_effort:
            cmd += ["--reasoning-effort", clean_effort]
        if clean_ctx:
            cmd += ["--context", clean_ctx]
        if agent:
            cmd += ["--agent", agent]
        return cmd

    if harness == "claude":
        cmd = ["claude", "-p", prompt, "--dangerously-skip-permissions"]
        if clean_model:
            cmd += ["--model", clean_model]
        return cmd

    if harness == "codex":
        cmd = ["codex", "exec", prompt]
        if clean_model:
            cmd += ["--model", clean_model]
        return cmd

    raise ValueError(f"Unsupported harness: {harness}")


def compose_worker_prompt(brief_path: pathlib.Path, receipt_path: pathlib.Path, brief_sha256: str) -> str:
    return (
        f"Read the build brief at {brief_path} and execute it strictly within its stated work_dir and non_goals. "
        f"Before building, verify the brief file bytes have SHA-256 {brief_sha256}; stop on mismatch. "
        f"Run all declared acceptance_checks against actual code/artifacts. "
        "For required_files, list their exact relative paths in deliverables and record file_hashes "
        "as [{\"path\":\"...\",\"sha256\":\"...\"}] from the final bytes. "
        f"Write a valid receipt JSON matching the Dual-Plane Artifact Contract to {receipt_path} "
        f"(fields: mission_id, round, status, deliverables, commits_or_prs, checks_executed, verified_facts, open_unknowns, state_fingerprint). "
        f'Include "brief_sha256": "{brief_sha256}" for every status.'
    )


def receipt_fingerprint(path: pathlib.Path) -> tuple[int, int, bytes] | None:
    try:
        with path.open("rb") as stream:
            stat = os.fstat(stream.fileno())
            return stat.st_mtime_ns, stat.st_size, hashlib.sha256(stream.read()).digest()
    except FileNotFoundError:
        return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Spawn an isolated Tier-3 technical specialist session.")
    parser.add_argument("--brief", required=True, type=pathlib.Path, help="Path to brief.json")
    parser.add_argument("--receipt", type=pathlib.Path, default=None, help="Output receipt.json path")
    parser.add_argument("--harness", choices=["auto", "copilot", "claude", "codex"], default="auto")
    parser.add_argument("--model", type=str, default=None, help="Optional explicit model ID override")
    parser.add_argument("--effort", type=str, default=None, help="Reasoning effort override (Copilot CLI)")
    parser.add_argument("--agent", type=str, default="deep-builder", help="Agent persona name (Copilot CLI)")
    parser.add_argument("--dry-run", action="store_true", help="Validate brief and print command without running")
    parser.add_argument("--timeout", type=int, default=3600)
    args = parser.parse_args(argv)

    brief_path = args.brief.resolve()
    try:
        brief, brief_hash = check_artifact.read_artifact("brief", brief_path)
        work_dir = check_artifact.resolve_work_dir(brief_path, brief["work_dir"])
    except check_artifact.EvidenceProblem as exc:
        for e in exc.errors:
            print(f"BRIEF ERROR: {e}", file=sys.stderr)
        return 1

    receipt_path = (args.receipt or (brief_path.parent / "receipt.json")).resolve()
    session_id = str(uuid.uuid4())
    harness = detect_harness(args.harness)

    explicit_model = _clean_setting(args.model) or _clean_setting(brief.get("model"))
    if harness == "copilot":
        def_model, def_effort, def_ctx = resolve_copilot_builder_defaults(args.agent or "deep-builder")
        model = explicit_model or def_model
        effort = _clean_setting(args.effort) or def_effort
        context_tier = def_ctx
    else:
        # Never feed Copilot model IDs from settings.json into Claude or Codex harnesses.
        model = explicit_model
        effort = _clean_setting(args.effort)
        context_tier = None

    prompt = compose_worker_prompt(brief_path, receipt_path, brief_hash)
    cmd = build_command(
        harness,
        prompt=prompt,
        model=model,
        effort=effort,
        agent=args.agent,
        session_id=session_id,
        context_tier=context_tier,
    )

    plan = {
        "session_id": session_id,
        "harness": harness,
        "work_dir": str(work_dir),
        "brief": str(brief_path),
        "brief_sha256": brief_hash,
        "receipt": str(receipt_path),
        "command": cmd,
    }
    if args.dry_run:
        print(json.dumps(plan, indent=2))
        return 0

    if not work_dir.exists():
        print(f"ERROR: work_dir does not exist: {work_dir}", file=sys.stderr)
        return 1

    previous_receipt_backup: str | None = None
    if receipt_path.exists():
        backup = receipt_path.with_name(f"{receipt_path.stem}.prev.{session_id[:8]}{receipt_path.suffix}")
        os.replace(receipt_path, backup)
        previous_receipt_backup = str(backup)
    proc = subprocess.run(
        cmd,
        cwd=str(work_dir),
        env=clean_child_env(),
        timeout=args.timeout,
        check=False,
    )
    evidence = check_artifact.evaluate_evidence(brief_path.parent, brief_path=brief_path, receipt_path=receipt_path,
                                                expected_brief_sha256=brief_hash,
                                                expected_work_dir=work_dir if brief.get("required_files") else None)
    # This process owns builder handoff, not subsequent independent review.
    completed = evidence["builder_status"] == "completed"
    summary = {
        "session_id": session_id,
        "worker_exit_code": proc.returncode,
        "receipt_valid": evidence["builder_status"] is not None,
        "receipt_accepted": completed,
        "receipt_errors": [] if completed else evidence["reasons"],
        "evidence_state": evidence["state"],
        "evidence_binding": evidence["binding"],
        "checked_files": evidence["checked_files"],
        "receipt_path": str(receipt_path),
    }
    if previous_receipt_backup is not None:
        summary["previous_receipt_backup"] = previous_receipt_backup
    print(json.dumps(summary, indent=2))
    return 0 if proc.returncode == 0 and completed else 1


if __name__ == "__main__":
    sys.exit(main())
