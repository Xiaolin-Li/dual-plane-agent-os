#!/usr/bin/env python3
"""Validate 3-file Artifact Contract (brief / receipt / verdict) and detect spin loops."""

from __future__ import annotations

import argparse
import json
import pathlib
import sys

REQUIRED: dict[str, list[str]] = {
    "brief": ["mission_id", "outcome", "work_dir", "acceptance_checks"],
    "receipt": ["mission_id", "round", "status", "deliverables", "checks_executed"],
    "verdict": ["mission_id", "round", "status", "checks_run", "defects"],
}

ENUMS: dict[tuple[str, str], set[str]] = {
    ("receipt", "status"): {"completed", "partial", "blocked"},
    ("verdict", "status"): {"PASS", "REVISE", "ESCALATE"},
}


def validate_artifact(kind: str, path: pathlib.Path) -> list[str]:
    errors: list[str] = []
    if kind not in REQUIRED:
        return [f"Unknown artifact kind '{kind}'. Expected: {', '.join(REQUIRED)}"]
    if not path.exists():
        return [f"File not found: {path}"]
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        return [f"Invalid JSON in {path}: {exc}"]
    if not isinstance(data, dict):
        return [f"Expected JSON object in {path}"]

    for field in REQUIRED[kind]:
        if field not in data or data[field] is None:
            errors.append(f"Missing required field '{field}'")

    enum_key = (kind, "status")
    if enum_key in ENUMS and data.get("status") not in ENUMS[enum_key]:
        errors.append(
            f"Invalid status '{data.get('status')}'; expected one of {sorted(ENUMS[enum_key])}"
        )

    if kind == "brief":
        checks = data.get("acceptance_checks")
        if not isinstance(checks, list) or len(checks) == 0:
            errors.append("'acceptance_checks' must be a non-empty list")
    elif kind == "receipt":
        checks = data.get("checks_executed")
        if not isinstance(checks, list):
            errors.append("'checks_executed' must be a list")
        else:
            for idx, item in enumerate(checks):
                if not isinstance(item, dict) or "command" not in item or "exit_code" not in item:
                    errors.append(f"checks_executed[{idx}] must include 'command' and 'exit_code'")
    elif kind == "verdict":
        defects = data.get("defects")
        if not isinstance(defects, list):
            errors.append("'defects' must be a list")
        else:
            for idx, d in enumerate(defects):
                for req in ("severity", "location", "issue", "fix"):
                    if not isinstance(d, dict) or req not in d:
                        errors.append(f"defects[{idx}] missing '{req}'")

    return errors


def check_progress_delta(prev_receipt: pathlib.Path, curr_receipt: pathlib.Path) -> list[str]:
    errors: list[str] = []
    p = json.loads(prev_receipt.read_text(encoding="utf-8"))
    c = json.loads(curr_receipt.read_text(encoding="utf-8"))
    if c.get("round", 0) <= p.get("round", 0):
        errors.append("Round number did not advance.")
    if (
        p.get("state_fingerprint")
        and c.get("state_fingerprint")
        and p["state_fingerprint"] == c["state_fingerprint"]
    ):
        errors.append(
            "Zero state delta detected (identical state_fingerprint across rounds): halt loop and escalate."
        )
    if (
        p.get("deliverables") == c.get("deliverables")
        and p.get("commits_or_prs") == c.get("commits_or_prs")
        and p.get("status") == c.get("status") == "blocked"
    ):
        errors.append("Repeated identical blocked state across rounds: escalate to human.")
    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate Dual-Plane Artifact Contract files.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    v = sub.add_parser("validate")
    v.add_argument("kind", choices=["brief", "receipt", "verdict"])
    v.add_argument("file", type=pathlib.Path)

    d = sub.add_parser("delta")
    d.add_argument("prev_receipt", type=pathlib.Path)
    d.add_argument("curr_receipt", type=pathlib.Path)

    args = parser.parse_args(argv)
    if args.cmd == "validate":
        errs = validate_artifact(args.kind, args.file)
    else:
        errs = check_progress_delta(args.prev_receipt, args.curr_receipt)

    if errs:
        for e in errs:
            print(f"ERROR: {e}")
        return 1
    print("PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
