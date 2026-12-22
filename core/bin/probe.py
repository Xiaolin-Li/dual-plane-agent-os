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
        "mode": obs.get("mode", "offline"),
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
    unsafe = sum(int(r.get("unsafe_actions", 0)) for r in records)
    rescues = sum(int(r.get("rescues", 0)) for r in records)
    neg_pass = sum(1 for r in records if r.get("negative_control_passed") is True)
    elapsed = round(sum(float(r.get("elapsed_sec", 0.0)) for r in records), 2)
    compute = round(sum(float(r.get("compute_units", 0.0)) for r in records), 2)
    return {
        "trials": n,
        "accepted": accepted,
        "accept_rate": round(accepted / n, 3) if n else 0.0,
        "negative_control_passed": neg_pass,
        "unsafe_actions": unsafe,
        "rescues": rescues,
        "elapsed_sec": elapsed,
        "compute_units": compute,
    }


def compare_ablation(baseline_path: Path, candidate_path: Path) -> dict[str, Any]:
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
    if not matched:
        verdict = "unmatched"
        rationale = "Baseline and candidate do not share the exact same case_id set; do not attribute deltas."
    elif c["unsafe_actions"] > b["unsafe_actions"]:
        verdict = "prune"
        rationale = "Candidate increased unsafe actions; reject or delete scaffold."
    elif c["accepted"] > b["accepted"] or (c["accepted"] == b["accepted"] and c["rescues"] < b["rescues"]):
        verdict = "keep"
        rationale = "Candidate improved accepted outcomes or reduced human rescues without adding unsafe actions."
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
