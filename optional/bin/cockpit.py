#!/usr/bin/env python3
"""Unified Mission & Deliverable Cockpit for Dual-Plane Agent OS (stdlib only).

Scans workspace roots for Dual-Plane `.work/{brief,receipt,verdict}.json` missions,
project `SPINE.md` / `DELIVERABLES.md` files, recent HTML deliverables, watchdog
delta states, and optional Copilot CLI `session-store.db` model-routing telemetry.
Outputs concise CLI text, JSON, or a self-contained light-theme HTML cockpit board.
"""

from __future__ import annotations

import argparse
import html
import json
import os
import pathlib
import sqlite3
import sys
from datetime import datetime, timedelta, timezone

CORE_DIR = pathlib.Path(__file__).resolve().parents[1]
if CORE_DIR.name == "optional":
    CORE_DIR = CORE_DIR.parent / "core"
sys.path.insert(0, str(CORE_DIR / "verifiers"))
import check_artifact  # noqa: E402

SKIP_DIRS = {
    ".git",
    "node_modules",
    "__pycache__",
    "_quarantine",
    "_wt",
    "_backups",
    ".venv",
    "venv",
    "dist",
    "build",
    "bin",
    "obj",
}


def _read_json_safe(path: pathlib.Path) -> dict | None:
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _first_heading_or_line(path: pathlib.Path) -> str:
    try:
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            s = line.strip().lstrip("#").strip()
            if s:
                return s[:120]
    except Exception:
        pass
    return path.name


def scan_workspace(
    roots: list[pathlib.Path],
    *,
    days: int = 14,
    sessions_db: pathlib.Path | None = None,
) -> dict[str, object]:
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(days=days)

    missions: list[dict[str, object]] = []
    spines: list[dict[str, object]] = []
    deliverables: list[dict[str, object]] = []
    watches: list[dict[str, object]] = []

    for root in roots:
        if not root.exists():
            continue
        for dirpath, dirnames, filenames in os.walk(root):
            cur = pathlib.Path(dirpath)
            rel_depth = len(cur.relative_to(root).parts) if cur != root else 0
            # Prune heavy or archived trees and bound walk depth to 3 levels for speed
            dirnames[:] = [
                d
                for d in dirnames
                if d not in SKIP_DIRS
                and (d == ".work" or not d.startswith("."))
                and rel_depth < 3
            ]

            if cur.name == ".work":
                if {"brief.json", "receipt.json", "verdict.json"}.intersection(filenames):
                    evidence = check_artifact.evaluate_evidence(cur)
                    mtime = max(
                        (
                            (cur / fn).stat().st_mtime
                            for fn in ("brief.json", "receipt.json", "verdict.json")
                            if (cur / fn).exists()
                        ),
                        default=cur.stat().st_mtime,
                    )
                    missions.append(
                        {
                            "project": cur.parent.name,
                            "path": str(cur.parent),
                            **evidence,
                            "mission_id": evidence["mission_id"] or cur.parent.name,
                            "outcome": evidence["outcome"] or "—",
                            "round": evidence["round"] or 0,
                            "builder_status": evidence["builder_status"] or "pending",
                            "verdict": evidence["verdict"] or "unverified",
                            "updated_utc": datetime.fromtimestamp(
                                mtime, tz=timezone.utc
                            ).strftime("%Y-%m-%d %H:%M"),
                        }
                    )
                for fn in filenames:
                    if fn.startswith("watch") and fn.endswith(".json"):
                        wd = _read_json_safe(cur / fn)
                        if wd and "fingerprint" in wd:
                            watches.append(
                                {
                                    "name": f"{cur.parent.name}/{fn}",
                                    "checked_utc": wd.get("checked_utc", "—"),
                                    "last_changed_utc": wd.get("last_changed_utc") or "—",
                                    "fingerprint": str(wd.get("fingerprint", ""))[:12],
                                }
                            )
                continue

            for fn in filenames:
                fp = cur / fn
                if fn in ("SPINE.md", "DELIVERABLES.md"):
                    mtime_dt = datetime.fromtimestamp(fp.stat().st_mtime, tz=timezone.utc)
                    spines.append(
                        {
                            "project": cur.name,
                            "kind": fn,
                            "title": _first_heading_or_line(fp),
                            "path": str(fp),
                            "updated_utc": mtime_dt.strftime("%Y-%m-%d %H:%M"),
                        }
                    )
                elif fn.endswith(".html") and not fn.endswith(".template.html"):
                    mtime_dt = datetime.fromtimestamp(fp.stat().st_mtime, tz=timezone.utc)
                    if mtime_dt >= cutoff:
                        deliverables.append(
                            {
                                "project": cur.name,
                                "name": fn,
                                "path": str(fp),
                                "uri": fp.resolve().as_uri(),
                                "updated_utc": mtime_dt.strftime("%Y-%m-%d %H:%M"),
                                "size_kb": round(fp.stat().st_size / 1024, 1),
                            }
                        )

    # Check ~/.agent-os/state/*.json watches too
    state_dir = pathlib.Path.home() / ".agent-os" / "state"
    if state_dir.exists():
        for wf in sorted(state_dir.glob("*.json")):
            wd = _read_json_safe(wf)
            if wd and "fingerprint" in wd:
                watches.append(
                    {
                        "name": wf.name,
                        "checked_utc": wd.get("checked_utc", "—"),
                        "last_changed_utc": wd.get("last_changed_utc") or "—",
                        "fingerprint": str(wd.get("fingerprint", ""))[:12],
                    }
                )

    deliverables.sort(key=lambda x: str(x["updated_utc"]), reverse=True)
    missions.sort(key=lambda x: str(x["updated_utc"]), reverse=True)
    spines.sort(key=lambda x: str(x["updated_utc"]), reverse=True)

    telemetry: list[dict[str, object]] = []
    if sessions_db and sessions_db.exists():
        try:
            conn = sqlite3.connect(str(sessions_db))
            rows = conn.execute(
                """
                SELECT model, COALESCE(reasoning_effort, 'default') AS eff,
                       COUNT(*) AS calls,
                       SUM(CASE WHEN agent_id IS NOT NULL THEN 1 ELSE 0 END) AS sub_calls
                FROM assistant_usage_events
                WHERE substr(created_at, 1, 10) >= date('now', '-7 days')
                GROUP BY model, eff
                ORDER BY calls DESC
                LIMIT 10
                """
            ).fetchall()
            conn.close()
            for model, eff, calls, sub_calls in rows:
                telemetry.append(
                    {
                        "model": model,
                        "effort": eff,
                        "calls": calls,
                        "subagent_calls": sub_calls,
                    }
                )
        except Exception:
            pass

    return {
        "generated_utc": now.strftime("%Y-%m-%d %H:%M UTC"),
        "roots": [str(r) for r in roots],
        "missions": missions,
        "spines": spines,
        "deliverables": deliverables[:30],
        "watches": watches,
        "telemetry_7d": telemetry,
    }


def render_html_cockpit(data: dict[str, object]) -> str:
    esc = html.escape
    missions = data["missions"]
    spines = data["spines"]
    deliverables = data["deliverables"]
    watches = data["watches"]
    telemetry = data["telemetry_7d"]

    mission_rows = ""
    if missions:
        for m in missions:
            v = str(m["verdict"])
            badge_cls = (
                "pill-ok"
                if m["state"] == "verified" and m["binding"] == "content_bound" and m["checked_files"]
                else "pill-warn"
                if m["state"] in ("verified", "review_pending", "completed", "partial", "missing")
                else "pill-bad"
            )
            binding_note = {
                "declared_only": "Legacy: declared fields only",
                "partially_bound": "Partial binding: a handoff hash is missing",
            }.get(m["binding"])
            if m["state"] == "verified" and not m["checked_files"]:
                binding_note = binding_note or "Records only: no required files checked"
            if m["checked_files"]:
                v += f" · {len(m['checked_files'])} file(s) matched"
            binding_warning = f"<br><span class='pill pill-warn'>{binding_note}</span>" if binding_note else ""
            if m["reasons"]:
                binding_warning += f"<br>{esc('; '.join(m['reasons']))}"
            defects_suffix = f" ({m['defects']} defects)" if m["defects"] else ""
            mission_rows += (
                f"<tr><td><strong>{esc(str(m['project']))}</strong><br>"
                f"<code>{esc(str(m['mission_id']))}</code></td>"
                f"<td>{esc(str(m['outcome']))}</td>"
                f"<td>R{m['round']} · {esc(str(m['state']))}</td>"
                f"<td><span class='pill {badge_cls}'>{esc(v)}</span>{defects_suffix}{binding_warning}</td>"
                f"<td>{esc(str(m['updated_utc']))}</td></tr>"
            )
    else:
        mission_rows = "<tr><td colspan='5' class='muted'>No .work/brief.json missions found in scanned roots yet.</td></tr>"

    deliv_rows = ""
    if deliverables:
        for d in deliverables:
            deliv_rows += (
                f"<tr><td><strong>{esc(str(d['project']))}</strong></td>"
                f"<td><a href='{esc(str(d['uri']))}'>{esc(str(d['name']))}</a></td>"
                f"<td>{d['size_kb']} KB</td>"
                f"<td>{esc(str(d['updated_utc']))}</td></tr>"
            )
    else:
        deliv_rows = "<tr><td colspan='4' class='muted'>No recent HTML deliverables found in the scan window.</td></tr>"

    spine_rows = ""
    if spines:
        for s in spines:
            spine_rows += (
                f"<tr><td><strong>{esc(str(s['project']))}</strong></td>"
                f"<td><code>{esc(str(s['kind']))}</code></td>"
                f"<td>{esc(str(s['title']))}</td>"
                f"<td>{esc(str(s['updated_utc']))}</td></tr>"
            )
    else:
        spine_rows = "<tr><td colspan='4' class='muted'>No SPINE.md or DELIVERABLES.md files indexed yet.</td></tr>"

    telem_rows = ""
    if telemetry:
        for t in telemetry:
            telem_rows += (
                f"<tr><td><code>{esc(str(t['model']))}</code></td>"
                f"<td>{esc(str(t['effort']))}</td>"
                f"<td>{t['calls']}</td>"
                f"<td>{t['subagent_calls']}</td></tr>"
            )
    else:
        telem_rows = "<tr><td colspan='4' class='muted'>No local session-store.db telemetry available.</td></tr>"

    watch_rows = ""
    if watches:
        for w in watches:
            watch_rows += (
                f"<tr><td><code>{esc(str(w['name']))}</code></td>"
                f"<td><code>{esc(str(w['fingerprint']))}</code></td>"
                f"<td>{esc(str(w['checked_utc']))}</td>"
                f"<td>{esc(str(w['last_changed_utc']))}</td></tr>"
            )
    else:
        watch_rows = "<tr><td colspan='4' class='muted'>No watch_delta state files recorded yet.</td></tr>"

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Dual-Plane Agent OS — Mission &amp; Deliverable Cockpit</title>
<style>
  :root {{
    --bg: #FAF9F6; --surface: #FFFFFF; --alt: #F3F1EC; --border: #E5E2D9;
    --ink: #18181B; --muted: #6B7280; --p1: #3730A3; --ok: #047857;
    --ok-bg: #ECFDF5; --warn: #B45309; --warn-bg: #FFFBEB; --bad: #B91C1C; --bad-bg: #FEF2F2;
  }}
  * {{ box-sizing: border-box; }}
  body {{ margin: 0; background: var(--bg); color: var(--ink); font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; font-size: 15px; line-height: 1.55; }}
  .wrap {{ max-width: 1040px; margin: 0 auto; padding: 32px 24px 72px; }}
  header {{ display: flex; flex-wrap: wrap; justify-content: space-between; align-items: baseline; gap: 12px; border-bottom: 1px solid var(--border); padding-bottom: 14px; margin-bottom: 22px; }}
  h1 {{ margin: 0; font-size: 24px; letter-spacing: -0.02em; }}
  .meta {{ font-size: 13px; color: var(--muted); }}
  nav {{ display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 20px; }}
  nav a {{ text-decoration: none; font-size: 13px; font-weight: 600; color: var(--p1); background: #EEF2FF; padding: 5px 11px; border-radius: 7px; }}
  .kpis {{ display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 12px; margin-bottom: 26px; }}
  .kpi {{ background: var(--surface); border: 1px solid var(--border); border-radius: 10px; padding: 14px 16px; }}
  .kpi b {{ display: block; font-size: 24px; font-family: Consolas, monospace; }}
  .kpi span {{ font-size: 12.5px; color: var(--muted); }}
  section {{ margin-bottom: 30px; }}
  h2 {{ font-size: 17px; margin: 0 0 10px; }}
  .card {{ background: var(--surface); border: 1px solid var(--border); border-radius: 12px; overflow-x: auto; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 13.8px; }}
  th, td {{ text-align: left; padding: 10px 13px; border-bottom: 1px solid var(--border); vertical-align: top; }}
  th {{ background: var(--alt); font-size: 11.5px; text-transform: uppercase; letter-spacing: 0.05em; color: #4B5563; }}
  tr:last-child td {{ border-bottom: none; }}
  code {{ font-family: Consolas, monospace; font-size: 0.88em; background: #EFECE5; padding: 1px 5px; border-radius: 4px; }}
  a {{ color: var(--p1); }}
  .muted {{ color: var(--muted); }}
  .pill {{ display: inline-block; padding: 2px 9px; border-radius: 999px; font-size: 11.5px; font-weight: 700; }}
  .pill-ok {{ background: var(--ok-bg); color: var(--ok); }}
  .pill-warn {{ background: var(--warn-bg); color: var(--warn); }}
  .pill-bad {{ background: var(--bad-bg); color: var(--bad); }}
  @media (max-width: 720px) {{ .kpis {{ grid-template-columns: repeat(2, 1fr); }} }}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <h1>Dual-Plane Mission &amp; Deliverable Cockpit</h1>
    <div class="meta">Updated {esc(str(data['generated_utc']))} · Scanned: {esc(', '.join(data['roots']))}</div>
  </header>
  <nav>
    <a href="#missions">Active Missions</a>
    <a href="#deliverables">Recent Deliverables</a>
    <a href="#spines">Project Spines</a>
    <a href="#telemetry">7d Model Routing</a>
    <a href="#watches">Zero-Spin Watches</a>
  </nav>

  <div class="kpis">
    <div class="kpi"><b>{len(missions)}</b><span>Tracked .work Missions</span></div>
    <div class="kpi"><b>{len(deliverables)}</b><span>Recent HTML Deliverables</span></div>
    <div class="kpi"><b>{len(spines)}</b><span>Project Spines / Indexes</span></div>
    <div class="kpi"><b>{len(watches)}</b><span>Delta Watchdogs</span></div>
  </div>

  <section id="missions">
    <h2>Active Dual-Plane Missions (.work/brief → receipt → verdict)</h2>
    <div class="card"><table>
      <thead><tr><th>Project / ID</th><th>Outcome</th><th>Evidence state</th><th>Verifier Verdict</th><th>Updated</th></tr></thead>
      <tbody>{mission_rows}</tbody>
    </table></div>
  </section>

  <section id="deliverables">
    <h2>Recent HTML Deliverables</h2>
    <div class="card"><table>
      <thead><tr><th>Project</th><th>Deliverable</th><th>Size</th><th>Modified (UTC)</th></tr></thead>
      <tbody>{deliv_rows}</tbody>
    </table></div>
  </section>

  <section id="spines">
    <h2>Project Spines &amp; Deliverable Indexes</h2>
    <div class="card"><table>
      <thead><tr><th>Project</th><th>File</th><th>Headline</th><th>Updated</th></tr></thead>
      <tbody>{spine_rows}</tbody>
    </table></div>
  </section>

  <section id="telemetry">
    <h2>Last-7-Day Model &amp; Subagent Routing Mix</h2>
    <div class="card"><table>
      <thead><tr><th>Model</th><th>Effort</th><th>Total Calls</th><th>Subagent Calls</th></tr></thead>
      <tbody>{telem_rows}</tbody>
    </table></div>
  </section>

  <section id="watches">
    <h2>Zero-Spin Event Watchdogs</h2>
    <div class="card"><table>
      <thead><tr><th>Watch</th><th>Fingerprint</th><th>Last Checked</th><th>Last Delta</th></tr></thead>
      <tbody>{watch_rows}</tbody>
    </table></div>
  </section>
</div>
</body>
</html>
"""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build a live Mission & Deliverable Cockpit.")
    parser.add_argument("--roots", nargs="+", type=pathlib.Path, default=[pathlib.Path.cwd()])
    parser.add_argument("--days", type=int, default=14)
    parser.add_argument(
        "--sessions-db",
        type=pathlib.Path,
        default=pathlib.Path(os.environ.get("COPILOT_HOME") or pathlib.Path.home() / ".copilot").expanduser() / "session-store.db",
    )
    parser.add_argument("--html", type=pathlib.Path, default=None, help="Write standalone light-theme HTML board to path.")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    data = scan_workspace(args.roots, days=args.days, sessions_db=args.sessions_db)
    if args.html:
        args.html.parent.mkdir(parents=True, exist_ok=True)
        args.html.write_text(render_html_cockpit(data), encoding="utf-8")
        print(f"Wrote cockpit HTML -> {args.html}")
    elif args.json:
        print(json.dumps(data, indent=2))
    else:
        print(
            f"Cockpit ({data['generated_utc']}): missions={len(data['missions'])}, "
            f"deliverables={len(data['deliverables'])}, spines={len(data['spines'])}, watches={len(data['watches'])}"
        )
        for m in data["missions"][:8]:
            print(f"  [MISSION] {m['project']} ({m['mission_id']}): {m['state']} / {m['verdict']} "
                  f"(binding: {m['binding']}) — {m['outcome']}")
        for d in data["deliverables"][:8]:
            print(f"  [HTML]    {d['project']}/{d['name']} ({d['updated_utc']})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
