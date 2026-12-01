#!/usr/bin/env python3
"""Zero-token event-gated delta probe (stdlib only).

Replaces blind fixed-interval scheduled agent prompts. Runs a cheap shell probe,
hashes its normalized stdout, and compares against a persisted state file:
  - Exit 0: state CHANGED -> safe to wake an agent turn
  - Exit 2: state UNCHANGED -> skip waking the agent (0 model tokens spent)
  - Exit 1: probe command failed

Pairs cleanly with cron, systemd timers, or packs/vm-ops/run_background.sh.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import pathlib
import subprocess
import sys
from datetime import datetime, timezone


def probe_delta(
    cmd: str,
    state_file: pathlib.Path,
    *,
    fire_on_init: bool = False,
    timeout: int = 60,
) -> tuple[int, dict[str, object]]:
    proc = subprocess.run(
        cmd,
        shell=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
    )
    now = datetime.now(timezone.utc).isoformat()
    if proc.returncode != 0:
        return 1, {
            "changed": False,
            "error": f"Probe exited {proc.returncode}: {proc.stderr.strip()[:400]}",
            "checked_utc": now,
        }

    normalized = "\n".join(line.rstrip() for line in proc.stdout.strip().splitlines())
    fp = hashlib.sha256(normalized.encode("utf-8")).hexdigest()

    prev_fp: str | None = None
    if state_file.exists():
        try:
            prev_fp = json.loads(state_file.read_text(encoding="utf-8")).get("fingerprint")
        except Exception:
            prev_fp = None

    is_first = prev_fp is None
    changed = (is_first and fire_on_init) or (not is_first and fp != prev_fp)

    state_file.parent.mkdir(parents=True, exist_ok=True)
    state_file.write_text(
        json.dumps(
            {
                "fingerprint": fp,
                "checked_utc": now,
                "last_changed_utc": now if changed or is_first else None,
                "preview": normalized[:500],
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    payload: dict[str, object] = {
        "changed": changed,
        "initialized": is_first,
        "fingerprint": fp,
        "previous_fingerprint": prev_fp,
        "checked_utc": now,
        "output": normalized[:2000],
    }
    return (0 if changed else 2), payload


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Event-gated delta probe for zero-spin automation.")
    parser.add_argument("--cmd", required=True, help="Shell probe command whose stdout represents external state.")
    parser.add_argument("--state", required=True, type=pathlib.Path, help="JSON state file path.")
    parser.add_argument("--fire-on-init", action="store_true", help="Exit 0 on initial baseline capture.")
    parser.add_argument("--timeout", type=int, default=60)
    args = parser.parse_args(argv)

    code, payload = probe_delta(
        args.cmd, args.state, fire_on_init=args.fire_on_init, timeout=args.timeout
    )
    print(json.dumps(payload, indent=2))
    return code


if __name__ == "__main__":
    sys.exit(main())
