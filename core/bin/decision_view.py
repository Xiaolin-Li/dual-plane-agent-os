#!/usr/bin/env python3
"""Project a decision and its prerequisites into a snapshot. No project store or network."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
from graphlib import TopologicalSorter
from html import escape
import json
import os
from pathlib import Path
import sys
import tempfile


EXAMPLE = {
    "question": "Can we retire the previous export format?",
    "recommendation": "Keep both formats until the oldest reader can open the new export.",
    "recommend_when": {"write": "met", "read": "open"},
    "why": "The writer round-trips its own files. The oldest supported reader has not been tested.",
    "reconsider": "Retire the old writer after compatibility and recovery are demonstrated.",
    "target": "Export candidate 7",
    "checks": [
        {"id": "write", "label": "New export", "next": "Repeat the round-trip on the current candidate.",
         "evidence": {"target": "Export candidate 7", "result": "met", "source": "Fixture: round-trip run 7",
                      "finding": "The new reader recovered every field.", "observed_at": "2026-01-10T09:00:00Z"}},
        {"id": "read", "label": "Reader compatibility", "needs": ["write"],
         "next": "Open the export in the oldest supported reader and compare all fields."},
        {"id": "restore", "label": "Recovery", "next": "Restore a previous export in a clean workspace."},
        {"id": "retire", "label": "Retirement review", "needs": ["read", "restore"],
         "next": "Review the two results before deciding whether to remove the old writer."},
    ],
}

LABELS = {
    "en": ("Decision snapshot", "Reconsider when", "Can move now", "Dependencies", "Evidence", "After",
           "All listed conditions are met. Recheck the target before acting.",
           {"met": "Met", "failed": "Failed", "open": "Open", "stale": "Recheck", "waiting": "Waiting",
            "conflict": "Conflicting evidence", "inactive": "Not selected"}),
    "zh": ("决策快照", "改变判断的条件", "现在可以推进", "依赖关系", "证据", "依赖",
           "所列条件已满足。执行前核对目标与授权。",
           {"met": "已满足", "failed": "未通过", "open": "待验证", "stale": "需复验", "waiting": "等待前提",
            "conflict": "证据冲突", "inactive": "未选择"}),
}


def fields(obj, required, optional=()):
    if not isinstance(obj, dict):
        raise ValueError("expected a JSON object")
    for name in required:
        if not isinstance(obj.get(name), str) or not obj[name].strip():
            raise ValueError(f"expected non-empty text: {name}")
    extra = obj.keys() - set(required) - set(optional)
    if extra:
        raise ValueError(f"unknown field(s): {sorted(extra)}")


def instant(value):
    if isinstance(value, str):
        parsed = datetime.fromisoformat(value.removesuffix("Z") + ("+00:00" if value.endswith("Z") else ""))
        if parsed.tzinfo is not None:
            return parsed
    raise ValueError("timestamps require an explicit time zone")


def unique_fields(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Duplicate JSON field; use an evidence list for multiple observations")
    return obj


def observation(proof, item, target, ancestors, required, parents, now):
    key = item["id"]
    fields(proof, ("target", "source", "finding", "observed_at", "result"), ("valid_until", "revision", "inputs"))
    if "revision" in proof and (not isinstance(proof["revision"], str) or not proof["revision"].strip()):
        raise ValueError(f"{key}: expected a non-empty revision")
    if "owner_question" in item and proof["result"] == "met" and not proof.get("revision"):
        raise ValueError(f"{key}: record the owner's actual choice as the observation revision")
    inputs = proof.get("inputs", {})
    if (not isinstance(inputs, dict) or inputs.keys() - ancestors
            or not all(isinstance(v, str) and v.strip() for v in inputs.values())):
        raise ValueError(f"{key}: inputs must map direct prerequisites or their ancestors to tested revisions")
    if proof["result"] not in ("met", "failed"):
        raise ValueError(f"{key}: evidence.result must be met or failed")
    observed = instant(proof["observed_at"])
    expires = instant(proof["valid_until"]) if "valid_until" in proof else None
    if observed > now or (expires is not None and expires <= observed):
        raise ValueError(f"{key}: invalid observation window")
    current = (proof["target"] == target and inputs == required
               and ("revision" not in item or proof.get("revision") == item["revision"])
               and (expires is None or now < expires)
               and not any(p["revision"] is None and p["observed"] and p["observed"] > observed for p in parents))
    return observed, current


def assess(doc, now):
    fields(doc, ("question", "recommendation", "why", "reconsider", "target"),
           ("checks", "lang", "recommend_when", "recommend_for"))
    lang = doc.get("lang", "en")
    if not isinstance(lang, str) or lang not in LABELS:
        raise ValueError("lang must be en or zh")
    if not isinstance(doc.get("checks"), list) or not doc["checks"]:
        raise ValueError("checks must be a non-empty list")
    nodes = {}
    for item in doc["checks"]:
        fields(item, ("id", "label", "next"), ("needs", "evidence", "target", "revision", "owner_question", "on_choice"))
        key = item["id"]
        for name in ("target", "revision", "owner_question"):
            if name in item and (not isinstance(item[name], str) or not item[name].strip()):
                raise ValueError(f"{key}: expected a non-empty {name}")
        if key in nodes:
            raise ValueError(f"duplicate check: {key}")
        parents = item.get("needs", [])
        if not isinstance(parents, list) or not all(isinstance(p, str) for p in parents):
            raise ValueError(f"{key}: needs must be a list of check IDs")
        if len(set(parents)) != len(parents):
            raise ValueError(f"{key}: duplicate dependency")
        nodes[key] = item
    graph = {k: v.get("needs", []) for k, v in nodes.items()}
    missing = {p for parents in graph.values() for p in parents} - nodes.keys()
    if missing:
        raise ValueError(f"unknown dependencies: {sorted(missing)}")
    options = {}
    for key, deps in graph.items():
        owners = {p for p in deps if "owner_question" in nodes[p]}
        choices = nodes[key].get("on_choice", {})
        if (not isinstance(choices, dict) or choices.keys() != owners
                or not all(isinstance(v, str) and v.strip() for v in choices.values())):
            raise ValueError(f"{key}: on_choice must select an answer for each direct owner question")
        for parent, choice in choices.items():
            options.setdefault(parent, set()).add(choice)
    rows = {}
    for key in TopologicalSorter(graph).static_order():
        item = nodes[key]
        parents = [rows[p] for p in graph[key]]
        choices = item.get("on_choice", {})
        ancestors = set(graph[key]).union(*(p["ancestors"] for p in parents))
        required = {p: rows[p]["revision"] for p in ancestors if rows[p]["revision"] is not None}
        target = item.get("target", doc["target"])
        proofs = item.get("evidence", [])
        if not isinstance(proofs, list):
            proofs = [proofs]
        if "evidence" in item and not proofs:
            raise ValueError(f"{key}: expected a non-empty evidence list")
        current, times, revisions = [], [], set()
        for proof in proofs:
            stamp, applicable = observation(proof, item, target, ancestors, required, parents, now)
            # Expiry invalidates a result; it cannot select a different version.
            if proof["target"] == target:
                revisions.add(proof.get("revision"))
            if applicable:
                current.append(proof)
                times.append(stamp)
        mixed = "revision" not in item and len(revisions) > 1
        revision = item.get("revision")
        if revision is None and len(revisions) == 1:
            revision = next(iter(revisions))
        results = {p["result"] for p in current or proofs}
        recorded = next(iter(results)) if len(results) == 1 else None
        state = "open"
        if proofs:
            state = "stale" if not current or mixed else (recorded or "conflict")
        if state == "met" and key in options and revision not in options[key]:
            state = "stale"
        if (any(p["state"] == "inactive" for p in parents)
                or any(rows[k]["state"] == "met" and required_choice != rows[k]["revision"]
                       for k, required_choice in choices.items())):
            state = "inactive"
        elif any(p["state"] != "met" for p in parents):
            state = "waiting"
        rows[key] = {"state": state, "item": item, "observed": max(times, default=None),
                     "observed_result": recorded, "revision": revision, "ancestors": ancestors,
                     "current": current if state in ("met", "failed", "conflict") else [],
                     "mixed_revisions": mixed,
                     "parents": [p["item"]["label"] for p in parents],
                     "level": 1 + max((p["level"] for p in parents), default=0)}
    return list(rows.values())


def project(doc, now):
    rows = assess(doc, now)
    states = {r["item"]["id"]: r["state"] for r in rows}
    conditions = doc.get("recommend_when", {k: "met" for k, state in states.items() if state != "inactive"})
    if (not isinstance(conditions, dict) or not conditions or conditions.keys() - states.keys()
            or any(s not in ("met", "failed", "open") for s in conditions.values())):
        raise ValueError("recommend_when needs named checks and expected states: met, failed or open")
    relevant = set(conditions).union(*(r["ancestors"] for r in rows if r["item"]["id"] in conditions))
    bindings = doc.get("recommend_for", {})
    if (not isinstance(bindings, dict) or bindings.keys() - relevant
            or not all(isinstance(v, str) and v.strip() for v in bindings.values())):
        raise ValueError("recommend_for must map supporting checks or their ancestors to revisions")
    mismatches = [r["item"]["id"] for r in rows if r["item"]["id"] in relevant
                  and bindings.get(r["item"]["id"]) != r["revision"]]
    unmet = [key for key, expected in conditions.items() if states[key] != expected or key in mismatches]
    unmet.extend(key for key in mismatches if key not in conditions)
    actions, questions = [], []
    for row in rows:
        item = row["item"]
        if row["state"] == "open" and "owner_question" in item:
            questions.append({"id": item["id"], "question": item["owner_question"]})
        elif row["state"] in ("open", "failed", "stale", "conflict"):
            actions.append(item["next"])
    return {"at": now.isoformat(timespec="seconds"), "target": doc["target"],
            "recommendation": None if unmet else doc["recommendation"], "unmet_conditions": unmet,
            "revision_mismatches": mismatches,
            "next": actions, "questions": questions,
            "checks": [{"id": r["item"]["id"], "label": r["item"]["label"], "state": r["state"],
                        "revision": r["revision"], "mixed_revisions": r["mixed_revisions"],
                        "current": r["current"],
                        "level": r["level"], "parents": r["parents"], "observed_result": r["observed_result"]}
                       for r in rows]}


STYLE = """
*{box-sizing:border-box}body{margin:0;background:#f5f8fa;color:#193646;font:16px/1.6 system-ui,sans-serif}
main{max-width:1020px;margin:auto;padding:4vw 20px;overflow-wrap:anywhere}
header,article{border:1px solid #dce6e9;background:white;border-radius:14px;padding:20px}
header{padding:clamp(18px,4vw,40px);background:linear-gradient(110deg,#fff,#effaf7)}
h1{font-size:clamp(25px,3vw,36px);line-height:1.25;margin:14px 0}h2{font-size:21px;margin:26px 0 10px}
h3{font-size:17px;margin:6px 0}p{margin:8px 0}small{color:#4b6474}strong,summary{color:#006459}
summary{cursor:pointer}ol{padding-left:22px}li{margin:6px 0}
.row{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,260px),1fr));gap:12px}
.arrow{text-align:center;font-size:21px;color:#607a83;padding:6px 0}
.met{color:#006459}.failed,.stale,.conflict{color:#993b1f}.waiting{color:#506372}
details{border-top:1px solid #e0e9ed;margin-top:12px;padding-top:10px;font-size:14px}
article{break-inside:avoid}summary:focus-visible{outline:2px solid #006459}
"""


def render(doc, view):
    lang = doc.get("lang", "en")
    title, reconsider, ready, dependencies, evidence, after, settled, states = LABELS[lang]
    question = escape(doc["question"])
    stamp = instant(view["at"]).astimezone()
    display_time = f"{stamp.month}/{stamp.day} {stamp:%H:%M %z}"
    if view["unmet_conditions"]:
        warning = ("以下条件与建议所需的前提不符，请重新判断。" if lang == "zh" else
                   "Recommendation withheld. Reassess these conditions:")
        reasons = []
        for row in view["checks"]:
            if row["id"] in view["unmet_conditions"]:
                reason = states[row["state"]]
                if row["id"] in view["revision_mismatches"]:
                    reason = "建议与当前版本未绑定" if lang == "zh" else "Advice not bound to this revision"
                reasons.append(f'{escape(row["label"])}: {reason}')
        decision = f'<strong class="stale">{warning}</strong><p>{" · ".join(reasons)}</p>'
    else:
        decision = (f'<strong>{escape(view["recommendation"])}</strong><p>{escape(doc["why"])}</p>'
                    f'<p>{reconsider}: {escape(doc["reconsider"])}</p>')
    for row in view["checks"]:
        if row["state"] == "conflict":
            decision += f'<p class="conflict"><b>{states["conflict"]}: {escape(row["label"])}</b></p>'
            for proof in row["current"]:
                decision += (f'<p><b class="{proof["result"]}">{states[proof["result"]]}</b> · '
                             f'{escape(proof["finding"])} <small>({escape(proof["source"])})</small></p>')
        elif row["mixed_revisions"]:
            hint = "请指定要验证的版本" if lang == "zh" else "Select the revision to check"
            decision += f'<p class="stale">{hint}: {escape(row["label"])}</p>'
    output = [f'<!doctype html><html lang="{lang}"><head><meta charset="utf-8">'
              '<meta name="viewport" content="width=device-width,initial-scale=1">'
              f'<title>{question}</title><style>{STYLE}</style></head><body><main><header>'
              f'<small>{title} · {escape(doc["target"])} · <time datetime="{escape(view["at"])}">{escape(display_time)}</time></small>'
              f'<h1>{question}</h1>{decision}</header>']
    if view["questions"]:
        ask = "需要你决定" if lang == "zh" else "Your decision"
        output.append(f"<h2>{ask}</h2><ul>" + "".join(
            f'<li>{escape(item["question"])}</li>' for item in view["questions"]) + "</ul>")
    if view["next"]:
        output.append(f"<h2>{ready}</h2><ol>" + "".join(
            f"<li>{escape(action)}</li>" for action in view["next"]) + "</ol>")
    elif view["unmet_conditions"]:
        output.append("<p>请根据最新结果重新作出决定。</p>" if lang == "zh" else
                      "<p>Update the decision using the new results.</p>")
    elif not view["questions"] and all(row["state"] in ("met", "inactive") for row in view["checks"]):
        output.append(f"<p>{settled}</p>")
    output.append(f"<h2>{dependencies}</h2>")
    sources = {item["id"]: item for item in doc["checks"]}
    levels = {}
    for row in view["checks"]:
        levels.setdefault(row["level"], []).append(row)
    for level, group in levels.items():
        if level > 1:
            output.append('<div class="arrow" aria-hidden="true">↓</div>')
        output.append('<div class="row">')
        for row in group:
            state = row["state"]
            output.append(f'<article><b class="{state}">{states[state]}</b><h3>{escape(row["label"])}</h3>')
            if row["parents"]:
                output.append(f'<small>{after}: {escape(" + ".join(row["parents"]))}</small>')
            item = sources[row["id"]]
            if "owner_question" in item and state == "met":
                choice_label = "已选择" if lang == "zh" else "Selected"
                output.append(f'<p>{choice_label}: {escape(row["revision"])}</p>')
            if row["observed_result"] and state in ("waiting", "stale"):
                observed_label = "已有观测" if lang == "zh" else "Recorded observation"
                observed = row["observed_result"]
                output.append(f'<p>{observed_label}: <b class="{observed}">{states[observed]}</b></p>')
            if state == "waiting" and not item.get("on_choice"):
                output.append(f'<p>{escape(item["next"])}</p>')
            proofs = item.get("evidence", [])
            for proof in proofs if isinstance(proofs, list) else [proofs]:
                window = proof["observed_at"] + (" → " + proof["valid_until"] if "valid_until" in proof else "")
                target = proof["target"] + (" · " + proof["revision"] if "revision" in proof else "")
                result = states[proof["result"]]
                if proof not in row["current"]:
                    result += " · " + ("未采用" if lang == "zh" else "Not applied")
                output.append(f'<details><summary>{evidence} · {result}</summary><p>{escape(proof["finding"])}</p>'
                              f'<small>{escape(target)} · {escape(window)}<br>'
                              f'{escape(proof["source"])}</small></details>')
            output.append("</article>")
        output.append("</div>")
    return "\n".join(output) + "</main></body></html>\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, nargs="?")
    parser.add_argument("--example", action="store_true")
    parser.add_argument("--html", type=Path)
    args = parser.parse_args(argv)
    if args.example:
        if args.input or args.html:
            parser.error("--example prints the input shape only")
        owner = {"id": "overlap", "label": "Support period", "needs": ["retire"],
                 "owner_question": "End support this release (end) or keep one overlap release (extend)?",
                 "next": "Confirm the support decision for this export."}
        branches = [{"id": key, "label": label, "next": action, "needs": ["overlap"],
                     "on_choice": {"overlap": key}} for key, label, action in (
            ("end", "Retirement", "Prepare the retirement notice for review."),
            ("extend", "Overlap", "Prepare the dual-format schedule for review."))]
        print(json.dumps({**EXAMPLE, "checks": [*EXAMPLE["checks"], owner, *branches]}, indent=2))
        return 0
    if not args.input or (args.html and args.input.resolve() == args.html.resolve()):
        parser.error("supply an input file and a distinct optional --html path")
    try:
        doc = json.loads(args.input.read_text(encoding="utf-8-sig"), object_pairs_hook=unique_fields)
        view = project(doc, datetime.now(timezone.utc))
        if args.html:
            page = render(doc, view)
            with tempfile.NamedTemporaryFile(dir=args.html.parent, delete=False) as f:
                tmp = Path(f.name)
            try:
                tmp.write_text(page, encoding="utf-8")
                os.replace(tmp, args.html)
            finally:
                tmp.unlink(missing_ok=True)
        print(json.dumps(view, indent=2))
    except (OSError, ValueError) as exc:
        print(f"Decision view: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
