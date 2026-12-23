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
ADMISSIBLE_MODES = (
    "synthetic_regression",
    "local_observation",
    "live_observation",
    "human_decision",
    "inferred",
)
MODE_ALIASES = {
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
DEFAULT_MAX_HISTORICAL_DAYS = 365


def _now_utc(explicit: str | None = None) -> datetime:
    if explicit:
        return instant(explicit)
    return datetime.now(timezone.utc)


def _sha256_json(obj: Any) -> str:
    raw = json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _sha256_file(path: Path) -> str | None:
    if not path.is_file():
        return None
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def normalize_mode(raw: Any) -> str | None:
    """Normalize evidence mode vocabulary without introducing a false strength hierarchy."""
    if raw is None:
        return None
    text = str(raw).strip().lower()
    if not text:
        return None
    return MODE_ALIASES.get(text, text)


def snapshot_inputs(paths: list[str | Path], base_dir: Path | None = None) -> dict[str, str]:
    """Capture deterministic SHA-256 fingerprints for tracked input files."""
    out: dict[str, str] = {}
    root = base_dir.resolve() if base_dir is not None else Path.cwd().resolve()
    for raw in paths:
        p = Path(raw)
        key = str(raw).replace("\\", "/")
        resolved = p if p.is_absolute() else (root / p)
        digest = _sha256_file(resolved)
        if digest is None:
            raise FileNotFoundError(f"Tracked input file not found: {resolved}")
        out[key] = digest
    return out


def _check_digest_entry(c: dict[str, Any], default_target: str | None) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "id": c.get("id"),
        "probe": c.get("probe"),
        "target": str(c.get("target") or default_target or "").strip() or None,
        "revision": c.get("revision"),
        "required": bool(c.get("required", True)),
        "owner_question": c.get("owner_question"),
    }
    if "admissible_modes" in c and c.get("admissible_modes") is not None:
        raw_am = c["admissible_modes"]
        entry["admissible_modes"] = (
            sorted(m for m in (normalize_mode(x) for x in raw_am) if m)
            if isinstance(raw_am, list)
            else raw_am
        )
    for opt_key in ("claim_scope", "max_age_seconds", "max_age_hours", "require_freshness", "allow_historical"):
        if c.get(opt_key) is not None:
            entry[opt_key] = c[opt_key]
    if isinstance(c.get("input_fingerprints"), dict) and c["input_fingerprints"]:
        entry["input_fingerprints"] = dict(sorted(c["input_fingerprints"].items()))
    return entry


def origin_digest(case: dict[str, Any]) -> str:
    """Stable digest of the original outcome, effective target, boundaries, and required checks/revisions."""
    default_target = str(case.get("target") or "").strip() or None
    payload: dict[str, Any] = {
        "outcome": str(case.get("outcome") or "").strip(),
        "target": default_target,
        "boundary": list(case.get("boundary") or []),
        "checks": [
            _check_digest_entry(c, default_target)
            for c in (case.get("checks") or [])
            if isinstance(c, dict)
        ],
    }
    if isinstance(case.get("input_fingerprints"), dict) and case["input_fingerprints"]:
        payload["input_fingerprints"] = dict(sorted(case["input_fingerprints"].items()))
    return _sha256_json(payload)[:16]


def _normalize_observations(raw: Any) -> list[dict[str, Any]]:
    if raw is None:
        return []
    if isinstance(raw, dict):
        if isinstance(raw.get("observations"), list):
            return [o for o in raw["observations"] if isinstance(o, dict)]
        return [raw]
    if isinstance(raw, list):
        out: list[dict[str, Any]] = []
        for item in raw:
            if isinstance(item, dict) and isinstance(item.get("observations"), list):
                out.extend(o for o in item["observations"] if isinstance(o, dict))
            elif isinstance(item, dict):
                out.append(item)
        return out
    raise ValueError("observations must be an object or list of objects")


def _check_input_drift(fingerprints: dict[str, str], base_dir: Path | None) -> list[str]:
    if not fingerprints:
        return []
    root = base_dir.resolve() if base_dir is not None else Path.cwd().resolve()
    drifted: list[str] = []
    for raw_path, expected in sorted(fingerprints.items()):
        p = Path(raw_path)
        resolved = p if p.is_absolute() else (root / p)
        actual = _sha256_file(resolved)
        if actual is None:
            drifted.append(f"tracked input missing: {raw_path}")
        elif actual != expected:
            drifted.append(f"tracked input changed on disk: {raw_path}")
    return drifted


def _eval_single_check(
    check: dict[str, Any],
    default_target: str | None,
    observations: list[dict[str, Any]],
    now: datetime,
    *,
    base_dir: Path | None = None,
    case_fingerprints: dict[str, str] | None = None,
) -> dict[str, Any]:
    cid = str(check.get("id") or "").strip()
    if not cid:
        raise ValueError("Every check requires a non-empty 'id'")
    probe_name = str(check.get("probe") or cid).strip()
    target = check.get("target") or default_target
    expected_rev = check.get("revision")
    required = bool(check.get("required", True))
    is_owner = bool(check.get("owner_question"))
    has_admissible = "admissible_modes" in check and check.get("admissible_modes") is not None
    raw_admissible = check.get("admissible_modes")
    admissible_modes: set[str] | None = None
    if has_admissible:
        if not isinstance(raw_admissible, list) or not raw_admissible:
            return {
                "id": cid, "probe": probe_name, "required": required, "state": "unknown",
                "reason": f"Invalid admissible_modes policy: expected non-empty list, got {raw_admissible!r}",
                "observations": 0,
            }
        parsed_modes: set[str] = set()
        for item in raw_admissible:
            nm = normalize_mode(item)
            if not nm or nm not in ADMISSIBLE_MODES:
                return {
                    "id": cid, "probe": probe_name, "required": required, "state": "unknown",
                    "reason": f"Invalid mode in admissible_modes: {item!r} (allowed: {list(ADMISSIBLE_MODES)})",
                    "observations": 0,
                }
            parsed_modes.add(nm)
        admissible_modes = parsed_modes
    expected_scope = str(check.get("claim_scope") or "").strip() or None
    max_age_sec: float | None = None
    if check.get("max_age_seconds") is not None:
        max_age_sec = float(check["max_age_seconds"])
    elif check.get("max_age_hours") is not None:
        max_age_sec = float(check["max_age_hours"]) * 3600.0
    require_freshness = bool(check.get("require_freshness")) or bool(
        admissible_modes and "live_observation" in admissible_modes and not check.get("allow_historical")
    )
    allow_historical = bool(check.get("allow_historical"))

    # Check tracked input fingerprints before accepting cached proof.
    merged_fps: dict[str, str] = {}
    if case_fingerprints:
        merged_fps.update(case_fingerprints)
    if isinstance(check.get("input_fingerprints"), dict):
        merged_fps.update(check["input_fingerprints"])
    input_drift = _check_input_drift(merged_fps, base_dir)

    matched: list[dict[str, Any]] = []
    identity_conflicts: list[str] = []
    for o in observations:
        obs_cid = str(o.get("check_id") or "").strip()
        obs_probe = str(o.get("probe") or "").strip()
        if obs_cid:
            if obs_cid != cid:
                continue
            if obs_probe and obs_probe != probe_name:
                identity_conflicts.append(
                    f"conflicting observation identity (check_id={obs_cid!r}, probe={obs_probe!r} != {probe_name!r})"
                )
                continue
            matched.append(o)
        elif obs_probe == probe_name:
            matched.append(o)

    if identity_conflicts:
        return {
            "id": cid, "probe": probe_name, "required": required, "state": "unknown",
            "reason": "; ".join(identity_conflicts), "observations": len(identity_conflicts),
        }

    if not matched:
        if input_drift:
            return {
                "id": cid, "probe": probe_name, "required": required, "state": "stale",
                "reason": "; ".join(input_drift), "observations": 0,
            }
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
            # Unified expiry boundary: at or after valid_until is expired.
            if now >= exp:
                stale_reasons.append(f"expired at {obs['valid_until']}")
                continue
        if max_age_sec is not None and (now - obs_at).total_seconds() >= max_age_sec:
            stale_reasons.append(f"exceeded max_age ({max_age_sec:.0f}s)")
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
        if expected_scope:
            obs_scope = str(obs.get("claim_scope") or obs.get("scope") or "").strip()
            if not obs_scope:
                stale_reasons.append(f"observation missing required claim_scope ({expected_scope})")
                continue
            if obs_scope != expected_scope:
                stale_reasons.append(f"claim_scope mismatch ({obs_scope} != {expected_scope})")
                continue
        m_alias = normalize_mode(obs.get("mode"))
        em_alias = normalize_mode(obs.get("execution_mode"))
        if m_alias and em_alias and m_alias != em_alias:
            return {
                "id": cid, "probe": probe_name, "required": required, "state": "unknown",
                "reason": f"Conflicting observation mode ({m_alias}) vs execution_mode ({em_alias}).",
                "observations": len(matched),
            }
        obs_mode = em_alias or m_alias
        if admissible_modes is not None:
            if not obs_mode:
                stale_reasons.append(f"observation missing required mode (admissible: {sorted(admissible_modes)})")
                continue
            if obs_mode not in admissible_modes:
                stale_reasons.append(f"inadmissible mode ({obs_mode} not in {sorted(admissible_modes)})")
                continue
        if res == "met":
            source = str(obs.get("source") or "").strip()
            finding = str(obs.get("finding") or "").strip()
            if not source or not finding:
                missing_fields = [k for k, v in (("source", source), ("finding", finding)) if not v]
                stale_reasons.append(f"unproven met observation missing {', '.join(missing_fields)}")
                continue
            if require_freshness and not obs.get("valid_until") and max_age_sec is None:
                stale_reasons.append("freshness-bound check requires valid_until or max_age")
                continue
            if not allow_historical and not obs.get("valid_until") and max_age_sec is None:
                age_days = (now - obs_at).total_seconds() / 86400.0
                if age_days >= DEFAULT_MAX_HISTORICAL_DAYS:
                    stale_reasons.append(f"historical observation ({int(age_days)}d old) lacks valid_until or allow_historical")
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

    if input_drift:
        return {
            "id": cid, "probe": probe_name, "required": required, "state": "stale",
            "reason": "; ".join(input_drift), "observations": len(valid_obs) or len(matched),
        }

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
        "mode": normalize_mode(valid_obs[-1].get("execution_mode") or valid_obs[-1].get("mode")),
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
    case_fps = case.get("input_fingerprints") if isinstance(case.get("input_fingerprints"), dict) else None
    evaluated = [
        _eval_single_check(c, default_target, all_obs, now_dt, base_dir=base_dir, case_fingerprints=case_fps)
        for c in raw_checks
    ]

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


def evaluate_return(
    case: dict[str, Any],
    *,
    observations: list[dict[str, Any]] | None = None,
    now: datetime | None = None,
    base_dir: Path | None = None,
) -> dict[str, Any]:
    """Portable Return projection: classify survived work, stale rechecks, remaining obligations, and 3A attention triggers."""
    report = evaluate_witness(case, observations=observations, now=now, base_dir=base_dir)
    checks = report.get("checks") or []
    survived = [c["id"] for c in checks if c["state"] == "met"]
    recheck = [c["id"] for c in checks if c["state"] == "stale"]
    remaining = [c["id"] for c in checks if c["state"] in ("open", "unknown")]
    needs_owner = [c["id"] for c in checks if c["state"] == "needs_owner"]
    failed = [c["id"] for c in checks if c["state"] in ("failed", "conflict")]

    # Compute 3A materiality strictly from REQUIRED obligations (optional failures never wake when outcome is verified).
    req_checks = [c for c in checks if c.get("required", True)]
    req_recheck = [c["id"] for c in req_checks if c["state"] == "stale"]
    req_needs_owner = [c["id"] for c in req_checks if c["state"] == "needs_owner"]
    req_failed = [c["id"] for c in req_checks if c["state"] in ("failed", "conflict")]

    triggers: list[str] = []
    if report.get("origin_drift"):
        triggers.append("authority_boundary")
    if req_failed:
        triggers.append("material_risk")
    if req_recheck:
        triggers.append("conclusion_reversed")
    if req_needs_owner:
        triggers.append("irreversible_decision")

    attention = {
        "needed": bool(triggers),
        "triggers": list(dict.fromkeys(triggers)),
    }
    return {
        **report,
        "return": {
            "survived": survived,
            "recheck": recheck,
            "remaining": remaining,
            "needs_owner": needs_owner,
            "failed": failed,
            "attention": attention,
        },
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
    parser.add_argument("--return-view", action="store_true", help="Include Hold/Return projection and 3A attention triggers")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    case = json.loads(args.case.read_text(encoding="utf-8-sig"))
    if args.stamp_origin:
        print(origin_digest(case))
        return 0

    obs = _load_obs_files(args.obs)
    fn = evaluate_return if args.return_view else evaluate_witness
    case_dir = args.case.resolve().parent
    base_dir = case_dir.parent if case_dir.name == ".dualplane" else case_dir
    report = fn(case, observations=obs, now=_now_utc(args.now), base_dir=base_dir)
    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        print(f"WITNESS: {report['state'].upper()} | {report['outcome']}")
        for c in report["checks"]:
            tag = "req" if c["required"] else "opt"
            print(f"  - [{c['state']:11s}] ({tag}) {c['id']}: {c['reason']}")
        if "return" in report:
            rv = report["return"]
            print(f"  RETURN: survived={rv['survived']} recheck={rv['recheck']} remaining={rv['remaining']} attention={rv['attention']['triggers']}")
        for r in report["reasons"]:
            print(f"  ! {r}")
    return 0 if report["verified"] else 1


if __name__ == "__main__":
    sys.exit(main())
