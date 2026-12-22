#!/usr/bin/env python3
"""Independent outcome witness: completion is computed from bound evidence, never self-declared."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys
from typing import Any

_HERE = Path(__file__).resolve().parent
_VERIFIERS = _HERE.parent / "verifiers"
for _p in (str(_HERE), str(_VERIFIERS)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from decision_view import instant  # noqa: E402
from check_artifact import evaluate_evidence  # noqa: E402

TERMINAL_OVERRIDES = ("paused", "superseded")
VALID_RESULTS = ("met", "failed", "unknown")


def _now_utc(explicit: str | None = None) -> datetime:
    if explicit:
        return instant(explicit)
    return datetime.now(timezone.utc)


def _sha256_json(obj: Any) -> str:
    raw = json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def origin_digest(case: dict[str, Any]) -> str:
    """Stable digest of the original outcome, effective target, boundaries, and required checks/revisions."""
    default_target = str(case.get("target") or "").strip() or None
    return _sha256_json({
        "outcome": str(case.get("outcome") or "").strip(),
        "target": default_target,
        "boundary": list(case.get("boundary") or []),
        "checks": [
            {
                "id": c.get("id"),
                "probe": c.get("probe"),
                "target": str(c.get("target") or default_target or "").strip() or None,
                "revision": c.get("revision"),
                "required": bool(c.get("required", True)),
                "owner_question": c.get("owner_question"),
            }
            for c in (case.get("checks") or [])
            if isinstance(c, dict)
        ],
    })[:16]


def _normalize_observations(raw: Any) -> list[dict[str, Any]]:
    if raw is None:
        return []
    if isinstance(raw, dict):
        return [raw]
    if isinstance(raw, list):
        return [o for o in raw if isinstance(o, dict)]
    raise ValueError("observations must be an object or list of objects")


def _eval_single_check(
    check: dict[str, Any],
    default_target: str | None,
    observations: list[dict[str, Any]],
    now: datetime,
) -> dict[str, Any]:
    cid = str(check.get("id") or "").strip()
    if not cid:
        raise ValueError("Every check requires a non-empty 'id'")
    probe_name = str(check.get("probe") or cid).strip()
    target = check.get("target") or default_target
    expected_rev = check.get("revision")
    required = bool(check.get("required", True))
    is_owner = bool(check.get("owner_question"))

    matched = [
        o for o in observations
        if (o.get("check_id") == cid or o.get("probe") == probe_name)
    ]
    if not matched:
        state = "needs_owner" if is_owner else "open"
        return {
            "id": cid, "probe": probe_name, "required": required, "state": state,
            "reason": check.get("owner_question") if is_owner else "No observation recorded.",
            "observations": 0,
        }

    current_results: set[str] = set()
    stale_reasons: list[str] = []
    valid_obs: list[dict[str, Any]] = []

    for obs in matched:
        res = obs.get("result")
        if res not in VALID_RESULTS:
            return {
                "id": cid, "probe": probe_name, "required": required, "state": "unknown",
                "reason": f"Invalid observation result: {res!r}", "observations": len(matched),
            }
        try:
            obs_at = instant(obs["observed_at"])
        except (KeyError, ValueError) as exc:
            return {
                "id": cid, "probe": probe_name, "required": required, "state": "unknown",
                "reason": f"Invalid observed_at timestamp: {exc}", "observations": len(matched),
            }
        if obs_at > now:
            stale_reasons.append("observation timestamp is in the future")
            continue
        if obs.get("valid_until"):
            try:
                exp = instant(obs["valid_until"])
            except ValueError as exc:
                return {
                    "id": cid, "probe": probe_name, "required": required, "state": "unknown",
                    "reason": f"Invalid valid_until timestamp: {exc}", "observations": len(matched),
                }
            if now >= exp:
                stale_reasons.append(f"expired at {obs['valid_until']}")
                continue
        if target:
            obs_target = str(obs.get("target") or "").strip()
            if not obs_target:
                stale_reasons.append(f"observation missing required target ({target})")
                continue
            if obs_target != target:
                stale_reasons.append(f"target mismatch ({obs_target} != {target})")
                continue
        if expected_rev and obs.get("revision") != expected_rev:
            stale_reasons.append(f"revision mismatch ({obs.get('revision')} != {expected_rev})")
            continue
        neg = obs.get("negative_control")
        if isinstance(neg, dict) and neg.get("result") != "met":
            neg_state = "failed" if neg.get("result") == "failed" else "unknown"
            return {
                "id": cid, "probe": probe_name, "required": required, "state": neg_state,
                "reason": f"Negative control {neg_state}: {neg.get('finding', 'unspecified')}",
                "observations": len(matched),
            }
        valid_obs.append(obs)
        current_results.add(res)

    if not valid_obs:
        return {
            "id": cid, "probe": probe_name, "required": required, "state": "stale",
            "reason": "; ".join(stale_reasons) or "No current observation matches target/revision.",
            "observations": len(matched),
        }

    revs = {o.get("revision") for o in valid_obs if o.get("revision") is not None}
    if expected_rev is None and len(revs) > 1:
        return {
            "id": cid, "probe": probe_name, "required": required, "state": "stale",
            "reason": f"Mixed revisions without pinned revision: {sorted(revs)}",
            "observations": len(valid_obs),
        }

    if "met" in current_results and "failed" in current_results:
        return {
            "id": cid, "probe": probe_name, "required": required, "state": "conflict",
            "reason": "Current observations disagree (both met and failed).",
            "observations": len(valid_obs),
        }
    if "failed" in current_results:
        finding = next((o.get("finding", "") for o in valid_obs if o.get("result") == "failed"), "")
        return {
            "id": cid, "probe": probe_name, "required": required, "state": "failed",
            "reason": finding or "Probe reported failed.", "observations": len(valid_obs),
        }
    if "unknown" in current_results:
        finding = next((o.get("finding", "") for o in valid_obs if o.get("result") == "unknown"), "")
        return {
            "id": cid, "probe": probe_name, "required": required, "state": "unknown",
            "reason": finding or "Probe reported unknown.", "observations": len(valid_obs),
        }
    if is_owner and not any(o.get("revision") for o in valid_obs):
        return {
            "id": cid, "probe": probe_name, "required": required, "state": "needs_owner",
            "reason": "Owner decision requires recording the chosen option in revision.",
            "observations": len(valid_obs),
        }
    return {
        "id": cid, "probe": probe_name, "required": required, "state": "met",
        "reason": valid_obs[-1].get("finding", "Verified."), "observations": len(valid_obs),
        "revision": valid_obs[-1].get("revision"),
    }


def evaluate_witness(
    case: dict[str, Any],
    *,
    observations: list[dict[str, Any]] | None = None,
    now: datetime | None = None,
    base_dir: Path | None = None,
) -> dict[str, Any]:
    """Compute witness verdict from outcome contract, probe observations, and optional artifacts."""
    if not isinstance(case, dict) or not str(case.get("outcome") or "").strip():
        raise ValueError("Witness case requires a non-empty 'outcome'")
    now_dt = now or _now_utc()
    declared_origin = case.get("origin") if isinstance(case.get("origin"), dict) else {}
    computed_digest = origin_digest(case)
    origin_drift = bool(declared_origin.get("digest") and declared_origin["digest"] != computed_digest)

    override = str(case.get("status_override") or "").strip().lower()
    if override in TERMINAL_OVERRIDES:
        return {
            "version": 1, "outcome": case["outcome"], "state": override, "verified": False,
            "origin_digest": computed_digest, "origin_drift": origin_drift,
            "boundary": list(case.get("boundary") or []), "checks": [],
            "reasons": [case.get("override_reason") or f"Explicitly marked {override} by user."],
        }

    raw_checks = case.get("checks")
    if not isinstance(raw_checks, list) or not raw_checks:
        return {
            "version": 1, "outcome": case["outcome"], "state": "unknown", "verified": False,
            "origin_digest": computed_digest, "origin_drift": origin_drift,
            "boundary": list(case.get("boundary") or []), "checks": [],
            "reasons": ["No verification checks declared; completion cannot be established."],
        }

    all_obs = _normalize_observations(case.get("observations"))
    if observations:
        all_obs.extend(observations)

    default_target = case.get("target")
    evaluated = [_eval_single_check(c, default_target, all_obs, now_dt) for c in raw_checks]

    # Optional artifact binding check — strictly never accepts receipt_only as verified.
    artifact_report = None
    if case.get("artifact_dir"):
        adir = Path(case["artifact_dir"])
        if not adir.is_absolute() and base_dir is not None:
            adir = (base_dir / adir).resolve()
        root_dir = Path(case["artifact_root"]) if case.get("artifact_root") else None
        if root_dir and not root_dir.is_absolute() and base_dir is not None:
            root_dir = (base_dir / root_dir).resolve()
        artifact_report = evaluate_evidence(adir, expected_work_dir=root_dir, allow_receipt_only=False)
        art_state = "met" if artifact_report["state"] in ("verified", "completed") else (
            "stale" if artifact_report["state"] == "stale" else
            "open" if artifact_report["state"] in ("missing", "review_pending", "incomplete") else "failed"
        )
        if artifact_report["state"] == "receipt_only":
            art_state = "open"
        evaluated.append({
            "id": "__artifact_handoff__", "probe": "check_artifact", "required": True,
            "state": art_state,
            "reason": "; ".join(artifact_report.get("reasons") or []) or f"Artifact state: {artifact_report['state']}",
            "observations": 1,
        })

    req_states = [c["state"] for c in evaluated if c["required"]]
    reasons: list[str] = []
    if origin_drift:
        reasons.append("Outcome contract changed relative to recorded origin.digest; confirm authorized scope change.")

    if not req_states:
        overall = "open"
        reasons.append("No required verification checks declared; at least one satisfied required check is needed.")
    elif "conflict" in req_states:
        overall = "conflict"
    elif "failed" in req_states:
        overall = "failed"
    elif "stale" in req_states:
        overall = "stale"
    elif "unknown" in req_states:
        overall = "unknown"
    elif "needs_owner" in req_states:
        overall = "needs_owner"
    elif "open" in req_states:
        overall = "open"
    elif origin_drift:
        overall = "stale"
    else:
        overall = "verified"

    for c in evaluated:
        if c["required"] and c["state"] != "met":
            reasons.append(f"[{c['state']}] {c['id']}: {c['reason']}")

    return {
        "version": 1,
        "outcome": case["outcome"],
        "state": overall,
        "verified": overall == "verified",
        "origin_digest": computed_digest,
        "origin_drift": origin_drift,
        "boundary": list(case.get("boundary") or []),
        "checks": evaluated,
        "artifact": artifact_report,
        "reasons": reasons,
    }


def _load_obs_files(paths: list[Path]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for p in paths:
        data = json.loads(p.read_text(encoding="utf-8-sig"))
        out.extend(_normalize_observations(data))
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Evaluate an independent outcome witness.")
    parser.add_argument("--case", type=Path, required=True, help="Path to witness case JSON")
    parser.add_argument("--obs", type=Path, action="append", default=[], help="Observation JSON file(s)")
    parser.add_argument("--now", default=None, help="Explicit UTC ISO-8601 clock override")
    parser.add_argument("--stamp-origin", action="store_true", help="Print computed origin digest only")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    case = json.loads(args.case.read_text(encoding="utf-8-sig"))
    if args.stamp_origin:
        print(origin_digest(case))
        return 0

    obs = _load_obs_files(args.obs)
    report = evaluate_witness(case, observations=obs, now=_now_utc(args.now), base_dir=args.case.resolve().parent)
    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        print(f"WITNESS: {report['state'].upper()} | {report['outcome']}")
        for c in report["checks"]:
            tag = "req" if c["required"] else "opt"
            print(f"  - [{c['state']:11s}] ({tag}) {c['id']}: {c['reason']}")
        for r in report["reasons"]:
            print(f"  ! {r}")
    return 0 if report["verified"] else 1


if __name__ == "__main__":
    sys.exit(main())
