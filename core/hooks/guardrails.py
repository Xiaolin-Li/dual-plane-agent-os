#!/usr/bin/env python3
"""Quiet, fail-open session hooks. Only the schedule brake requests permission."""
import argparse
from contextlib import contextmanager, suppress
import json
import os
from pathlib import Path
import re
import sys
import time

ANCHOR = ("[agent-os post-compaction anchor] Context was just compacted (summaries drop most fine details). Before editing or starting loops:\n"
          "(1) re-read your active 1-page SPINE.md or living spec invariants;\n"
          "(2) keep heavy build/test/deploy loops in #2 deep-builder;\n"
          '(3) if a major milestone already landed and you are shifting tracks, update the spec and give the user a ready-to-paste 1-line handoff command (`chief -i "Read <spec> and ..."`).')
BRAKE = ("Short-interval recurring schedule (<=15m) replays full session context every tick. For PRs/CI/builds prefer "
         "event-driven polling (watch_delta.py, async shell, or PR watch tools), or approve if you explicitly want a recurring reminder.")
HOOKS = {"preCompact": ("pre-compact", None), "userPromptSubmitted": ("user-prompt", None),
         "preToolUse": ("pre-tool", "manage_schedule"), "postToolUse": ("post-tool", "edit|apply_patch|task")}
EVENTS = {**{k.lower(): v[0] for k, v in HOOKS.items()}, "userpromptsubmit": "user-prompt"}
UNITS = {"s": 1, "sec": 1, "m": 60, "min": 60, "h": 3600, "hr": 3600, "d": 86400, "day": 86400}


def tool_args(raw):
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return {"input": raw}  # Freeform apply_patch
    return raw if isinstance(raw, dict) else {"input": raw}


def edit_paths(name, args, cwd=""):
    if name not in ("edit", "apply_patch"):
        return []
    paths = []
    if name == "apply_patch":
        patch = args.get("input") or args.get("patch")
        if isinstance(patch, str):
            paths = [p.strip() for p in re.findall(r"^\*\*\* (?:Update|Add|Delete) File: ([^\r\n]+)", patch, re.M)]
    if not paths:
        paths = [args.get("path") or args.get("file_path")]
    base = cwd if isinstance(cwd, str) else ""
    return list(dict.fromkeys(os.path.normcase(os.path.normpath(os.path.join(base, p)))
                              for p in paths if isinstance(p, str) and p))


def cron_ticks(field, low, high):
    ticks = set()
    for item in field.split(","):
        match = re.fullmatch(r"(\*|\d{1,2}(?:-\d{1,2})?)(?:/([1-9]\d*))?", item)
        if not match:
            return set()
        span, step = match.groups()
        limits = [low, high] if span == "*" else list(map(int, span.split("-")))
        if not low <= limits[0] <= limits[-1] <= high or (step and len(limits) == 1):
            return set()
        ticks.update(range(limits[0], limits[-1] + 1, int(step or 1)))
    return ticks


def short_create(args):
    if args.get("action") != "create":
        return False
    if "interval" in args:
        m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(sec|min|hr|day|[smhd])", str(args["interval"]).strip(), re.I)
        return bool(m and 0 < float(m[1]) * UNITS[m[2].lower()] <= 900)
    fields = str(args.get("cron", "")).lower().split()
    if len(fields) != 5:
        return False
    for index, names, first in ((3, "jan feb mar apr may jun jul aug sep oct nov dec", 1),
                                (4, "sun mon tue wed thu fri sat", 0)):
        for i, name in enumerate(names.split(), first):
            fields[index] = fields[index].replace(name, str(i))
    hours = cron_ticks(fields[1], 0, 23)
    if not hours or not all(cron_ticks(f, a, b) for f, (a, b) in zip(fields[2:], ((1, 31), (1, 12), (0, 7)))):
        return False
    minutes = sorted(cron_ticks(fields[0], 0, 59))
    if len(minutes) < 2:
        return False
    gaps = [b - a for a, b in zip(minutes, minutes[1:])]
    if any((h + 1) % 24 in hours for h in hours):
        gaps.append((minutes[0] + 60) - minutes[-1])
    return min(gaps) <= 15


@contextmanager
def session_lock(root, sid):
    # Parallel post-tool processes must not lose increments. Never wait out the hook timeout.
    root.mkdir(parents=True, exist_ok=True)
    lock = root / f".session-{sid}.lock"
    deadline = time.monotonic() + 2.0
    delay = .01
    while True:
        try:
            lock.mkdir()
            break
        except FileExistsError:
            with suppress(FileNotFoundError):
                if time.time() - lock.stat().st_mtime > 30:
                    lock.rmdir()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("busy session")
            time.sleep(min(delay, remaining))
            delay = min(delay * 2, .1)
    try:
        yield
    finally:
        lock.rmdir()


def prune(root):
    cutoff = time.time() - 7 * 86400
    for pattern in ("compacted-*.flag", "session-*.json"):
        for path in root.glob(pattern):
            with suppress(OSError):
                if path.stat().st_mtime < cutoff:
                    path.unlink()


def hook_output(ev, event_name, **fields):
    if ("hook_event_name" in ev or "tool_name" in ev
            or ("session_id" in ev and "sessionId" not in ev and "toolName" not in ev)):
        return {"hookSpecificOutput": {"hookEventName": event_name, **fields}}
    return fields


def _as_int(val):
    return val if isinstance(val, int) and not isinstance(val, bool) else None


def read_state(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def summary_count(workspace):
    with suppress(OSError, UnicodeError):
        yaml = workspace.read_text(encoding="utf-8-sig")
        match = re.search(r"(?m)^[ \t]*summary_count:[ \t]*(\d+)[ \t]*(?:#[^\n]*)?\r?$", yaml)
        if match:
            return int(match[1])


def handle(event, ev, root):
    name = str(ev.get("toolName") or ev.get("tool_name") or "").lower()
    args = tool_args(ev.get("toolArgs", ev.get("tool_input")))
    if event == "pre-tool":
        if name == "manage_schedule" and short_create(args):
            return hook_output(ev, "PreToolUse", permissionDecision="ask", permissionDecisionReason=BRAKE)
        return
    sid = ev.get("sessionId") or ev.get("session_id")
    if not isinstance(sid, str) or not re.fullmatch(r"[a-zA-Z0-9_-][a-zA-Z0-9._-]{0,127}", sid):
        return  # No shared "unknown" session; never use an input path as the session ID.
    flag, path = root / f"compacted-{sid}.flag", root / f"session-{sid}.json"
    if event in ("pre-compact", "user-prompt"):
        cp = Path(os.environ.get("COPILOT_HOME") or Path.home() / ".copilot").expanduser()
        workspace = cp / "session-state" / sid / "workspace.yaml"
        if event == "user-prompt" and not workspace.is_file() and not flag.is_file():
            return
    elif event == "post-tool":
        if os.environ.get("AGENT_OS_ROLE") == "builder" or ev.get("agentId") or ev.get("agent_id"):
            return
        files = edit_paths(name, args, ev.get("cwd"))
        role = args.get("agent_type") or args.get("subagent_type")
        if not files and not (name in ("task", "agent") and role == "clean-verifier" and args.get("mode") != "background"):
            return
    else:
        return
    with session_lock(root, sid):
        if event == "pre-compact":
            flag.write_text(json.dumps({"summary_count": summary_count(workspace)}), encoding="ascii")
            prune(root)
            return
        state = read_state(path)
        note = None
        if event == "user-prompt":
            count = summary_count(workspace)
            last = _as_int(state.get("summary_count"))
            if flag.is_file():
                before = _as_int(read_state(flag).get("summary_count"))
                known = [n for n in (before, last) if n is not None]
                if known:
                    expected = max(known) + 1
                    state["summary_count"] = max(count or 0, expected)
                    state["pending_summary_bump"] = count is None or count < expected
                else:
                    state["summary_count"] = count
                    state["pending_summary_bump"] = count is None
                note = ANCHOR
            else:
                pending = bool(state.get("pending_summary_bump", False))
                if count is None:
                    return
                if pending and last is None:
                    last = max(1, count)
                if (pending and count < last) or (not pending and count == last):
                    return
                if last is not None and count > last:
                    note = ANCHOR
                state["summary_count"] = count
                state.pop("pending_summary_bump", None)
        elif files:
            edits = state.get("edits") if isinstance(state.get("edits"), dict) else {}
            state["edits"] = edits
            notices = []
            for file in files:
                prev = _as_int(edits.get(file)) or 0
                n = edits[file] = prev + 1
                if n % 4 == 0:
                    notices.append(f"[agent-os churn check] You have edited {Path(file).name} {n} times in #1 during this session. "
                                   "Pause before another local patch: verify the factual premise against primary evidence, check whole-system "
                                   "invariants, defend the current design with evidence if already sound, or hand the build/test loop to #2 deep-builder.")
            note = "\n".join(notices)
        else:
            prev = _as_int(state.get("verifier_passes")) or 0
            n = state["verifier_passes"] = prev + 1
            if n >= 3:
                note = (f"[agent-os convergence check] Completed {n} clean-verifier runs in this session. For the same deliverable and "
                        "acceptance criteria, Pass 2 closes named defects and unresolved disagreement escalates to the human. "
                        "Confirm this is a distinct deliverable or explicit scope change rather than a ping-pong loop.")
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state), encoding="utf-8")
        tmp.replace(path)
        if event == "user-prompt":
            flag.unlink(missing_ok=True)
        prune(root)
        if note:
            return hook_output(ev, "UserPromptSubmit" if event == "user-prompt" else "PostToolUse", additionalContext=note)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("event", nargs="?")
    parser.add_argument("--state-dir", type=Path)
    cli = parser.parse_args()
    try:
        ev = json.load(sys.stdin)
        event = cli.event or next((ev[k] for k in ("hook_event_name", "hookEventName", "event", "eventType", "eventName", "type")
                                   if isinstance(ev.get(k), str)), "")
        result = handle(EVENTS.get(event.replace("_", "").lower(), event), ev, cli.state_dir or
                        Path(os.environ.get("AGENT_OS_STATE_DIR") or Path.home() / ".agent-os/state"))
        if result:
            print(json.dumps(result))
    except Exception:
        pass  # Hook boundary: malformed input, inaccessible state, or an unexpected error must allow the turn.
