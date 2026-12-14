#!/usr/bin/env python3
"""Validate 3-file Artifact Contract (brief / receipt / verdict) and detect spin loops."""

from __future__ import annotations

import argparse
from collections import Counter
from collections.abc import Callable
import hashlib
import json
import pathlib
import re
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

# Keep the standalone verifier self-contained. The contract test compares these
# top-level allowlists with the published schema.
TEXT_FIELDS = {
    "brief": {"summary", "created_utc", "audience", "profile", "model"},
    "receipt": {"summary", "completed_utc"},
    "verdict": {"summary", "evaluated_utc"},
}
TEXT_LIST_FIELDS = {
    "brief": {"non_goals", "grounded_sources"},
    "receipt": {"commits_or_prs", "verified_facts", "open_unknowns"},
    "verdict": {"residual_risks"},
}
KNOWN_FIELDS = {
    kind: set(REQUIRED[kind]) | TEXT_FIELDS[kind] | TEXT_LIST_FIELDS[kind] | {"state_fingerprint"} | fields
    for kind, fields in {
        "brief": {"round", "review_required", "max_rounds", "required_files"},
        "receipt": {"brief_sha256", "file_hashes"}, "verdict": {"receipt_sha256"},
    }.items()
}


def _is_nonempty_str(value: object) -> bool:
    return isinstance(value, str) and len(value.strip()) > 0


def _is_pos_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 1


def _is_strict_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _file_name(name: object) -> bool:
    return (isinstance(name, str) and bool(name.strip()) and "\0" not in name and ":" not in name
            and all(piece not in ("", ".", "..") for piece in re.split(r"[/\\]", name)))


def _sha256(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[a-fA-F0-9]{64}", value) is not None


class EvidenceProblem(ValueError):
    def __init__(self, state: str, errors: list[str]):
        super().__init__("; ".join(errors))
        self.state = state
        self.errors = errors


def _unique_fields(pairs: list[tuple[str, object]]) -> dict:
    data = {}
    for key, value in pairs:
        if key in data:
            raise ValueError(f"Duplicate JSON field {key!r}")
        data[key] = value
    return data


def read_artifact(kind: str, path: pathlib.Path, *, expected: dict | None = None) -> tuple[dict, str]:
    """Validate one snapshot; return the object and SHA-256 of those exact file bytes."""
    if kind not in REQUIRED:
        raise EvidenceProblem("malformed", [f"Unknown artifact kind '{kind}'. Expected: {', '.join(REQUIRED)}"])
    try:
        raw = path.read_bytes()
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_fields)
    except FileNotFoundError as exc:
        if path.is_symlink():
            raise EvidenceProblem("malformed", [f"Broken {kind} link: {path}"]) from exc
        raise EvidenceProblem("missing", [f"File not found: {path}"]) from exc
    except (OSError, ValueError, RecursionError) as exc:
        raise EvidenceProblem("malformed", [f"Cannot read {kind} JSON at {path}: {exc}"]) from exc
    if not isinstance(data, dict):
        raise EvidenceProblem("malformed", [f"Expected JSON object in {path}"])

    errors: list[str] = []
    failed: list[str] = []
    incomplete: list[str] = []
    for field in sorted(data.keys() - KNOWN_FIELDS[kind]):
        errors.append(f"Unknown {kind} field {field!r}")
    for field in sorted(data.keys() & TEXT_FIELDS[kind]):
        if not isinstance(data[field], str):
            errors.append(f"{field!r} must be a string")
    for field in sorted(data.keys() & TEXT_LIST_FIELDS[kind]):
        if not isinstance(data[field], list) or not all(isinstance(s, str) for s in data[field]):
            errors.append(f"{field!r} must be a list of strings")
    for field in REQUIRED[kind]:
        if field not in data or data[field] is None:
            errors.append(f"Missing required field '{field}'")

    if "mission_id" in data and data["mission_id"] is not None and not _is_nonempty_str(data["mission_id"]):
        errors.append("'mission_id' must be a non-empty string")
    if "state_fingerprint" in data and not _is_nonempty_str(data["state_fingerprint"]):
        errors.append("'state_fingerprint' must be a non-empty string")
    if "round" in data and not _is_pos_int(data["round"]):
        errors.append("'round' must be an integer >= 1")
    link = {"receipt": "brief_sha256", "verdict": "receipt_sha256"}.get(kind)
    if link is not None and link in data and not _sha256(data[link]):
        errors.append(f"'{link}' must be a 64-digit hexadecimal SHA-256")

    enum_key = (kind, "status")
    if enum_key in ENUMS and (not isinstance(data.get("status"), str) or data["status"] not in ENUMS[enum_key]):
        errors.append(
            f"Invalid status '{data.get('status')}'; expected one of {sorted(ENUMS[enum_key])}"
        )

    if kind == "brief":
        if "max_rounds" in data and not (_is_pos_int(data["max_rounds"]) and data["max_rounds"] <= 5):
            errors.append("'max_rounds' must be an integer from 1 to 5")
        if "review_required" in data and not isinstance(data["review_required"], bool):
            errors.append("'review_required' must be a boolean")
        if "outcome" in data and data["outcome"] is not None and not _is_nonempty_str(data["outcome"]):
            errors.append("'outcome' must be a non-empty string")
        if "work_dir" in data and data["work_dir"] is not None and not _is_nonempty_str(data["work_dir"]):
            errors.append("'work_dir' must be a non-empty string")
        checks = data.get("acceptance_checks")
        if not isinstance(checks, list) or len(checks) == 0 or not all(_is_nonempty_str(c) for c in checks):
            errors.append("'acceptance_checks' must be a non-empty list of non-empty strings")
        required = data.get("required_files", [])
        if (not isinstance(required, list) or not all(_file_name(name) for name in required)
                or len(required) != len(set(required))):
            errors.append("'required_files' must list distinct work_dir-relative file paths")
    elif kind == "receipt":
        hashes = data.get("file_hashes", [])
        if (not isinstance(hashes, list) or not all(
                isinstance(item, dict) and item.keys() == {"path", "sha256"}
                and _file_name(item["path"]) and _sha256(item["sha256"]) for item in hashes)
                or len(hashes) != len({item["path"] for item in hashes})):
            errors.append("'file_hashes' must list distinct relative paths and SHA-256 digests")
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
                if isinstance(item, dict):
                    for field in sorted(item.keys() - {"command", "exit_code", "summary"}):
                        errors.append(f"Unknown checks_executed[{idx}] field {field!r}")
                    if "summary" in item and not isinstance(item["summary"], str):
                        errors.append(f"checks_executed[{idx}].summary must be a string")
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
                    incomplete.append("A 'completed' receipt must record at least one executed check")
                for c in valid_checks:
                    if c["exit_code"] != 0:
                        failed.append(f"A 'completed' receipt cannot have failing checks: "
                                      f"{c['command']!r} exited {c['exit_code']}")
    elif kind == "verdict":
        checks_run = data.get("checks_run")
        if checks_run is not None and (
            not isinstance(checks_run, list) or not all(_is_nonempty_str(c) for c in checks_run)
        ):
            errors.append("'checks_run' must be a list of non-empty strings")
        if data.get("status") == "PASS" and checks_run == []:
            incomplete.append("A 'PASS' verdict must record at least one review check in 'checks_run'")
        defects = data.get("defects")
        if not isinstance(defects, list):
            errors.append("'defects' must be a list")
        else:
            for idx, d in enumerate(defects):
                if not isinstance(d, dict):
                    errors.append(f"defects[{idx}] must be an object")
                    continue
                for field in sorted(d.keys() - {"severity", "location", "issue", "fix"}):
                    errors.append(f"Unknown defects[{idx}] field {field!r}")
                if not isinstance(d.get("severity"), str) or d["severity"] not in DEFECT_SEVERITIES:
                    errors.append(
                        f"defects[{idx}].severity must be one of {sorted(DEFECT_SEVERITIES)}"
                    )
                elif data.get("status") == "PASS" and d["severity"] in ("high", "medium"):
                    failed.append(f"A 'PASS' verdict cannot contain {d['severity']}-severity defects (defects[{idx}])")
                for req in ("location", "issue", "fix"):
                    if not _is_nonempty_str(d.get(req)):
                        errors.append(f"defects[{idx}].{req} must be a non-empty string")

    if errors:
        raise EvidenceProblem("malformed", errors + failed + incomplete)
    # Establish identity before attributing a well-formed old check or verdict to this mission.
    for field, value in (expected or {}).items():
        if field == link:
            if field not in data or data[field].lower() == value:
                continue
        elif data.get(field) == value:
            continue
        raise EvidenceProblem("stale", [f"{kind.capitalize()} {field} does not match the current handoff."])
    if failed or incomplete:
        raise EvidenceProblem("failed" if failed else "incomplete", failed + incomplete)
    return data, hashlib.sha256(raw).hexdigest()


def validate_artifact(kind: str, path: pathlib.Path, *, expected_mission_id: str | None = None) -> list[str]:
    """Standalone artifact validity, not mission completion."""
    try:
        expected = {"mission_id": expected_mission_id} if expected_mission_id is not None else None
        read_artifact(kind, path, expected=expected)
    except EvidenceProblem as exc:
        return exc.errors
    return []


def _resolved(path: pathlib.Path) -> pathlib.Path:
    try:
        return path.resolve(strict=True)
    except (OSError, RuntimeError, ValueError) as exc:
        raise EvidenceProblem("stale", [f"Cannot resolve evidence scope {path}: {exc}"]) from exc


def resolve_work_dir(brief_path: pathlib.Path, declared_dir: str) -> pathlib.Path:
    directory = _resolved(brief_path).parent
    target = pathlib.Path(declared_dir)
    if target.anchor and not target.is_absolute():
        raise EvidenceProblem("malformed", ["brief.work_dir has an ambiguous drive or root."])
    base = directory.parent if directory.name == ".work" else directory
    resolved = _resolved(base / target)
    if not resolved.is_dir():
        raise EvidenceProblem("malformed", ["brief.work_dir must name a directory."])
    return resolved


def _external_to_repo(path: pathlib.Path, root: pathlib.Path) -> bool:
    directory = _resolved(path).parent
    if not directory.is_relative_to(root):
        return True
    # A nested checkout or submodule owns its own receipts even when physically below root.
    while directory != root:
        marker = directory / ".git"
        try:
            marker.lstat()
        except FileNotFoundError:
            directory = directory.parent
        except OSError as exc:
            raise EvidenceProblem("stale", [f"Cannot establish repository ownership at {directory}: {exc}"]) from exc
        else:
            return True
    return False


def hash_stream(stream) -> str:
    digest = hashlib.sha256()
    for chunk in iter(lambda: stream.read(1 << 20), b""):
        digest.update(chunk)
    return digest.hexdigest()


def _local_digest(root: pathlib.Path, name: str) -> str:
    path = (root / name).resolve(strict=True)
    if not path.is_relative_to(root) or not path.is_file():
        raise EvidenceProblem("failed", [f"Expected a regular file within work_dir: {name}"])
    with path.open("rb") as stream:
        return hash_stream(stream)


def _check_files(root: pathlib.Path, required: list[str], receipt: dict,
                 file_digest: Callable[[pathlib.Path, str], str]) -> None:
    hashes = {entry["path"]: entry["sha256"].lower() for entry in receipt.get("file_hashes", [])}
    if set(hashes) != set(required) or not set(required).issubset(receipt["deliverables"]):
        raise EvidenceProblem("incomplete", ["List every required file in deliverables and hash exactly those files."])
    for name, expected in hashes.items():
        try:
            actual = file_digest(root, name)
        except FileNotFoundError as exc:
            raise EvidenceProblem("missing", [f"Required file missing: {name}"]) from exc
        except (OSError, RuntimeError) as exc:
            raise EvidenceProblem("failed", [f"Cannot check required file {name}: {exc}"]) from exc
        if actual != expected:
            raise EvidenceProblem("stale", [f"Required file changed after verification: {name}"])


def evaluate_evidence(
    work_dir: pathlib.Path, *, brief_path: pathlib.Path | None = None,
    receipt_path: pathlib.Path | None = None, allow_receipt_only: bool = False,
    expected_brief_sha256: str | None = None, match_current_receipt: bool = False,
    expected_work_dir: pathlib.Path | None = None,
    file_digest: Callable[[pathlib.Path, str], str] | None = None,
) -> dict:
    """Evaluate the current handoff without executing its commands or retaining prior reads."""
    verdict_path = work_dir / "verdict.json"
    brief_path = brief_path or work_dir / "brief.json"
    current_path = work_dir / "receipt.json"
    receipt_path = receipt_path or current_path
    links: list[bool] = []
    result = dict(mission_id=None, outcome=None, round=None, state_fingerprint=None,
                  brief_sha256=None, receipt_sha256=None, builder_status=None,
                  deliverables=[], checked_files=[], verdict=None, defects=0, limitations=[])

    def finish(state: str, *reasons: str) -> dict:
        binding = "none"
        if links and (state in ("completed", "verified", "partial", "blocked", "review_pending") or result["verdict"]):
            binding = "content_bound" if all(links) else "partially_bound" if any(links) else "declared_only"
        return {**result, "state": state, "accepted": state in ("completed", "verified", "receipt_only"),
                "binding": binding, "reasons": list(reasons)}

    identity = ("mission_id", "round", "state_fingerprint")
    try:
        root = _resolved(expected_work_dir) if expected_work_dir is not None else None
        external = False
        try:
            brief, brief_hash = read_artifact("brief", brief_path)
        except EvidenceProblem as exc:
            if (exc.state != "missing" or not allow_receipt_only or expected_brief_sha256 is not None
                    or verdict_path.exists() or verdict_path.is_symlink()):
                raise
            brief = None
            result["limitations"].append("Receipt only: current mission, revision, required command coverage and review cannot be proven.")
        if brief is not None:
            if root is not None:
                external = _external_to_repo(brief_path, root)
                target = pathlib.Path(brief["work_dir"])
                if external and not target.is_absolute():
                    return finish("stale", "An external brief.work_dir must name the reviewed repo by absolute path.")
                if resolve_work_dir(brief_path, brief["work_dir"]) != root:
                    return finish("stale", "The resolved brief.work_dir does not match the reviewed repo.")
            result.update(mission_id=brief["mission_id"], outcome=brief["outcome"], brief_sha256=brief_hash,
                          round=brief.get("round"), state_fingerprint=brief.get("state_fingerprint"))
            if expected_brief_sha256 is not None and brief_hash != expected_brief_sha256:
                return finish("stale", "The brief changed during worker execution; run the current brief.")

        expected = {}
        if brief is not None:
            expected = {key: brief[key] for key in identity if key in brief}
            expected["brief_sha256"] = brief_hash
        receipt, receipt_hash = read_artifact("receipt", receipt_path, expected=expected)
        if root is not None:
            external |= _external_to_repo(receipt_path, root)
            if external and brief is not None and not pathlib.Path(brief["work_dir"]).is_absolute():
                return finish("stale", "An external receipt requires an absolute brief.work_dir for the reviewed repo.")
        if match_current_receipt and receipt_path.absolute() != current_path.absolute():
            try:
                _, current_hash = read_artifact("receipt", current_path, expected=expected)
            except EvidenceProblem as exc:
                if exc.state != "missing":
                    raise
            else:
                if current_hash != receipt_hash:
                    return finish("stale", f"The selected receipt differs from the current {current_path}.")
        if brief is None and (external or "brief_sha256" in receipt or receipt.get("file_hashes")):
            return finish("missing", "Provide the target repo's brief for the external or hash-linked receipt.")
        if brief is not None and "brief_sha256" not in receipt:
            if expected_brief_sha256 is not None or external or brief.get("required_files"):
                return finish("incomplete", "The receipt must record brief_sha256 of the approved brief bytes.")
            result["limitations"].append("Receipt has no brief_sha256; brief identity relies on declared fields.")
        if brief is not None:
            links.append("brief_sha256" in receipt)

        if brief is not None and receipt["status"] == "completed":
            executed = Counter(check["command"] for check in receipt["checks_executed"])
            missing = Counter(brief["acceptance_checks"]) - executed
            if missing:
                return finish("incomplete", f"Missing required acceptance commands: {list(missing.elements())!r}")
            required = brief.get("required_files", [])
            if required or receipt.get("file_hashes"):
                # A workspace scan must not follow a brief to an unrelated directory.
                local = _resolved(work_dir)
                file_root = root or (local.parent if local.name == ".work" else local)
                if resolve_work_dir(brief_path, brief["work_dir"]) != file_root:
                    return finish("stale", "Select the declared work_dir with --root to check external evidence.")
                _check_files(file_root, required, receipt, file_digest or _local_digest)
                result["checked_files"] = required

        result.update(mission_id=receipt["mission_id"], builder_status=receipt["status"], round=receipt["round"],
                      state_fingerprint=receipt.get("state_fingerprint"), receipt_sha256=receipt_hash,
                      deliverables=receipt["deliverables"])
        if receipt["status"] != "completed":
            return finish(receipt["status"], f"Builder reported {receipt['status']}; completion has not been established.")
        if brief is None:
            return finish("receipt_only")

        try:
            expected = {key: receipt.get(key) for key in identity}
            expected["receipt_sha256"] = receipt_hash
            verdict, _ = read_artifact("verdict", verdict_path, expected=expected)
        except EvidenceProblem as exc:
            if exc.state != "missing":
                raise
            if brief.get("review_required"):
                return finish("review_pending", "Provide a verdict for the completed receipt.")
            return finish("completed")

        links.append("receipt_sha256" in verdict)
        if root is not None and (external or _external_to_repo(verdict_path, root)):
            if not pathlib.Path(brief["work_dir"]).is_absolute():
                return finish("stale", "External review evidence requires an absolute brief.work_dir for the reviewed repo.")
            if not all(links):
                return finish("incomplete", "External review evidence requires both brief_sha256 and receipt_sha256.")
        if "receipt_sha256" not in verdict:
            if result["checked_files"]:
                return finish("incomplete", "Review of required files must identify the receipt by receipt_sha256.")
            result["limitations"].append("Verdict has no receipt_sha256; receipt identity relies on declared fields.")
        result.update(verdict=verdict["status"], defects=len(verdict["defects"]))
        if verdict["status"] != "PASS":
            return finish("failed", f"Review returned {verdict['status']}; address the current verdict.")
        return finish("verified")
    except EvidenceProblem as exc:
        return finish(exc.state, *exc.errors)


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

    s = sub.add_parser("status", help="Evaluate a mission evidence directory without running commands")
    s.add_argument("work_dir", type=pathlib.Path)
    s.add_argument("--root", type=pathlib.Path, help="Expected project root for evidence stored elsewhere")
    s.add_argument("--json", action="store_true")

    args = parser.parse_args(argv)
    if args.cmd == "status":
        result = evaluate_evidence(args.work_dir, expected_work_dir=args.root)
        if args.json:
            print(json.dumps(result, indent=2))
        else:
            files = ", ".join(result["checked_files"]) or "none (handoff records only)"
            print(result["state"], f"Binding: {result['binding']}", f"Files matched: {files}",
                  *result["reasons"], *result["limitations"], sep="\n")
        return 0 if result["accepted"] else 1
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
