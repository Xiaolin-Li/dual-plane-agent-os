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

DEFECT_SEVERITIES: set[str] = {"high", "medium", "low"}


def _is_nonempty_str(value: object) -> bool:
    return isinstance(value, str) and len(value.strip()) > 0


def _is_pos_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 1


def _is_strict_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def validate_artifact(kind: str, path: pathlib.Path, *, expected_mission_id: str | None = None) -> list[str]:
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

    if "mission_id" in data and data["mission_id"] is not None and not _is_nonempty_str(data["mission_id"]):
        errors.append("'mission_id' must be a non-empty string")
    if expected_mission_id is not None and data.get("mission_id") != expected_mission_id:
        errors.append(f"'mission_id' does not match the brief (expected {expected_mission_id!r}).")

    enum_key = (kind, "status")
    if enum_key in ENUMS and data.get("status") not in ENUMS[enum_key]:
        errors.append(
            f"Invalid status '{data.get('status')}'; expected one of {sorted(ENUMS[enum_key])}"
        )

    if kind == "brief":
        if "outcome" in data and data["outcome"] is not None and not _is_nonempty_str(data["outcome"]):
            errors.append("'outcome' must be a non-empty string")
        if "work_dir" in data and data["work_dir"] is not None and not _is_nonempty_str(data["work_dir"]):
            errors.append("'work_dir' must be a non-empty string")
        checks = data.get("acceptance_checks")
        if not isinstance(checks, list) or len(checks) == 0 or not all(_is_nonempty_str(c) for c in checks):
            errors.append("'acceptance_checks' must be a non-empty list of non-empty strings")
    elif kind == "receipt":
        if "round" in data and data["round"] is not None and not _is_pos_int(data["round"]):
            errors.append("'round' must be an integer >= 1")
        deliverables = data.get("deliverables")
        if deliverables is not None and (
            not isinstance(deliverables, list) or not all(_is_nonempty_str(d) for d in deliverables)
        ):
            errors.append("'deliverables' must be a list of non-empty strings")
        checks = data.get("checks_executed")
        if not isinstance(checks, list):
            errors.append("'checks_executed' must be a list")
        else:
            valid_checks: list[dict] = []
            for idx, item in enumerate(checks):
                if (
                    not isinstance(item, dict)
                    or not _is_nonempty_str(item.get("command"))
                    or not _is_strict_int(item.get("exit_code"))
                ):
                    errors.append(
                        f"checks_executed[{idx}] must include non-empty string 'command' and integer 'exit_code'"
                    )
                else:
                    valid_checks.append(item)
            if data.get("status") == "completed":
                if len(valid_checks) == 0:
                    errors.append("A 'completed' receipt must record at least one executed check")
                elif any(c["exit_code"] != 0 for c in valid_checks):
                    errors.append("A 'completed' receipt cannot have failing checks (exit_code != 0)")
    elif kind == "verdict":
        if "round" in data and data["round"] is not None and not _is_pos_int(data["round"]):
            errors.append("'round' must be an integer >= 1")
        checks_run = data.get("checks_run")
        if checks_run is not None and (
            not isinstance(checks_run, list) or not all(_is_nonempty_str(c) for c in checks_run)
        ):
            errors.append("'checks_run' must be a list of non-empty strings")
        defects = data.get("defects")
        if not isinstance(defects, list):
            errors.append("'defects' must be a list")
        else:
            high_defects = 0
            for idx, d in enumerate(defects):
                if not isinstance(d, dict):
                    errors.append(f"defects[{idx}] must be an object")
                    continue
                if d.get("severity") not in DEFECT_SEVERITIES:
                    errors.append(
                        f"defects[{idx}].severity must be one of {sorted(DEFECT_SEVERITIES)}"
                    )
                elif d.get("severity") == "high":
                    high_defects += 1
                for req in ("location", "issue", "fix"):
                    if not _is_nonempty_str(d.get(req)):
                        errors.append(f"defects[{idx}].{req} must be a non-empty string")
            if data.get("status") == "PASS" and high_defects > 0:
                errors.append("A 'PASS' verdict cannot contain high-severity defects")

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
