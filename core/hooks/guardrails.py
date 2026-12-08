#!/usr/bin/env python3
"""Quiet, fail-open session hooks. Only the schedule brake requests permission."""
import argparse
from contextlib import contextmanager, suppress
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sys
import time

ANCHOR = ("[agent-os post-compaction anchor] Before editing or starting another loop:\n"
          "(1) re-read the active 1-page SPINE.md or living spec;\n"
          "(2) isolate heavy read/search sweeps in source-scout and build/test loops in #2 deep-builder;\n"
          '(3) when shifting tracks, write a 1-page handoff file on disk and give the user one short line: `chief -i "Read <path> and ..."`.')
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


def prune(root, cp=None):
    cutoff = time.time() - 7 * 86400
    for prefix, suffix in (("compacted-", ".flag"), ("session-", ".json")):
        for path in root.glob(f"{prefix}*{suffix}"):
            with suppress(OSError):
                if path.stat().st_mtime >= cutoff:
                    continue
                sid = path.name[len(prefix):-len(suffix)]
                if cp is not None and sid not in ("", ".", ".."):
                    session = cp / "session-state" / sid
                    if any(p.is_file() and p.stat().st_mtime >= cutoff
                           for p in (session / "events.jsonl", session / "workspace.yaml")):
                        continue
                path.unlink()


def hook_output(ev, event_name, **fields):
    if ("hook_event_name" in ev or "tool_name" in ev
            or ("session_id" in ev and "sessionId" not in ev and "toolName" not in ev)):
        return {"hookSpecificOutput": {"hookEventName": event_name, **fields}}
    return fields


def _as_int(val):
    return val if isinstance(val, int) and not isinstance(val, bool) else None


MAX_TOKENS = 10**9


def classify_trace_event(ev):
    if not isinstance(ev, dict) or not isinstance(data := ev.get("data"), dict):
        return None
    if any(obj.get("agentId") or obj.get("agent_id") for obj in (ev, data)):
        return None
    if ev.get("type") == "session.context_cleared":
        return ("cleared", None, None)
    if ev.get("type") == "session.compaction_complete":
        if data.get("success") is True and data.get("outcome") in (None, "applied"):
            return ("compacted", None, None)
        if data.get("success") is False or data.get("outcome") not in (None, "applied"):
            return ("compaction_failed", None, None)
    elif ev.get("type") == "session.usage_record":
        usage = data.get("usage")
        if isinstance(usage, dict) and usage.get("interactionType") == "conversation-agent":
            inp, lim = _as_int(usage.get("inputTokens")), _as_int(usage.get("maxPromptTokens"))
            if inp is not None and 0 < inp <= MAX_TOKENS and lim is not None and 0 < lim <= MAX_TOKENS:
                pct = (inp / lim) * 100.0
                if math.isfinite(pct) and 0 < pct <= 1000.0:
                    return ("usage", inp, lim)
            return ("usage_unknown", None, None)
    return None


def file_fingerprint(path, pos):
    if pos > 0:
        with suppress(OSError):
            st = path.stat()
            with path.open("rb") as stream:
                digest = hashlib.sha256(f"{st.st_dev}:{st.st_ino}:{pos}:".encode())
                if pos <= 65536:
                    data = stream.read(pos)
                    if len(data) != pos:
                        return None
                    digest.update(data)
                else:
                    for offset in (0, pos // 3, (2 * pos) // 3, pos - 256):
                        stream.seek(offset)
                        chunk = stream.read(256)
                        if len(chunk) != 256:
                            return None
                        digest.update(b"\x00" + chunk)
                return digest.hexdigest()[:16]


def set_cursor(state, events, pos):
    state["context_seen_pos"] = pos
    if pos > 0:
        state["context_seen_fp"] = file_fingerprint(events, pos)
    else:
        state.pop("context_seen_fp", None)


def _reverse_lines(stream, stop, end, chunk_size, deadline=None):
    """Yield complete JSONL lines with exclusive file offsets, including LF when present."""
    line_end = end
    carry = []  # Rightmost fragment first. Join once even for a multi-MB line.
    while end > stop:
        if deadline is not None and time.monotonic() > deadline:
            return
        start = max(stop, end - chunk_size)
        stream.seek(start)
        buf = stream.read(end - start)
        if len(buf) != end - start:
            raise OSError("journal shortened during scan")
        end = start
        hi = len(buf)
        while (nl := buf.rfind(b"\n", 0, hi)) >= 0:
            if carry:
                carry.append(buf[nl + 1:hi])
                yield b"".join(reversed(carry)), line_end
                carry.clear()
            elif nl + 1 < hi:
                yield buf[nl + 1:hi], line_end
            line_end, hi = start + nl + 1, nl
        if hi:
            carry.append(buf[:hi])
    if carry:
        if stop:
            stream.seek(stop - 1)
            if stream.read(1) != b"\n":
                return  # The leftmost line was cut by the cursor or byte ceiling.
        yield b"".join(reversed(carry)), line_end


def _trace_records(lines, *, include_usage=True):
    for line, line_end in lines:
        if (b"session.compaction_complete" not in line and b"session.context_cleared" not in line
                and not (include_usage and b"session.usage_record" in line)):
            continue
        try:
            record = classify_trace_event(json.loads(line))
        except ValueError:
            continue
        if record:
            yield record, line_end


@contextmanager
def _journal_tail(path, floor_pos, floor_fp, max_bytes, chunk_size, max_seconds=None):
    size = path.stat().st_size
    reset = floor_pos > 0 and (size < floor_pos or floor_fp is None or file_fingerprint(path, floor_pos) != floor_fp)
    base = 0 if reset else floor_pos
    stop = max(0, base, size - max_bytes) if max_bytes is not None else max(0, base)
    if stop >= size:
        yield iter(()), reset, size
        return
    deadline = (time.monotonic() + max_seconds) if max_seconds is not None else None
    with path.open("rb") as stream:
        yield _reverse_lines(stream, stop, size, chunk_size, deadline=deadline), reset, size


def _latest_window(lines, include_failed=False):
    for (kind, _, _), pos in _trace_records(lines, include_usage=False):
        if kind in ("compacted", "cleared") or (include_failed and kind == "compaction_failed"):
            return kind, pos
    return None, None


CHUNK_SIZE = 512 * 1024
MAX_SCAN_BYTES = None
MAX_SCAN_SEC = 1.5


def scan_context_delta(events_path, floor_pos=0, floor_fp=None, need_reset_scan=False,
                       max_bytes=MAX_SCAN_BYTES, chunk_size=CHUNK_SIZE, *, reconcile_window=False):
    """Newest main sample and any intervening reset within one bounded journal snapshot."""
    if chunk_size <= 0:
        raise ValueError("chunk_size must be positive")
    try:
        with _journal_tail(events_path, floor_pos, floor_fp, max_bytes, chunk_size, MAX_SCAN_SEC) as (lines, reset, _):
            delta = {"file_reset": reset, "window_reset": None, "reset_pos": None,
                     "hysteresis_reset": False, "usage": None, "usage_pos": None}
            for record, pos in _trace_records(lines):
                kind, inp, lim = record
                if kind in ("compacted", "cleared"):
                    delta["window_reset"], delta["reset_pos"] = kind, pos
                    break
                if kind not in ("usage", "usage_unknown"):
                    continue
                if delta["usage"] is None:
                    delta["usage"], delta["usage_pos"] = record, pos
                    if not need_reset_scan:
                        break
                elif kind == "usage" and (inp / lim) * 100.0 < 50.0:
                    delta["hysteresis_reset"] = True
                    break
            # The budget decision can stop at usage. A prompt also needs to account for
            # a completion before that sample. Resume the same iterator, never reread the tail.
            if reconcile_window and delta["window_reset"] is None:
                delta["window_reset"], delta["reset_pos"] = _latest_window(lines)
            return delta
    except OSError:
        return None


def completion_since(events, pos, fp, *, include_failed=False):
    """Return the newest window boundary and its cursor, or the end of the scanned snapshot."""
    with suppress(OSError), _journal_tail(events, pos or 0, fp, MAX_SCAN_BYTES, CHUNK_SIZE, MAX_SCAN_SEC) as (lines, _, size):
        kind, end = _latest_window(lines, include_failed)
        return kind, end if kind in ("compacted", "cleared") else size
    return None, None


def context_notice(stage, pct, inp, lim, is_builder=False):
    tokens = "/".join(f"{n // 1000}K" if n >= 1000 else str(n) for n in (inp, lim))
    sample = f"Last main request used ~{pct:.0f}% ({tokens})"
    if stage == 60:
        advice = ("Keep context lean: prefer targeted reads/commands over dumping large raw logs, and checkpoint verified progress to disk."
                  if is_builder else
                  "Protect #1 context from heavy raw I/O: isolate large read/telemetry/log/search sweeps in source-scout "
                  "(returning bounded findings and locators) and multi-file build/test loops in #2 deep-builder; checkpoint verified progress to disk.")
        return f"[agent-os context budget] {sample}. {advice}"
    restart = " for a clean restart" if is_builder else ' and give the user a short 1-line command (`chief -i "Read <path> and ..."`)'
    return (f"[agent-os context handoff] {sample} — approaching auto-compaction. Before starting another large loop, "
            f"write a 1-page handoff file on disk (SPINE.md or a full readable path){restart}, "
            "or save private checkpoint.md via session_artifacts and call new_context.")


def mark_expected_summary(state, count, *, flag_data=None):
    last = _as_int(state.get("summary_count"))
    # A flag has a *before* snapshot. Without any baseline, a count already
    # visible at its prompt is the observed result, not a promise of count + 1.
    before = _as_int(flag_data.get("summary_count")) if flag_data is not None else count
    prior = [n for n in (before, last) if n is not None]
    expected = max(prior) + 1 if prior else None
    state["summary_count"] = max(expected, count or 0) if prior else count
    state["pending_summary_bump"] = count is None or (expected is not None and count < expected)


def context_budget(state, events, count=None):
    stage = _as_int(state.get("context_stage")) or 0
    seen_pos = _as_int(state.get("context_seen_pos")) or 0
    delta = scan_context_delta(events, seen_pos, state.get("context_seen_fp"), reconcile_window=True,
                               need_reset_scan=(stage > 0 or bool(state.get("pending_trace_compaction"))))
    if delta is None:
        return
    note = None
    if delta["file_reset"]:
        set_cursor(state, events, 0)
        stage = state["context_stage"] = 0
    if delta["window_reset"] == "compacted":
        set_cursor(state, events, delta["reset_pos"])
        if not state.pop("pending_trace_compaction", None):
            stage = state["context_stage"] = 0
            mark_expected_summary(state, count)
            note = ANCHOR
    elif delta["window_reset"] == "cleared":
        stage = state["context_stage"] = 0
        state.pop("pending_trace_compaction", None)
        set_cursor(state, events, delta["usage_pos"] or delta["reset_pos"])
    elif delta["hysteresis_reset"]:
        stage = state["context_stage"] = 0
        set_cursor(state, events, delta["usage_pos"])

    usage = delta["usage"]
    if usage is None or usage[0] != "usage":
        return note
    _, inp, lim = usage
    pct = (inp / lim) * 100.0
    if pct < 50 and stage != 0:
        state["context_stage"] = 0
        set_cursor(state, events, delta["usage_pos"])
    else:
        for threshold in (75, 60):
            if pct >= threshold and stage < threshold:
                state["context_stage"] = threshold
                set_cursor(state, events, delta["usage_pos"])
                budget = context_notice(threshold, pct, inp, lim, is_builder=os.environ.get("AGENT_OS_ROLE") == "builder")
                return f"{note}\n{budget}" if note else budget
    return note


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


def prompt_notice(state, events, count, flag_data):
    last = _as_int(state.get("summary_count"))
    if flag_data is not None:
        before = _as_int(flag_data.get("summary_count"))
        flag_pos = _as_int(flag_data.get("events_pos"))
        kind = end = None
        if events.is_file():
            kind, end = completion_since(events, flag_pos or 0,
                                         flag_data.get("events_fp") if flag_pos is not None else None,
                                         include_failed=True)
        yaml_bumped = before is not None and count is not None and count > before
        if kind == "cleared" and not yaml_bumped:
            state["context_stage"] = 0
            state.pop("pending_trace_compaction", None)
            if end is not None:
                set_cursor(state, events, end)
        elif kind != "compaction_failed" or yaml_bumped:
            mark_expected_summary(state, count, flag_data=flag_data)
            state["context_stage"] = 0
            state.pop("pending_trace_compaction", None)
            if end is not None:
                set_cursor(state, events, end)
            if kind not in ("compacted", "compaction_failed"):
                state["pending_trace_compaction"] = True
            return ANCHOR
        # A failed attempt or an explicit clear consumes its flag without emitting an anchor.

    if count is not None:
        pending = bool(state.get("pending_summary_bump"))
        if pending and last is None:
            last = max(1, count)
        if not ((pending and count < last) or (not pending and count == last)):
            state["summary_count"] = count
            state.pop("pending_summary_bump", None)
            if last is not None and count > last:
                state["context_stage"] = 0
                state.pop("pending_trace_compaction", None)
                if events.is_file():
                    _, end = completion_since(events, _as_int(state.get("context_seen_pos")), state.get("context_seen_fp"))
                    if end is not None:
                        set_cursor(state, events, end)
                return ANCHOR
    if events.is_file():
        return context_budget(state, events, count=count)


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
    if ev.get("agentId") or ev.get("agent_id"):
        return
    flag, path = root / f"compacted-{sid}.flag", root / f"session-{sid}.json"
    cp = Path(os.environ.get("COPILOT_HOME") or Path.home() / ".copilot").expanduser()
    if event in ("pre-compact", "user-prompt"):
        workspace = cp / "session-state" / sid / "workspace.yaml"
        events = workspace.with_name("events.jsonl")
        if event == "user-prompt" and not workspace.is_file() and not flag.is_file() and not events.is_file():
            return
    elif event == "post-tool":
        if os.environ.get("AGENT_OS_ROLE") == "builder":
            return
        files = edit_paths(name, args, ev.get("cwd"))
        role = args.get("agent_type") or args.get("subagent_type")
        if not files and not (name in ("task", "agent") and role == "clean-verifier" and args.get("mode") != "background"):
            return
    else:
        return
    with session_lock(root, sid):
        if event == "pre-compact":
            snapshot = {"summary_count": summary_count(workspace)}
            if events.is_file():
                with suppress(OSError):
                    size = events.stat().st_size
                    snapshot.update(events_pos=size, events_fp=file_fingerprint(events, size))
            flag.write_text(json.dumps(snapshot), encoding="ascii")
            prune(root, cp)
            return
        state = read_state(path)
        note = None
        had_flag = False
        if event == "user-prompt":
            orig_state = json.dumps(state, sort_keys=True)
            had_flag = flag.is_file()
            note = prompt_notice(state, events, summary_count(workspace), read_state(flag) if had_flag else None)
            if json.dumps(state, sort_keys=True) == orig_state and not had_flag:
                return  # Do not replace or prune on ordinary prompts.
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
        if had_flag:
            flag.unlink(missing_ok=True)
        prune(root, cp)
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
