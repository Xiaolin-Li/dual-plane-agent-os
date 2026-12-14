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
           {"met": "Met", "failed": "Failed", "open": "Open", "stale": "Recheck", "waiting": "Waiting"}),
    "zh": ("决策快照", "改变判断的条件", "现在可以推进", "依赖关系", "证据", "依赖",
           "所列条件已满足。执行前核对目标与授权。",
           {"met": "已满足", "failed": "未通过", "open": "待验证", "stale": "需复验", "waiting": "等待前提"}),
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


def changed_input(parent, inputs, observed):
    key = parent["item"]["id"]
    revision = parent["item"].get("evidence", {}).get("revision")
    if revision is not None or key in inputs:
        return inputs.get(key) != revision
    return parent["observed"] is not None and parent["observed"] > observed


def assess(doc, now):
    fields(doc, ("question", "recommendation", "why", "reconsider", "target"), ("checks", "lang", "recommend_when"))
    lang = doc.get("lang", "en")
    if not isinstance(lang, str) or lang not in LABELS:
        raise ValueError("lang must be en or zh")
    if not isinstance(doc.get("checks"), list) or not doc["checks"]:
        raise ValueError("checks must be a non-empty list")
    nodes = {}
    for item in doc["checks"]:
        fields(item, ("id", "label", "next"), ("needs", "evidence", "target"))
        key = item["id"]
        if "target" in item and (not isinstance(item["target"], str) or not item["target"].strip()):
            raise ValueError(f"{key}: expected a non-empty target")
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
    rows = {}
    for key in TopologicalSorter(graph).static_order():
        item = nodes[key]
        parents = [rows[p] for p in graph[key]]
        state, observed = "open", None
        if "evidence" in item:
            proof = item["evidence"]
            fields(proof, ("target", "source", "finding", "observed_at", "result"), ("valid_until", "revision", "inputs"))
            if "revision" in proof and (not isinstance(proof["revision"], str) or not proof["revision"].strip()):
                raise ValueError(f"{key}: expected a non-empty revision")
            inputs = proof.get("inputs", {})
            if (not isinstance(inputs, dict) or inputs.keys() - set(graph[key])
                    or not all(isinstance(v, str) and v.strip() for v in inputs.values())):
                raise ValueError(f"{key}: inputs must map direct prerequisites to their tested revisions")
            state = proof["result"]
            if state not in ("met", "failed"):
                raise ValueError(f"{key}: evidence.result must be met or failed")
            observed = instant(proof["observed_at"])
            expires = instant(proof["valid_until"]) if "valid_until" in proof else None
            if observed > now or (expires is not None and expires <= observed):
                raise ValueError(f"{key}: invalid observation window")
            if (proof["target"] != item.get("target", doc["target"]) or (expires is not None and expires <= now)
                    or any(changed_input(p, inputs, observed) for p in parents)):
                state = "stale"
        observation = item.get("evidence", {}).get("result")
        if any(p["state"] != "met" for p in parents):
            state = "waiting"
        rows[key] = {"state": state, "item": item, "observed": observed, "observed_result": observation,
                     "parents": [p["item"]["label"] for p in parents],
                     "level": 1 + max((p["level"] for p in parents), default=0)}
    return list(rows.values())


def project(doc, now):
    rows = assess(doc, now)
    states = {r["item"]["id"]: r["state"] for r in rows}
    conditions = doc.get("recommend_when", dict.fromkeys(states, "met"))
    if (not isinstance(conditions, dict) or not conditions or conditions.keys() - states.keys()
            or any(s not in ("met", "failed", "open") for s in conditions.values())):
        raise ValueError("recommend_when needs named checks and expected states: met, failed or open")
    unmet = [key for key, expected in conditions.items() if states[key] != expected]
    return {"at": now.isoformat(timespec="seconds"), "target": doc["target"],
            "recommendation": None if unmet else doc["recommendation"], "unmet_conditions": unmet,
            "next": [r["item"]["next"] for r in rows if r["state"] in ("open", "failed", "stale")],
            "checks": [{"id": r["item"]["id"], "label": r["item"]["label"], "state": r["state"],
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
.met{color:#006459}.failed,.stale{color:#993b1f}.waiting{color:#506372}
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
        reasons = [f'{escape(r["label"])}: {states[r["state"]]}' for r in view["checks"]
                   if r["id"] in view["unmet_conditions"]]
        decision = f'<strong class="stale">{warning}</strong><p>{" · ".join(reasons)}</p>'
    else:
        decision = (f'<strong>{escape(view["recommendation"])}</strong><p>{escape(doc["why"])}</p>'
                    f'<p>{reconsider}: {escape(doc["reconsider"])}</p>')
    output = [f'<!doctype html><html lang="{lang}"><head><meta charset="utf-8">'
              '<meta name="viewport" content="width=device-width,initial-scale=1">'
              f'<title>{question}</title><style>{STYLE}</style></head><body><main><header>'
              f'<small>{title} · {escape(doc["target"])} · <time datetime="{escape(view["at"])}">{escape(display_time)}</time></small>'
              f'<h1>{question}</h1>{decision}</header>'
              f'<h2>{ready}</h2>']
    if view["next"]:
        output.append("<ol>" + "".join(f"<li>{escape(action)}</li>" for action in view["next"]) + "</ol>")
    elif view["unmet_conditions"]:
        output.append("<p>请根据最新结果重新作出决定。</p>" if lang == "zh" else
                      "<p>Update the decision using the new results.</p>")
    else:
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
            if row["observed_result"] and state in ("waiting", "stale"):
                observed_label = "已有观测" if lang == "zh" else "Recorded observation"
                observed = row["observed_result"]
                output.append(f'<p>{observed_label}: <b class="{observed}">{states[observed]}</b></p>')
            if state == "waiting":
                output.append(f'<p>{escape(item["next"])}</p>')
            if "evidence" in item:
                proof = item["evidence"]
                window = proof["observed_at"] + (" → " + proof["valid_until"] if "valid_until" in proof else "")
                output.append(f'<details><summary>{evidence}</summary><p>{escape(proof["finding"])}</p>'
                              f'<small>{escape(proof["target"])} · {escape(window)}<br>'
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
        print(json.dumps(EXAMPLE, indent=2))
        return 0
    if not args.input or (args.html and args.input.resolve() == args.html.resolve()):
        parser.error("supply an input file and a distinct optional --html path")
    try:
        doc = json.loads(args.input.read_text(encoding="utf-8-sig"))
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
