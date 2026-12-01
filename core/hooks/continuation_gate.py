#!/usr/bin/env python3
"""Opt-in deterministic anti-spin Stop/agentStop continuation backstop (stdlib only).

Prevents both failure modes:
  1. Early stop: if a workspace has an enabled `.work/mission-gate.json` with failing
     deterministic checks and remaining budget, blocks premature exit and tells the
     agent the exact failing check to resolve.
  2. Spin loops: halts cleanly (allows stop) when ALL checks pass, when `.work/NEED_HUMAN.md`
     exists, when `max_continues` is reached, or when two consecutive stops show ZERO
     workspace state delta (identical fingerprint).

When `.work/mission-gate.json` is absent or `enabled` is false, exits 0 silently.
"""

from __future__ import annotations

import hashlib
import json
import pathlib
import subprocess
import sys


def _workspace_fingerprint(cwd: pathlib.Path, checks_output: str) -> str:
    h = hashlib.sha256()
    git = subprocess.run(
        ["git", "-C", str(cwd), "status", "--porcelain"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    h.update((git.stdout or "").encode("utf-8"))
    git_head = subprocess.run(
        ["git", "-C", str(cwd), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        check=False,
    )
    h.update((git_head.stdout or "").encode("utf-8"))
    h.update(checks_output.encode("utf-8"))
    return h.hexdigest()


def evaluate_stop_gate(cwd: pathlib.Path) -> dict[str, object] | None:
    gate_file = cwd / ".work" / "mission-gate.json"
    if not gate_file.exists():
        return None
    try:
        gate = json.loads(gate_file.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not gate.get("enabled", False):
        return None

    # Allow clean stop if agent explicitly wrote a human blocker escalation
    if (cwd / ".work" / "NEED_HUMAN.md").exists():
        return None

    max_continues = int(gate.get("max_continues", 5))
    count = int(gate.get("continue_count", 0))
    if count >= max_continues:
        return None

    checks = gate.get("required_checks", [])
    failures: list[str] = []
    combined_out: list[str] = []
    for cmd in checks:
        proc = subprocess.run(
            cmd,
            cwd=str(cwd),
            shell=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
            check=False,
        )
        combined_out.append(f"{cmd}:{proc.returncode}:{proc.stdout[:300]}:{proc.stderr[:300]}")
        if proc.returncode != 0:
            failures.append(f"`{cmd}` exited {proc.returncode}")

    if not failures:
        gate["enabled"] = False
        gate["completed"] = True
        gate_file.write_text(json.dumps(gate, indent=2) + "\n", encoding="utf-8")
        return None

    fp = _workspace_fingerprint(cwd, "\n".join(combined_out))
    prev_fp = gate.get("last_fingerprint")
    if prev_fp and prev_fp == fp:
        # Anti-spin invariant: identical state across two consecutive stops -> allow stop cleanly!
        gate["halted_reason"] = "zero_state_delta"
        gate["enabled"] = False
        gate_file.write_text(json.dumps(gate, indent=2) + "\n", encoding="utf-8")
        return None

    gate["continue_count"] = count + 1
    gate["last_fingerprint"] = fp
    gate_file.write_text(json.dumps(gate, indent=2) + "\n", encoding="utf-8")

    return {
        "decision": "block",
        "reason": (
            f"Mission gate ({count + 1}/{max_continues}): required checks still failing: "
            + "; ".join(failures)
            + ". Fix these checks and re-verify, or write .work/NEED_HUMAN.md if blocked on human input."
        ),
    }


def main() -> int:
    raw = sys.stdin.read().strip()
    cwd = pathlib.Path.cwd()
    if raw:
        try:
            payload = json.loads(raw)
            if payload.get("cwd"):
                cwd = pathlib.Path(payload["cwd"])
        except Exception:
            pass

    decision = evaluate_stop_gate(cwd)
    if decision:
        print(json.dumps(decision))
    return 0


if __name__ == "__main__":
    sys.exit(main())
