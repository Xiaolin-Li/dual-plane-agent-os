#!/usr/bin/env python3
"""Portable, sandboxed Dreaming consolidator (candidates only — never mutates canonical memory)."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
from typing import Any

MAX_CARDS_DEFAULT = 3
REQUIRED_CARD_FIELDS = ("id", "title", "what_changed", "why_it_matters_today", "suggested_action")
FORBIDDEN_MODEL_STATES = ("verified", "approved", "applied")


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _slug(raw: str, fallback: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_-]+", "-", raw.strip().lower()).strip("-")
    return cleaned[:64] or fallback


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()


def packet_content_digest(evidence_index: dict[str, dict[str, Any]]) -> str:
    """Canonical digest over evidence content only (timestamps excluded)."""
    canonical = sorted(
        (eid, str((item or {}).get("sha256") or ""))
        for eid, item in (evidence_index or {}).items()
    )
    return _sha256_text(json.dumps(canonical, separators=(",", ":"), ensure_ascii=False))[:16]


def build_packet(
    *,
    notes: list[Path] | None = None,
    repos: list[Path] | None = None,
    witnesses: list[Path] | None = None,
    previous_packet: dict[str, Any] | None = None,
    max_chars_per_item: int = 3000,
) -> dict[str, Any]:
    """Collect bounded, explicitly opted-in local sources into an immutable evidence packet."""
    evidence_index: dict[str, dict[str, Any]] = {}
    coverage: dict[str, dict[str, Any]] = {}

    if notes:
        ok, missing = 0, 0
        for p in notes:
            if p.is_file():
                full_text = p.read_text(encoding="utf-8-sig", errors="replace")
                eid = f"note:{_slug(p.stem, 'doc')}-{_sha256_text(str(p.resolve()))[:6]}"
                evidence_index[eid] = {
                    "id": eid, "source": "note", "path": str(p),
                    "sha256": _sha256_text(full_text)[:16], "excerpt": full_text[:max_chars_per_item],
                }
                ok += 1
            elif p.is_dir():
                for md in sorted(p.glob("*.md"))[:20]:
                    full_text = md.read_text(encoding="utf-8-sig", errors="replace")
                    eid = f"note:{_slug(md.stem, 'doc')}-{_sha256_text(str(md.resolve()))[:6]}"
                    evidence_index[eid] = {
                        "id": eid, "source": "note", "path": str(md),
                        "sha256": _sha256_text(full_text)[:16], "excerpt": full_text[:max_chars_per_item],
                    }
                    ok += 1
            else:
                missing += 1
        coverage["notes"] = {
            "status": "unavailable" if ok == 0 and missing > 0 else ("partial" if missing else "ok"),
            "included": ok, "missing": missing,
        }

    if repos:
        ok, bad = 0, 0
        for r in repos:
            if not (r / ".git").exists():
                bad += 1
                continue
            proc = subprocess.run(
                ["git", "-C", str(r), "log", "-n", "5", "--oneline"],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10,
            )
            st = subprocess.run(
                ["git", "-C", str(r), "status", "--short", "-uall"],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10,
            )
            diff_p = subprocess.run(
                ["git", "-C", str(r), "diff", "HEAD"],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10,
            )
            if proc.returncode != 0:
                bad += 1
                continue
            untracked_digests: list[str] = []
            for ln in st.stdout.splitlines():
                if ln.startswith("?? "):
                    rel = ln[3:].strip().strip('"')
                    up = r / rel
                    if up.is_file():
                        try:
                            uh = hashlib.sha256(up.read_bytes()).hexdigest()[:16]
                        except OSError:
                            uh = "unreadable"
                        untracked_digests.append(f"{rel}:{uh}")
            full_state = f"LOG:\n{proc.stdout}\nSTATUS:\n{st.stdout}\nDIFF:\n{diff_p.stdout}\nUNTRACKED:\n{sorted(untracked_digests)}"
            summary = f"LOG:\n{proc.stdout.strip()}\nSTATUS:\n{st.stdout.strip()}".strip()[:max_chars_per_item]
            eid = f"git:{_slug(r.name, 'repo')}"
            evidence_index[eid] = {
                "id": eid, "source": "git", "path": str(r),
                "sha256": _sha256_text(full_state)[:16], "excerpt": summary,
            }
            ok += 1
        coverage["git"] = {
            "status": "unavailable" if ok == 0 and bad > 0 else ("partial" if bad else "ok"),
            "included": ok, "failed": bad,
        }

    if witnesses:
        ok, bad = 0, 0
        for w in witnesses:
            if not w.is_file():
                bad += 1
                continue
            try:
                data = json.loads(w.read_text(encoding="utf-8-sig"))
                canonical = json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
                eid = f"witness:{_slug(w.stem, 'case')}"
                evidence_index[eid] = {
                    "id": eid, "source": "witness", "path": str(w),
                    "sha256": _sha256_text(canonical)[:16], "excerpt": canonical[:max_chars_per_item],
                }
                ok += 1
            except (OSError, ValueError):
                bad += 1
        coverage["witness"] = {
            "status": "unavailable" if ok == 0 and bad > 0 else ("partial" if bad else "ok"),
            "included": ok, "failed": bad,
        }

    content_digest = packet_content_digest(evidence_index)
    if previous_packet is None:
        baseline_initialized = True
        has_delta = False
    else:
        baseline_initialized = False
        prev_digest = previous_packet.get("content_digest") or packet_content_digest(
            previous_packet.get("evidence_index") or {}
        )
        has_delta = content_digest != prev_digest

    return {
        "version": 1,
        "built_utc": _utc_now(),
        "content_digest": content_digest,
        "baseline_initialized": baseline_initialized,
        "source_coverage": coverage,
        "evidence_index": evidence_index,
        "has_delta": has_delta,
    }


def card_digest(card_core: dict[str, Any]) -> str:
    """Stable content digest computed independently of volatile status fields."""
    payload = {
        "title": card_core.get("title", ""),
        "what_changed": card_core.get("what_changed", ""),
        "why_it_matters_today": card_core.get("why_it_matters_today", ""),
        "suggested_action": card_core.get("suggested_action", ""),
        "evidence_ids": sorted(card_core.get("evidence_ids") or []),
    }
    return _sha256_text(json.dumps(payload, sort_keys=True, ensure_ascii=False))[:16]


def validate_candidates(
    raw_output: dict[str, Any],
    packet: dict[str, Any],
    *,
    max_cards: int = MAX_CARDS_DEFAULT,
    seen_digests: set[str] | None = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Admit only evidence-cited, well-formed candidate cards; never allow self-approval."""
    if not isinstance(raw_output, dict):
        return [], ["Synthesizer output must be a JSON object"]
    raw_cards = raw_output.get("cards")
    if not isinstance(raw_cards, list):
        return [], ["Synthesizer output missing 'cards' list"]

    valid_ids = set((packet.get("evidence_index") or {}).keys())
    seen = set(seen_digests or ())
    accepted: list[dict[str, Any]] = []
    rejected: list[str] = []
    used_ids: set[str] = set()

    for idx, raw in enumerate(raw_cards, 1):
        if len(accepted) >= max_cards:
            rejected.append(f"Card #{idx} dropped: exceeded max_cards={max_cards}")
            continue
        if not isinstance(raw, dict):
            rejected.append(f"Card #{idx} rejected: not an object")
            continue
        if str(raw.get("status") or "").lower() in FORBIDDEN_MODEL_STATES:
            rejected.append(f"Card #{idx} rejected: model output may not assert status={raw.get('status')!r}")
            continue
        missing = [k for k in REQUIRED_CARD_FIELDS if not isinstance(raw.get(k), str) or not raw[k].strip()]
        if missing:
            rejected.append(f"Card #{idx} rejected: missing {', '.join(missing)}")
            continue
        ev_ids = raw.get("evidence_ids")
        if not isinstance(ev_ids, list) or not ev_ids:
            rejected.append(f"Card #{idx} rejected: missing evidence_ids")
            continue
        unknown = [e for e in ev_ids if not isinstance(e, str) or e not in valid_ids]
        if unknown:
            rejected.append(f"Card #{idx} rejected: unknown evidence_ids {unknown}")
            continue

        cid = _slug(raw["id"], f"card-{idx}")
        while cid in used_ids:
            cid = f"{cid}-{idx}"
        used_ids.add(cid)

        missing_ev = [
            str(m).strip() for m in (raw.get("missing_evidence") or [])
            if isinstance(m, str) and m.strip()
        ]
        core = {
            "version": 1,
            "id": cid,
            "title": raw["title"].strip()[:120],
            "what_changed": raw["what_changed"].strip(),
            "why_it_matters_today": raw["why_it_matters_today"].strip(),
            "suggested_action": raw["suggested_action"].strip(),
            "evidence_ids": list(dict.fromkeys(ev_ids)),
            "missing_evidence": missing_ev,
            "status": "pending",
        }
        dig = card_digest(core)
        if dig in seen:
            rejected.append(f"Card #{idx} deduplicated (digest {dig})")
            continue
        seen.add(dig)
        core["proposal_digest"] = dig
        accepted.append(core)

    return accepted, rejected


RECOGNIZED_TRACE_TYPES = frozenset({
    "session.start", "session.resume", "session.idle", "session.shutdown",
    "user.message", "assistant.turn_start", "assistant.message", "assistant.turn_end",
    "session.usage_record", "tool.execution_start", "tool.execution_complete",
})


def audit_tool_free_trace(events_jsonl: Path) -> tuple[bool, str]:
    """Fail closed if a supposedly tool-free dreaming worker executed any tool or lacked recognized trace events."""
    if not events_jsonl.is_file():
        return False, "Missing worker trace file"
    tool_starts = 0
    recognized = 0
    for raw in events_jsonl.read_text(encoding="utf-8-sig", errors="replace").splitlines():
        if not raw.strip():
            continue
        try:
            ev = json.loads(raw)
        except ValueError:
            return False, "Malformed JSONL event in worker trace"
        if not isinstance(ev, dict) or not isinstance(ev.get("type"), str) or not ev["type"].strip():
            return False, "Unrecognized trace record: expected JSON object with non-empty string 'type'"
        etype = ev["type"]
        if etype in ("tool.execution_start", "tool.execution_complete"):
            tool_starts += 1
        if etype in RECOGNIZED_TRACE_TYPES:
            recognized += 1
    if tool_starts > 0:
        return False, f"Tool-free isolation violated: observed {tool_starts} tool execution event(s)"
    if recognized == 0:
        return False, "Unrecognized trace: no standard host/assistant events observed"
    return True, "Tool-free trace verified"


def format_inbox(run_doc: dict[str, Any]) -> str:
    """Crisp 3-part inbox: What changed · Cited evidence · What needs you (empty if clean & quiet)."""
    coverage = run_doc.get("source_coverage") or {}
    degraded = [f"{k}:{v.get('status')}" for k, v in coverage.items()
                if v.get("status") not in ("ok", "no_change", "not_queried")]
    cards = [c for c in (run_doc.get("cards") or []) if c.get("status", "pending") == "pending"]
    rejected = list(run_doc.get("rejected") or [])
    if not cards and not degraded and not rejected:
        return ""

    lines: list[str] = []
    if degraded:
        lines.append(f"Coverage gap (not a quiet result): {', '.join(degraded)}")
    if rejected and not cards:
        lines.append(f"Synthesis validation rejected {len(rejected)} candidate(s); inspect rejected notes before assuming quiet.")
    for idx, c in enumerate(cards, 1):
        lines.append(f"#{idx} [candidate] {c['title']} [{c['id']}]")
        lines.append(f"  Changed: {c['what_changed']}")
        lines.append(f"  Cited  : {', '.join(c['evidence_ids'])} — {c['why_it_matters_today']}")
        need = c["suggested_action"]
        if c.get("missing_evidence"):
            need += f" (missing: {'; '.join(c['missing_evidence'])})"
        lines.append(f"  Needs  : {need}")
    return "\n".join(lines)


def startup_banner(run_doc: dict[str, Any]) -> str:
    """Single-line waking notice — returns empty string only when healthy, unrejected, and no actionable card exists."""
    coverage = run_doc.get("source_coverage") or {}
    degraded = [k for k, v in coverage.items() if v.get("status") not in ("ok", "no_change", "not_queried")]
    cards = [c for c in (run_doc.get("cards") or []) if c.get("status", "pending") == "pending"]
    rejected = list(run_doc.get("rejected") or [])
    if degraded:
        return f"Dream · coverage gap ({', '.join(degraded)}) — inspect inbox before assuming quiet."
    if not cards and rejected:
        return f"Dream · synthesis rejected {len(rejected)} candidate(s) — inspect inbox before assuming quiet."
    if not cards:
        return ""
    first = cards[0]
    tail = f" (+{len(cards) - 1} more)" if len(cards) > 1 else ""
    return f"Dream · {first['title']} — {first['suggested_action']}{tail}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Portable sandboxed Dreaming consolidator.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    pb = sub.add_parser("packet", help="Build an immutable evidence packet from selected local sources")
    pb.add_argument("--note", type=Path, action="append", default=[])
    pb.add_argument("--repo", type=Path, action="append", default=[])
    pb.add_argument("--witness", type=Path, action="append", default=[])
    pb.add_argument("--previous", type=Path, default=None, help="Previous packet JSON for canonical delta comparison")
    pb.add_argument("--out", type=Path, required=True)

    pv = sub.add_parser("validate", help="Validate candidate synthesis JSON against an immutable packet")
    pv.add_argument("--packet", type=Path, required=True)
    pv.add_argument("--candidates", type=Path, required=True)
    pv.add_argument("--trace", type=Path, default=None, help="Optional worker events.jsonl for tool-free check")
    pv.add_argument("--out", type=Path, default=None)
    pv.add_argument("--max-cards", type=int, default=MAX_CARDS_DEFAULT)
    pv.add_argument("--json", action="store_true")

    pi = sub.add_parser("inbox", help="Render the 3-part inbox or 1-line startup banner from a validated run")
    pi.add_argument("--run", type=Path, required=True)
    pi.add_argument("--banner", action="store_true")

    args = parser.parse_args(argv)
    if args.cmd == "packet":
        prev = json.loads(args.previous.read_text(encoding="utf-8-sig")) if args.previous else None
        pkt = build_packet(notes=args.note, repos=args.repo, witnesses=args.witness, previous_packet=prev)
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(pkt, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"Packet written: {args.out} ({len(pkt['evidence_index'])} evidence item(s), has_delta={pkt['has_delta']})")
        return 0

    if args.cmd == "validate":
        pkt = json.loads(args.packet.read_text(encoding="utf-8-sig"))
        if args.trace is not None:
            ok, msg = audit_tool_free_trace(args.trace)
            if not ok:
                print(json.dumps({"status": "rejected", "reason": msg}), file=sys.stderr)
                return 2
        raw = json.loads(args.candidates.read_text(encoding="utf-8-sig"))
        cards, rejected = validate_candidates(raw, pkt, max_cards=args.max_cards)
        run_doc = {
            "version": 1,
            "validated_utc": _utc_now(),
            "source_coverage": pkt.get("source_coverage", {}),
            "cards": cards,
            "rejected": rejected,
        }
        if args.out:
            args.out.parent.mkdir(parents=True, exist_ok=True)
            args.out.write_text(json.dumps(run_doc, indent=2, ensure_ascii=False), encoding="utf-8")
        if args.json:
            print(json.dumps(run_doc, indent=2, ensure_ascii=False))
        else:
            out = format_inbox(run_doc)
            if out:
                print(out)
        raw_cards = raw.get("cards") if isinstance(raw, dict) else None
        if not isinstance(raw, dict) or not isinstance(raw_cards, list):
            return 1
        if len(raw_cards) > 0 and len(cards) == 0:
            return 1
        return 0

    run_doc = json.loads(args.run.read_text(encoding="utf-8-sig"))
    text = startup_banner(run_doc) if args.banner else format_inbox(run_doc)
    if text:
        print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
