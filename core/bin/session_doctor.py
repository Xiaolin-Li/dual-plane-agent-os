#!/usr/bin/env python3
"""Read-only settings and trace check. Findings are advisory, not a verdict on a session."""
import argparse
from collections import Counter
import json
import os
from pathlib import Path
import sys
import time

if __name__ == "__main__":
    sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hooks"))
from guardrails import HOOKS, classify_trace_event, edit_paths, short_create, tool_args


def read_object(path, issues):
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"))
        if isinstance(value, dict):
            return value
        raise ValueError("expected an object")
    except (OSError, ValueError) as exc:
        issues.append(f"{path.name}: {exc}")
        return {}


def settings_health(home):
    issues = []
    settings = read_object(home / "settings.json", issues)
    controls = {}
    for key in ("toolSearch", "contextManagementTools", "footer.showModelEffort", "footer.showContextWindow",
                "footer.showYolo", "footer.showSchedules", "subagents.maxDepth"):
        value = settings
        for part in key.split("."):
            value = value.get(part) if isinstance(value, dict) else None
        controls[key] = value
        expected = 1 if key.endswith("maxDepth") else True
        if type(value) != type(expected) or value != expected:
            issues.append(f"{key}: {json.dumps(value) if value is not None else 'missing'} (preset: {json.dumps(expected)})")
    hooks = read_object(home / "hooks/agent-os.json", issues)
    entries = hooks.get("hooks")
    def installed(event, action, matcher):
        rows = entries.get(event) if isinstance(entries, dict) else None
        return isinstance(rows, list) and any(
            isinstance(row, dict) and row.get("matcher") == matcher and row.get("type") == "command" and
            all("guardrails.py" in str(row.get(shell)) and str(row[shell]).endswith(" " + action)
                for shell in ("powershell", "bash")) for row in rows)
    disabled = settings.get("disableAllHooks") is True
    found = {event: not disabled and installed(event, *spec) for event, spec in HOOKS.items()}
    if disabled:
        issues.append("Session hooks disabled by disableAllHooks in settings.json.")
    elif not all(found.values()) or hooks.get("version") != 1:
        issues.append("Session hooks incomplete; reinstall to register guardrails.py, or keep your intentional opt-out.")
    return {"controls": controls, "hooks": found, "findings": issues}


def baseline(data):
    def count(key):
        for field in (key, key + "Tools", key + "Count", key + "ToolCount"):
            value = data.get(field)
            if type(value) is int:
                return value
            if isinstance(value, (list, dict)):
                return len(value)
        tools = data.get("tools")
        if isinstance(tools, list):
            states = [("deferred" if t["deferred"] else "loaded") if type(t.get("deferred")) is bool
                      else t.get("state", t.get("status")) for t in tools if isinstance(t, dict)]
            if len(states) == len(tools) and all(s in ("loaded", "deferred") for s in states):
                return states.count(key)
        return None  # Unknown schema, not zero tools.
    surface = data.get("surface")
    return {"loaded": count("loaded"), "deferred": count("deferred"),
            "surface": surface.partition(":")[0] if isinstance(surface, str) else None,
            "toolSearch": data.get("toolSearch", data.get("toolSearchEnabled"))}


def journal_rows(path, *, links_only=False):
    with path.open(encoding="utf-8-sig", errors="replace") as stream:
        for line in stream:
            if links_only and "session.journal_link" not in line:
                continue
            try:
                yield json.loads(line)
            except ValueError:
                yield None


def _foreign_session(archive, expected_sid):
    with archive.open(encoding="utf-8-sig", errors="replace") as stream:
        for line in stream:
            if "session.start" not in line and "session.journal_link" not in line:
                continue
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if (isinstance(ev, dict) and ev.get("checkpoint") is not True
                    and ev.get("type") in ("session.start", "session.journal_link")
                    and isinstance(data := ev.get("data"), dict)):
                sid = data.get("sessionId")
                if isinstance(sid, str) and sid != expected_sid:
                    return True
    return False


def journal_chain(path):
    paths, seen, missing = [path], {path}, []
    for _ in range(64):
        for ev in journal_rows(paths[-1], links_only=True):
            if (not isinstance(ev, dict) or ev.get("type") != "session.journal_link"
                    or ev.get("checkpoint") is True or not isinstance(data := ev.get("data"), dict)):
                continue
            if "sessionId" in data and data["sessionId"] != path.parent.name:
                continue
            prev = data.get("previousFile")
            if (isinstance(prev, str) and prev not in ("", ".", "..") and Path(prev).name == prev
                    and not any(c in prev for c in "/\\:\x00")):
                break
        else:
            break
        archive = path.parent / prev
        if archive in seen:
            break
        if archive.is_symlink() or not archive.is_file() or _foreign_session(archive, path.parent.name):
            missing.append(prev)
            break
        paths.append(archive)
        seen.add(archive)
    return paths[::-1], missing


def scan_session(path, tool_search):
    edits, issues = Counter(), []
    peak = None
    peak_ctx = None
    main_tool_calls = subagent_dispatches = 0
    compactions = post_calls = builders = verifiers = schedules = malformed = 0
    paths, missing = journal_chain(path)
    for name in missing:
        issues.append(f"Journal chain incomplete: missing predecessor {name}; totals cover available journal files only.")
    for index, journal in enumerate(paths):
        for ev in journal_rows(journal):
            if index and isinstance(ev, dict) and ev.get("checkpoint") is True:
                continue  # Its original is in a loaded predecessor. Keep copies in the oldest available file.
            if not isinstance(ev, dict) or not isinstance(ev.get("data"), dict):
                malformed += 1
                continue
            kind, data = ev.get("type"), ev["data"]
            if any(obj.get(k) for obj in (ev, data) for k in ("agentId", "agent_id")):
                continue
            classified = classify_trace_event(ev)
            if classified and classified[0] == "compacted":
                compactions += 1
            elif classified and classified[0] == "usage":
                _, inp, lim = classified
                pct = (inp / lim) * 100.0
                if peak_ctx is None or pct >= peak_ctx[0]:
                    peak_ctx = (pct, inp, lim)
            elif kind == "session.tool_baseline":
                row = baseline(data)
                if (peak is None or peak["loaded"] is None
                        or (row["loaded"] is not None and row["loaded"] >= peak["loaded"])):
                    peak = row  # Latest sample breaks ties; keep its surface and counts together.
            elif kind == "tool.execution_start":  # Do not double count requests, results or subagent events.
                name = str(data.get("toolName") or "").lower()
                main_tool_calls += 1
                subagent_dispatches += name in ("task", "agent")
                args = tool_args(data.get("arguments"))
                dispatch = (args.get("agent_type") or args.get("subagent_type")) if name in ("task", "agent") else None
                verifiers += dispatch == "clean-verifier"
                if compactions:
                    post_calls += 1
                    builders += dispatch == "deep-builder"
                edits.update(edit_paths(name, args, data.get("cwd")))
                if name == "manage_schedule" and short_create(args):
                    schedules += 1
    if peak is not None:
        if peak["loaded"] is None:
            issues.append("Tool baseline has no recognized loaded count.")
        elif peak["loaded"] > 100:
            if peak["toolSearch"] is False:
                reason = "toolSearch was off"
            elif peak["surface"] == "chat":
                reason = "chat surface loads tools eagerly"
            elif tool_search is not True:
                reason = "check toolSearch (off or missing in current settings)"
            else:
                reason = "check model surface and deferred loading"
            issues.append(f"{peak['loaded']} tools loaded: {reason}.")
    if peak_ctx is not None and peak_ctx[0] >= 75.0:
        pct, inp, lim = peak_ctx
        issues.append(f"Peak observed main request: {pct:.1f}% ({inp // 1000}K/{lim // 1000}K); "
                      f"main-agent totals: {main_tool_calls} tool starts, {subagent_dispatches} dispatch attempts.")
    if post_calls >= 100 and not builders:
        issues.append(f"Post-compaction Main sprawl: {post_calls} calls, 0 deep-builder dispatches; review the handoff.")
    if verifiers >= 3:
        issues.append(f"{verifiers} clean-verifier dispatches: check for ping-pong on the same deliverable.")
    for file, n in edits.items():
        if n >= 4:
            issues.append(f"Same-file churn: {n} Main edits to {file}; check the premise before patching.")
    if schedules:
        issues.append(f"{schedules} short-interval manage_schedule creates; prefer event-driven waits.")
    if malformed:
        issues.append(f"Skipped {malformed} malformed trace record(s).")
    return {"session": path.parent.name, "baselines": [peak] if peak is not None else [], "compactions": compactions,
            "peak_context_pct": round(peak_ctx[0], 1) if peak_ctx else None,
            "main_tool_calls": main_tool_calls, "subagent_dispatches": subagent_dispatches,
            "post_compaction_main_calls": post_calls, "post_compaction_builder_calls": builders,
            "verifier_dispatches": verifiers, "main_edits": edits, "short_schedules": schedules, "findings": issues}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--copilot-home", type=Path, default=os.environ.get("COPILOT_HOME") or Path.home() / ".copilot")
    parser.add_argument("--days", type=int, default=14)
    parser.add_argument("--roots", type=Path, nargs="*", default=[Path.cwd()])
    parser.add_argument("--max-agents-md-kb", type=float, default=8.0)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    home = args.copilot_home.expanduser()
    health = settings_health(home)
    issues, sessions, oversized = [], [], []
    cutoff = time.time() - args.days * 86400
    for path in sorted((home / "session-state").glob("*/events.jsonl")):
        try:
            if path.stat().st_mtime >= cutoff:
                sessions.append(scan_session(path, health["controls"]["toolSearch"]))
        except OSError as exc:
            issues.append(f"Unreadable trace {path}: {exc}")
    files = set()
    for root in args.roots:
        try:
            dirs = [root, *(p for p in root.iterdir() if p.name not in (".git", "node_modules") and p.is_dir())]
            files.update(d / name for d in dirs for name in ("AGENTS.md", "CLAUDE.md"))
        except OSError as exc:
            issues.append(f"Unreadable root {root}: {exc}")
    for path in sorted(files):
        try:
            if path.is_file() and (size := path.stat().st_size) > args.max_agents_md_kb * 1024:
                oversized.append({"path": str(path), "bytes": size})
                issues.append(f"Oversized instructions: {path} ({size / 1024:.1f} KB); move reference material out of always-loaded instructions.")
        except OSError as exc:
            issues.append(f"Unreadable instructions {path}: {exc}")
    if args.json:
        print(json.dumps({"settings": health, "sessions": sessions, "oversized_instructions": oversized,
                          "findings": issues}, indent=2, allow_nan=False))
    else:
        print(f"Session doctor | {home} | {len(sessions)} recent session(s), {args.days} days")
        notes = health["findings"] + [f"{s['session']}: {f}" for s in sessions for f in s["findings"]] + issues
        print("\n".join(f"- {note}" for note in notes) or "No advisories.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
