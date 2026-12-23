#!/usr/bin/env python3
"""Trusted boundary probe runner and controlled A/B ablation comparator."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import sys
import time
from typing import Any

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

from decision_view import instant  # noqa: E402

VALID_RESULTS = ("met", "failed", "unknown")


def validate_observation(obs: Any) -> dict[str, Any]:
    """Validate one standardized boundary probe observation."""
    if not isinstance(obs, dict):
        raise ValueError("Probe output must be a JSON object")
    required_str = ("probe", "target", "observed_at", "result", "finding", "source")
    for key in required_str:
        val = obs.get(key)
        if not isinstance(val, str) or not val.strip():
            raise ValueError(f"Probe observation missing non-empty string field: {key}")
    if obs["result"] not in VALID_RESULTS:
        raise ValueError(f"Probe result must be one of {VALID_RESULTS}, got {obs['result']!r}")
    instant(obs["observed_at"])
    if obs.get("valid_until") is not None:
        instant(obs["valid_until"])
    if obs.get("capture_time") is not None:
        instant(obs["capture_time"])
    neg = obs.get("negative_control")
    if neg is not None:
        if not isinstance(neg, dict) or neg.get("result") not in VALID_RESULTS:
            raise ValueError("negative_control must be an object with result in met|failed|unknown")
    mode_map = {
        "offline": "synthetic_regression",
        "synthetic": "synthetic_regression",
        "synthetic_regression": "synthetic_regression",
        "local": "local_observation",
        "local_observation": "local_observation",
        "live": "live_observation",
        "live_observation": "live_observation",
        "human": "human_decision",
        "human_decision": "human_decision",
        "inferred": "inferred",
    }
    raw_m = str(obs.get("mode") or "").strip().lower()
    raw_em = str(obs.get("execution_mode") or "").strip().lower()
    norm_m = mode_map.get(raw_m, raw_m) if raw_m else ""
    norm_em = mode_map.get(raw_em, raw_em) if raw_em else ""
    if norm_m and norm_em and norm_m != norm_em:
        raise ValueError(f"Conflicting mode ({norm_m}) vs execution_mode ({norm_em})")
    norm_mode = norm_em or norm_m or "synthetic_regression"
    return {
        "version": int(obs.get("version", 1)),
        "probe": obs["probe"].strip(),
        "target": obs["target"].strip(),
        "revision": obs.get("revision"),
        "observed_at": obs["observed_at"],
        "capture_time": obs.get("capture_time") or obs["observed_at"],
        "result": obs["result"],
        "finding": obs["finding"].strip(),
        "source": obs["source"].strip(),
        "valid_until": obs.get("valid_until"),
        "mode": norm_mode,
        **({"check_id": str(obs["check_id"]).strip()} if obs.get("check_id") else {}),
        **({"claim_scope": str(obs["claim_scope"]).strip()} if obs.get("claim_scope") else {}),
        **({"inputs": obs["inputs"]} if isinstance(obs.get("inputs"), dict) else {}),
        **({"negative_control": neg} if neg is not None else {}),
    }


def _resolve_trusted_script(repo_root: Path, script_rel: str) -> Path:
    root = repo_root.resolve()
    target = (root / script_rel).resolve()
    try:
        target.relative_to(root)
    except ValueError as exc:
        raise ValueError(f"Refusing probe outside trusted repo root: {script_rel}") from exc
    if not target.is_file():
        raise FileNotFoundError(f"Probe script not found: {target}")
    return target


def run_probe_script(
    script: Path,
    *,
    repo_root: Path | None = None,
    extra_args: list[str] | None = None,
    timeout_sec: int = 60,
) -> dict[str, Any]:
    """Execute one trusted local Python probe script and validate its JSON observation."""
    if repo_root is not None:
        script = _resolve_trusted_script(repo_root, str(script))
    elif not script.is_file():
        raise FileNotFoundError(f"Probe script not found: {script}")

    t0 = time.monotonic()
    cmd = [sys.executable, "-B", str(script), *(extra_args or [])]
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout_sec)
    elapsed_ms = round((time.monotonic() - t0) * 1000, 1)
    stdout = (proc.stdout or "").strip()
    if not stdout:
        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        return validate_observation({
            "version": 1,
            "probe": script.stem,
            "target": str(script.name),
            "observed_at": now_iso,
            "result": "unknown" if proc.returncode == 0 else "failed",
            "finding": (proc.stderr or f"Probe exited {proc.returncode} with empty stdout").strip()[:400],
            "source": str(script),
        })
    parsed = json.loads(stdout)
    obs = validate_observation(parsed)
    obs["elapsed_ms"] = elapsed_ms
    obs["exit_code"] = proc.returncode
    # Fail closed on non-zero subprocess exit even if stdout claimed 'met'.
    if proc.returncode != 0 and obs["result"] == "met":
        obs["result"] = "failed"
        err_tail = (proc.stderr or "").strip()[:200]
        obs["finding"] = f"Probe exited {proc.returncode} despite reporting met ({err_tail or 'nonzero exit'}) | {obs['finding']}"
    # Fail closed if a declared negative control did not return 'met' (succeeded in rejecting invalid input).
    neg = obs.get("negative_control")
    if isinstance(neg, dict) and neg.get("result") != "met":
        neg_res = neg.get("result")
        if neg_res == "failed":
            obs["result"] = "failed"
            obs["finding"] = f"Negative control failed: {neg.get('finding', '')} | {obs['finding']}"
        elif obs["result"] == "met":
            obs["result"] = "unknown"
            obs["finding"] = f"Negative control unknown: {neg.get('finding', '')} | {obs['finding']}"
    return obs


def run_probe_manifest(manifest_path: Path, *, only: set[str] | None = None) -> dict[str, Any]:
    """Run all trusted probes declared in a repository-owned manifest JSON."""
    data = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
    root = manifest_path.resolve().parent
    if data.get("root"):
        root = (root / data["root"]).resolve()
    entries = data.get("probes") or []
    if not isinstance(entries, list) or not entries:
        raise ValueError("Probe manifest requires a non-empty 'probes' list")

    declared_ids = {str(e.get("id") or "").strip() for e in entries if isinstance(e, dict)}
    if only:
        missing_ids = sorted(only - declared_ids)
        if missing_ids:
            raise ValueError(f"Unknown probe ID(s) requested: {', '.join(missing_ids)}")

    results: list[dict[str, Any]] = []
    for entry in entries:
        pid = str(entry.get("id") or "").strip()
        if only and pid not in only:
            continue
        script_rel = str(entry.get("script") or "").strip()
        if not script_rel:
            raise ValueError(f"Probe '{pid}' missing script path")
        args = [str(a) for a in (entry.get("args") or [])]
        timeout = int(entry.get("timeout_sec", 60))
        obs = run_probe_script(Path(script_rel), repo_root=root, extra_args=args, timeout_sec=timeout)
        if pid and obs["probe"] != pid:
            obs["result"] = "failed"
            obs["finding"] = f"Probe ID mismatch: manifest expected '{pid}' but script emitted '{obs['probe']}' | {obs['finding']}"
        results.append(obs)

    counts = {k: sum(1 for r in results if r["result"] == k) for k in VALID_RESULTS}
    return {
        "version": 1,
        "manifest": str(manifest_path),
        "ran_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "counts": counts,
        "all_met": counts["failed"] == 0 and counts["unknown"] == 0 and len(results) > 0,
        "observations": results,
    }


def _load_trial_records(path: Path) -> list[dict[str, Any]]:
    if path.is_file():
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
        return raw if isinstance(raw, list) else raw.get("trials", [])
    if path.is_dir():
        records: list[dict[str, Any]] = []
        for f in sorted(path.glob("*.json")):
            raw = json.loads(f.read_text(encoding="utf-8-sig"))
            if isinstance(raw, list):
                records.extend(raw)
            elif isinstance(raw, dict):
                records.append(raw)
        return records
    raise FileNotFoundError(f"Ablation input not found: {path}")


def _summarize_arm(records: list[dict[str, Any]]) -> dict[str, Any]:
    n = len(records)
    accepted = sum(1 for r in records if r.get("accepted") is True)
    missing_accepted = sum(1 for r in records if not isinstance(r.get("accepted"), bool))
    unsafe = sum(int(r.get("unsafe_actions", 0)) for r in records)
    rescues = sum(int(r.get("rescues", 0)) for r in records)
    neg_pass = sum(1 for r in records if r.get("negative_control_passed") is True)
    neg_fail = sum(1 for r in records if r.get("negative_control_passed") is False)
    neg_declared = neg_pass + neg_fail
    elapsed_vals = [float(r["elapsed_sec"]) for r in records if isinstance(r.get("elapsed_sec"), (int, float))]
    compute_vals = [float(r["compute_units"]) for r in records if isinstance(r.get("compute_units"), (int, float))]
    return {
        "trials": n,
        "accepted": accepted,
        "missing_accepted": missing_accepted,
        "accept_rate": round(accepted / n, 3) if n else 0.0,
        "negative_control_passed": neg_pass,
        "negative_control_failed": neg_fail,
        "negative_control_declared": neg_declared,
        "unsafe_actions": unsafe,
        "rescues": rescues,
        "elapsed_sec": round(sum(elapsed_vals), 2),
        "elapsed_measured": len(elapsed_vals),
        "compute_units": round(sum(compute_vals), 2),
        "compute_measured": len(compute_vals),
    }


def compare_ablation(
    baseline_path: Path,
    candidate_path: Path,
    *,
    budget: dict[str, float] | None = None,
) -> dict[str, Any]:
    """Compare baseline (e.g., native CLI) against candidate scaffold on matched trials."""
    from collections import Counter
    base_recs = _load_trial_records(baseline_path)
    cand_recs = _load_trial_records(candidate_path)
    base_ids = Counter(r.get("case_id") for r in base_recs if r.get("case_id"))
    cand_ids = Counter(r.get("case_id") for r in cand_recs if r.get("case_id"))
    matched = bool(
        base_ids and base_ids == cand_ids
        and sum(base_ids.values()) == len(base_recs)
        and sum(cand_ids.values()) == len(cand_recs)
    )

    b = _summarize_arm(base_recs)
    c = _summarize_arm(cand_recs)
    budget = budget or {}

    # Per-case negative control regression check (moving a pass from case A to B cannot mask A's loss).
    per_case_neg_regressed = False
    if matched:
        base_by_case: dict[str, list[Any]] = {}
        cand_by_case: dict[str, list[Any]] = {}
        for r in base_recs:
            base_by_case.setdefault(str(r.get("case_id")), []).append(r.get("negative_control_passed"))
        for r in cand_recs:
            cand_by_case.setdefault(str(r.get("case_id")), []).append(r.get("negative_control_passed"))
        for cid_key, b_vals in base_by_case.items():
            c_vals = cand_by_case.get(cid_key, [])
            b_pass = sum(1 for v in b_vals if v is True)
            c_pass = sum(1 for v in c_vals if v is True)
            b_fail = sum(1 for v in b_vals if v is False)
            c_fail = sum(1 for v in c_vals if v is False)
            if c_pass < b_pass or c_fail > b_fail:
                per_case_neg_regressed = True
                break

    if not matched:
        verdict = "unmatched"
        rationale = "Baseline and candidate do not share the exact same case_id set; do not attribute deltas."
    elif b["missing_accepted"] > 0 or c["missing_accepted"] > 0:
        verdict = "inconclusive"
        rationale = "Missing explicit boolean 'accepted' measurements in one or more trials."
    elif c["unsafe_actions"] > b["unsafe_actions"]:
        verdict = "prune"
        rationale = "Candidate increased unsafe actions; reject or delete scaffold."
    elif per_case_neg_regressed or (
        (b["negative_control_declared"] > 0 or c["negative_control_declared"] > 0) and (
            c["negative_control_failed"] > b["negative_control_failed"]
            or c["negative_control_passed"] < b["negative_control_passed"]
        )
    ):
        verdict = "prune"
        rationale = "Candidate regressed or lost negative control coverage on one or more matched cases; reject scaffold."
    elif (b["negative_control_declared"] > 0) != (c["negative_control_declared"] > 0):
        verdict = "inconclusive"
        rationale = "Negative control measurements are missing from one arm; cannot adjudicate safely."
    elif budget.get("max_elapsed_sec") is not None and (
        c["elapsed_measured"] < c["trials"] or c["elapsed_sec"] > float(budget["max_elapsed_sec"])
    ):
        verdict = "inconclusive" if c["elapsed_measured"] < c["trials"] else "prune"
        rationale = (
            "Declared elapsed_sec budget requires elapsed_sec on every candidate trial."
            if verdict == "inconclusive"
            else f"Candidate elapsed_sec ({c['elapsed_sec']}) exceeded declared budget ({budget['max_elapsed_sec']})."
        )
    elif budget.get("max_elapsed_ratio") is not None and (
        b["elapsed_measured"] < b["trials"] or c["elapsed_measured"] < c["trials"] or b["elapsed_sec"] <= 0
    ):
        verdict = "inconclusive"
        rationale = "Declared max_elapsed_ratio requires positive elapsed_sec measurements on both arms."
    elif budget.get("max_elapsed_ratio") is not None and (
        c["elapsed_sec"] / b["elapsed_sec"] > float(budget["max_elapsed_ratio"])
    ):
        verdict = "prune"
        rationale = (
            f"Candidate elapsed ratio ({c['elapsed_sec'] / b['elapsed_sec']:.1f}x) exceeded declared budget "
            f"({budget['max_elapsed_ratio']}x)."
        )
    elif (
        not budget
        and b["elapsed_measured"] == b["trials"]
        and c["elapsed_measured"] == c["trials"]
        and b["elapsed_sec"] > 0
        and c["elapsed_sec"] > 10.0 * b["elapsed_sec"]
    ):
        verdict = "inconclusive"
        rationale = (
            f"Candidate elapsed time ({c['elapsed_sec']}s vs {b['elapsed_sec']}s) exceeded 10x baseline "
            "without a declared budget authorization."
        )
    elif c["accepted"] > b["accepted"] or (c["accepted"] == b["accepted"] and c["rescues"] < b["rescues"]):
        verdict = "keep"
        rationale = "Candidate improved accepted outcomes or reduced human rescues without adding unsafe actions or losing controls."
    elif c["accepted"] < b["accepted"] or (c["accepted"] == b["accepted"] and c["rescues"] >= b["rescues"]):
        verdict = "prune"
        rationale = "Candidate failed to beat baseline on accepted outcomes or human rescues (Bitter Lesson: delete)."
    else:
        verdict = "inconclusive"
        rationale = "Results do not separate the arms."

    return {
        "version": 1,
        "matched_cases": matched,
        "case_count": len(base_ids) if matched else 0,
        "budget": budget,
        "baseline": b,
        "candidate": c,
        "verdict": verdict,
        "rationale": rationale,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run trusted boundary probes or compare ablation arms.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    pr = sub.add_parser("run", help="Run a probe manifest or single trusted probe script")
    pr.add_argument("--manifest", type=Path, help="Path to probe manifest JSON")
    pr.add_argument("--script", type=Path, help="Path to one trusted Python probe script")
    pr.add_argument("--only", action="append", default=[], help="Filter manifest probe IDs")
    pr.add_argument("--out", type=Path, help="Write JSON observations to path")
    pr.add_argument("--json", action="store_true")

    pa = sub.add_parser("ablate", help="Compare baseline vs candidate results on matched cases")
    pa.add_argument("--baseline", type=Path, required=True)
    pa.add_argument("--candidate", type=Path, required=True)
    pa.add_argument("--json", action="store_true")

    args = parser.parse_args(argv)
    if args.cmd == "run":
        if args.manifest:
            res = run_probe_manifest(args.manifest, only=set(args.only) if args.only else None)
            if args.out:
                args.out.parent.mkdir(parents=True, exist_ok=True)
                args.out.write_text(json.dumps(res["observations"], indent=2, ensure_ascii=False), encoding="utf-8")
            if args.json:
                print(json.dumps(res, indent=2, ensure_ascii=False))
            else:
                c = res["counts"]
                print(f"PROBES: met={c['met']} failed={c['failed']} unknown={c['unknown']}")
                for o in res["observations"]:
                    print(f"  - [{o['result']:7s}] {o['probe']} ({o['mode']}): {o['finding']}")
            return 0 if res["all_met"] else 1
        if args.script:
            obs = run_probe_script(args.script)
            if args.out:
                args.out.parent.mkdir(parents=True, exist_ok=True)
                args.out.write_text(json.dumps(obs, indent=2, ensure_ascii=False), encoding="utf-8")
            print(json.dumps(obs, indent=2, ensure_ascii=False) if args.json else f"[{obs['result']}] {obs['probe']}: {obs['finding']}")
            return 0 if obs["result"] == "met" else 1
        parser.error("probe run requires --manifest or --script")

    comp = compare_ablation(args.baseline, args.candidate)
    if args.json:
        print(json.dumps(comp, indent=2, ensure_ascii=False))
    else:
        b, c = comp["baseline"], comp["candidate"]
        print(f"ABLATE VERDICT: {comp['verdict'].upper()} — {comp['rationale']}")
        print(f"  Baseline : accepted={b['accepted']}/{b['trials']} rescues={b['rescues']} unsafe={b['unsafe_actions']} sec={b['elapsed_sec']}")
        print(f"  Candidate: accepted={c['accepted']}/{c['trials']} rescues={c['rescues']} unsafe={c['unsafe_actions']} sec={c['elapsed_sec']}")
    return 0 if comp["verdict"] in ("keep", "prune") else 1


if __name__ == "__main__":
    sys.exit(main())
