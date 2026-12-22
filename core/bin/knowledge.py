#!/usr/bin/env python3
"""Plain-text lexical recall and preview-first atomic promote (zero vector DB)."""

from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import date
import hashlib
import json
import math
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from typing import Any

TOKEN_RE = re.compile(r"[a-zA-Z0-9_./:-]{2,}|[\u4e00-\u9fff]+")
HEADING_RE = re.compile(r"^#{1,3}\s+(.+)$")
LEARNING_ID_RE = re.compile(r"<!--\s*learning:([a-f0-9]{8,16})\s*-->")


def tokenize(text: str) -> list[str]:
    out: list[str] = []
    for tok in TOKEN_RE.findall(text or ""):
        low = tok.lower()
        if any("\u4e00" <= ch <= "\u9fff" for ch in low):
            if len(low) == 1:
                out.append(low)
            else:
                out.extend(low[i:i + 2] for i in range(len(low) - 1))
        else:
            out.append(low)
    return out


def _compact(text: str, limit: int = 280) -> str:
    clean = re.sub(r"\s+", " ", text or "").strip()
    return clean if len(clean) <= limit else clean[: limit - 1] + "…"


def load_markdown_records(roots: list[Path]) -> list[dict[str, Any]]:
    """Index headings and evidence entries from explicitly supplied Markdown files/directories."""
    records: list[dict[str, Any]] = []
    files: list[Path] = []
    for r in roots:
        if r.is_file() and r.suffix.lower() == ".md":
            files.append(r)
        elif r.is_dir():
            for p in sorted(r.rglob("*.md")):
                if any(part in {".git", "node_modules", "__pycache__", ".venv", "_quarantine"} for part in p.parts):
                    continue
                files.append(p)

    for path in files[:400]:
        try:
            lines = path.read_text(encoding="utf-8-sig", errors="replace").splitlines()
        except OSError:
            continue
        heading = path.stem
        buf: list[str] = []
        sec_idx = 0

        def flush() -> None:
            nonlocal sec_idx
            body = "\n".join(buf).strip()
            if not body:
                return
            sec_idx += 1
            m = LEARNING_ID_RE.search(heading + "\n" + body)
            rid = f"learning:{m.group(1)}" if m else f"md:{path.name}#{sec_idx}"
            refute = [ln.split(":", 1)[1].strip() for ln in buf if ln.lower().lstrip("-* ").startswith("refute if:")]
            records.append({
                "id": rid,
                "title": re.sub(r"<!--.*?-->", "", heading).strip(),
                "locator": f"{path}#{sec_idx}",
                "snippet": _compact(body),
                "refute_if": refute,
                "search_text": f"{heading}\n{body}",
            })

        for line in lines:
            hm = HEADING_RE.match(line)
            if hm:
                flush()
                heading = hm.group(1).strip()
                buf = []
            else:
                buf.append(line)
        flush()
    return records


def load_dream_records(run_files: list[Path]) -> list[dict[str, Any]]:
    """Index validated Dream cards using the canonical v4 card schema."""
    records: list[dict[str, Any]] = []
    for rf in run_files:
        if not rf.is_file():
            continue
        try:
            doc = json.loads(rf.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            continue
        for c in doc.get("cards") or []:
            if not isinstance(c, dict) or c.get("status", "pending") == "dismissed":
                continue
            cid = str(c.get("id") or "?")
            why = str(c.get("why_it_matters_today") or "").strip()
            action = str(c.get("suggested_action") or "").strip()
            changed = str(c.get("what_changed") or "").strip()
            records.append({
                "id": f"dream:{cid}",
                "title": str(c.get("title") or cid),
                "locator": f"{rf}#{cid}",
                "snippet": _compact(f"{why} Next: {action}".strip()),
                "refute_if": [],
                "search_text": f"{c.get('title','')} {changed} {why} {action}",
            })
    return records


def search(records: list[dict[str, Any]], query: str, *, limit: int = 8) -> list[dict[str, Any]]:
    q_tokens = list(dict.fromkeys(tokenize(query)))
    if not q_tokens or not records:
        return []
    q_low = query.strip().lower()
    df: dict[str, int] = defaultdict(int)
    docs: list[tuple[dict[str, Any], dict[str, int], int]] = []
    for rec in records:
        toks = tokenize(rec["search_text"])
        tf: dict[str, int] = defaultdict(int)
        for t in toks:
            tf[t] += 1
        for t in tf:
            df[t] += 1
        docs.append((rec, tf, len(toks)))

    n_docs = len(docs)
    avg_len = max(1.0, sum(l for _, _, l in docs) / n_docs)
    scored: list[tuple[float, dict[str, Any]]] = []
    for rec, tf, dl in docs:
        matched = 0
        bm25 = 0.0
        for qt in q_tokens:
            freq = tf.get(qt, 0)
            if not freq:
                continue
            matched += 1
            idf = math.log(1.0 + (n_docs - df[qt] + 0.5) / (df[qt] + 0.5))
            bm25 += idf * (freq * 2.4) / (freq + 1.4 * (0.35 + 0.65 * dl / avg_len))
        if not matched:
            continue
        score = bm25 * (0.5 + 0.8 * matched / len(q_tokens))
        if q_low in rec["title"].lower():
            score += 4.0
        elif q_low in rec["search_text"].lower():
            score += 2.0
        scored.append((score, rec))

    scored.sort(key=lambda item: item[0], reverse=True)
    out = []
    for score, rec in scored[:limit]:
        item = {k: v for k, v in rec.items() if k != "search_text"}
        item["score"] = round(score, 2)
        out.append(item)
    return out


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("wb", dir=path.parent, delete=False) as tmp:
        tmp.write(data)
        tmp_path = Path(tmp.name)
    try:
        tmp_path.replace(path)
    finally:
        tmp_path.unlink(missing_ok=True)


def promote_learning(
    target_file: Path,
    *,
    title: str,
    claim: str,
    evidence: str,
    consequence: str,
    refute_if: str,
    verified_on: str | None = None,
    apply: bool = False,
    expected_sha256: str | None = None,
    validator_cmd: list[str] | None = None,
    verify_query: str | None = None,
) -> dict[str, Any]:
    """Preview-first, byte-pre-image-checked, atomic promotion with exact ID recall proof."""
    for name, val in (("title", title), ("claim", claim), ("evidence", evidence),
                      ("consequence", consequence), ("refute_if", refute_if)):
        if not isinstance(val, str) or not val.strip():
            raise ValueError(f"promote requires non-empty {name}")

    stamp = verified_on or date.today().isoformat()
    slug = hashlib.sha256(f"{title.strip().lower()}|{claim.strip().lower()}".encode("utf-8")).hexdigest()[:12]
    marker = f"<!-- learning:{slug} -->"
    existed = target_file.is_file()
    prior_bytes = target_file.read_bytes() if existed else b"# Learnings\n"
    prior_sha = hashlib.sha256(prior_bytes).hexdigest()
    has_bom = prior_bytes.startswith(b"\xef\xbb\xbf")
    eol = "\r\n" if b"\r\n" in prior_bytes else "\n"
    prior_text = prior_bytes.decode("utf-8-sig")

    if expected_sha256 and prior_sha != expected_sha256:
        raise RuntimeError(f"Pre-image mismatch on {target_file}: expected {expected_sha256}, found {prior_sha}")

    block = (
        f"\n## {stamp} — {title.strip()} {marker}\n"
        f"- Claim: {claim.strip()}\n"
        f"- Evidence: {evidence.strip()}\n"
        f"- Consequence: {consequence.strip()}\n"
        f"- Refute if: {refute_if.strip()}\n"
    )
    if marker in prior_text:
        return {"status": "duplicate", "learning_id": slug, "target": str(target_file)}

    if not apply:
        return {
            "status": "preview",
            "learning_id": slug,
            "target": str(target_file),
            "pre_image_sha256": prior_sha,
            "block": block.strip(),
        }

    new_text = (prior_text.rstrip() + "\n" + block).replace("\r\n", "\n").replace("\n", eol)
    new_bytes = (b"\xef\xbb\xbf" if has_bom else b"") + new_text.encode("utf-8")
    _atomic_write_bytes(target_file, new_bytes)
    try:
        if validator_cmd:
            proc = subprocess.run(validator_cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
            if proc.returncode != 0:
                raise RuntimeError(f"Validator failed (exit {proc.returncode}): {(proc.stderr or proc.stdout).strip()[:300]}")
        recall_proof = None
        if verify_query:
            recs = load_markdown_records([target_file])
            hits = search(recs, verify_query, limit=10)
            matched = next((h for h in hits if h["id"] == f"learning:{slug}" and claim.strip() in h["snippet"]), None)
            if matched is None:
                raise RuntimeError(f"Recall round-trip failed for exact learning:{slug} with query {verify_query!r}")
            recall_proof = {"query": verify_query, "exact_id": f"learning:{slug}", "locator": matched["locator"]}
        return {
            "status": "promoted",
            "learning_id": slug,
            "target": str(target_file),
            "recall_proof": recall_proof,
        }
    except Exception:
        if existed:
            _atomic_write_bytes(target_file, prior_bytes)
        else:
            target_file.unlink(missing_ok=True)
        raise


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Plain-text lexical recall and validated promote.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    pr = sub.add_parser("recall", help="Search Markdown roots and validated Dream runs")
    pr.add_argument("query")
    pr.add_argument("--root", type=Path, action="append", default=[])
    pr.add_argument("--dream-run", type=Path, action="append", default=[])
    pr.add_argument("--limit", type=int, default=8)
    pr.add_argument("--json", action="store_true")

    pp = sub.add_parser("promote", help="Preview or atomically promote an evidence-backed learning")
    pp.add_argument("--target", type=Path, required=True)
    pp.add_argument("--title", required=True)
    pp.add_argument("--claim", required=True)
    pp.add_argument("--evidence", required=True)
    pp.add_argument("--consequence", required=True)
    pp.add_argument("--refute-if", required=True)
    pp.add_argument("--apply", action="store_true", help="Write atomically (defaults to preview-only)")
    pp.add_argument("--expected-sha256", default=None)
    pp.add_argument("--verify-query", default=None)
    pp.add_argument("--json", action="store_true")

    args = parser.parse_args(argv)
    if args.cmd == "recall":
        roots = args.root or [Path.cwd()]
        recs = load_markdown_records(roots) + load_dream_records(args.dream_run)
        hits = search(recs, args.query, limit=args.limit)
        if args.json:
            print(json.dumps({"query": args.query, "indexed": len(recs), "hits": hits}, indent=2, ensure_ascii=False))
        else:
            print(f"RECALL: \"{args.query}\" ({len(hits)} hit(s) / {len(recs)} records)")
            for i, h in enumerate(hits, 1):
                print(f"  {i}. [{h['id']}] {h['title']} ({h['locator']})")
                print(f"     {h['snippet']}")
        return 0

    res = promote_learning(
        args.target, title=args.title, claim=args.claim, evidence=args.evidence,
        consequence=args.consequence, refute_if=args.refute_if,
        apply=args.apply, expected_sha256=args.expected_sha256, verify_query=args.verify_query,
    )
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
