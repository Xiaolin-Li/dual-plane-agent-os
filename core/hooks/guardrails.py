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
          "(1) re-read the active living spec or 1-page SPINE.md;\n"
          "(2) recheck changed assumptions; keep dependent steps together. Use source-scout or #2 deep-builder for separable work;\n"
          "(3) when shifting tracks across terminals, write a 1-page spine outside git repos (repo/worktree, expected commit SHA, verified state and next step) "
          "and give one short line: `chief -i 'Read <abs-path> and check HEAD before taking the next step.'`.")
BRAKE = ("Short-interval recurring schedule (<=15m) replays full session context every tick. For PRs/CI/builds prefer "
         "event-driven polling (watch_delta.py, async shell, or PR watch tools), or approve if you explicitly want a recurring reminder.")
HOOKS = {"preCompact": ("pre-compact", None), "userPromptSubmitted": ("user-prompt", None),
         "preToolUse": ("pre-tool", "manage_schedule|sql"), "postToolUse": ("post-tool", "edit|apply_patch|task|sql")}
EVENTS = {**{k.lower(): v[0] for k, v in HOOKS.items()}, "userpromptsubmit": "user-prompt", "agentstop": "agent-stop"}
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


def positive_token_count(value):
    n = _as_int(value)
    return n if n is not None and 0 < n <= MAX_TOKENS else None


def tool_token_count(ev):
    data = ev.get("data") if isinstance(ev, dict) else None
    usage = data.get("usage") if isinstance(data, dict) else None
    if not isinstance(usage, dict):
        return None
    val = _as_int(usage.get("toolTokenCount"))
    if val is None or not (0 <= val <= MAX_TOKENS):
        return None
    bounds = [n for n in (positive_token_count(usage.get("inputTokens")),
                          positive_token_count(usage.get("maxPromptTokens"))) if n is not None]
    if bounds and val > min(bounds):
        return None
    return val


def classify_trace_event(ev, *, include_checkpoint=False):
    if not isinstance(ev, dict) or not isinstance(data := ev.get("data"), dict):
        return None
    if (ev.get("checkpoint") is True or ev.get("isReplay") is True) and not include_checkpoint:
        return None
    if data.get("agentTaskId") or any(obj.get("agentId") or obj.get("agent_id") for obj in (ev, data)):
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
            inp, lim = positive_token_count(usage.get("inputTokens")), positive_token_count(usage.get("maxPromptTokens"))
            if inp is not None and lim is not None:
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
    state.pop("ignored_reset_fp", None)
    state["context_seen_pos"] = pos
    if pos > 0:
        state["context_seen_fp"] = file_fingerprint(events, pos)
    else:
        state.pop("context_seen_fp", None)


SCAN_STAGES = (64 * 1024, 512 * 1024)
MAX_SCAN_BYTES = 4 * 1024 * 1024
MAX_SCAN_SEC = 1.5


def _invalid_constant(value):
    raise ValueError(f"Invalid JSON constant: {value}")


def _reverse_lines(stream, base, stop, end, stages, deadline, delta):
    """Yield complete JSONL lines with exclusive file offsets, including LF when present."""
    line_end = end
    only_eof = base == end
    carry = []  # Rightmost fragment first. Join once even for a multi-MB line.
    chunk_size, next_size = stages
    while end > stop:
        if time.monotonic() >= deadline:
            delta["scan_capped"] = not only_eof
            return
        start = max(stop, end - chunk_size)
        chunk_size = next_size
        stream.seek(start)
        buf = stream.read(end - start)
        if len(buf) != end - start:
            raise OSError("journal shortened during scan")
        end = start
        hi = len(buf)
        while (nl := buf.rfind(b"\n", 0, hi)) >= 0:
            if delta["safe_eof"] is None:
                delta["safe_eof"] = start + nl + 1
            if time.monotonic() >= deadline:
                delta["scan_capped"] = not only_eof
                return
            if carry:
                carry.append(buf[nl + 1:hi])
                yield b"".join(reversed(carry)), line_end
                carry.clear()
            elif nl + 1 < hi:
                yield buf[nl + 1:hi], line_end
            if only_eof:
                return
            line_end, hi = start + nl + 1, nl
        if hi:
            carry.append(buf[:hi])
    if carry:
        if stop:
            stream.seek(stop - 1)
            if stream.read(1) != b"\n":
                delta["scan_capped"] = stop > base
                return  # The leftmost line was cut by the cursor or byte ceiling.
        if delta["safe_eof"] is None:
            delta["safe_eof"] = stop
        yield b"".join(reversed(carry)), line_end
    delta["scan_capped"] = stop > base


def scan_context_delta(events_path, floor_pos=0, floor_fp=None, need_reset_scan=False,
                       max_bytes=MAX_SCAN_BYTES, chunk_size=None, *, reconcile_window=False, include_failed=False):
    """Newest main sample and any intervening reset within one bounded journal snapshot."""
    if chunk_size is not None and (_as_int(chunk_size) is None or chunk_size <= 0):
        raise ValueError("chunk_size must be a positive int")
    stages = SCAN_STAGES if chunk_size is None else (chunk_size, chunk_size)
    try:
        size = events_path.stat().st_size
        reset = floor_pos > 0 and (size < floor_pos or floor_fp is None
                                   or file_fingerprint(events_path, floor_pos) != floor_fp)
        base = 0 if reset else max(0, floor_pos)
        stop = max(base, size - max_bytes) if max_bytes is not None else base
        delta = {"file_reset": reset, "window_reset": None, "reset_pos": None, "hysteresis_reset": False,
                 "usage": None, "usage_pos": None, "tool_tokens": None, "scan_capped": False,
                 "safe_eof": None, "failed_pos": None}
        if reconcile_window:
            delta.update(compacted_count=0, cleared_pos=None, reset_start=None, cleared_start=None,
                         failed_start=None, reset_content_end=None)
        if not size:
            delta["safe_eof"] = 0
            return delta
        deadline = time.monotonic() + MAX_SCAN_SEC
        with events_path.open("rb") as stream:
            if base == size:
                # No new records. Only inspect the suffix to distinguish a complete
                # object from a legacy partial cursor; never replay this record.
                stop = max(0, size - max_bytes) if max_bytes is not None else 0
            lines = _reverse_lines(stream, base, stop, size, stages, deadline, delta)
            for line, pos in lines:
                tail = pos == size and delta["safe_eof"] != size
                find_origin = (reconcile_window and delta["cleared_pos"] is not None
                               and "prior_request" not in delta and b"user.message" in line)
                if not tail and not find_origin and not any(tag in line for tag in
                                        (b"session.usage_record", b"session.compaction_complete", b"session.context_cleared")):
                    continue
                try:
                    ev = json.loads(line, parse_constant=_invalid_constant)
                except (ValueError, RecursionError):
                    if base == size:
                        break
                    continue
                if tail and isinstance(ev, dict):
                    delta["safe_eof"] = size
                if base == size:
                    break
                if (find_origin and isinstance(ev, dict) and ev.get("type") == "user.message"
                        and isinstance(data := ev.get("data"), dict)
                        and not (ev.get("checkpoint") or ev.get("isReplay") or data.get("agentTaskId"))
                        and not any(obj.get(k) for obj in (ev, data) for k in ("agentId", "agent_id"))
                        and data.get("source") in (None, "user") and data.get("delivery") != "steering"
                        and not queued_origin(ev)):
                    delta["prior_request"] = request_ref(ev)
                record = classify_trace_event(ev)
                if not record:
                    continue
                kind, inp, lim = record
                rec_start = pos - len(line) - (0 if tail else 1)
                rec_content_end = rec_start + len(line.rstrip(b"\r\n"))
                if include_failed and kind == "compaction_failed" and delta["failed_pos"] is None:
                    delta["failed_pos"] = pos
                    if reconcile_window:
                        delta["failed_start"] = rec_start
                if reconcile_window:
                    if kind == "compacted":
                        delta["compacted_count"] += 1
                    elif kind == "cleared":
                        if delta["cleared_pos"] is None:
                            delta["cleared_pos"] = pos
                            delta["cleared_start"] = rec_start
                        else:
                            delta["multiple_clears"] = True
                if delta["window_reset"] is not None:
                    if not reconcile_window and delta["failed_pos"] is not None:
                        break
                    continue  # Older records cannot supply usage for the new window.
                if kind in ("compacted", "cleared"):
                    delta["window_reset"], delta["reset_pos"] = kind, pos
                    if reconcile_window:
                        delta["reset_start"] = rec_start
                        delta["reset_content_end"] = rec_content_end
                    if not reconcile_window and (not include_failed or delta["failed_pos"] is not None):
                        break
                    continue
                if kind not in ("usage", "usage_unknown"):
                    continue
                if delta["usage"] is None:
                    delta["usage"], delta["usage_pos"] = record, pos
                    delta["tool_tokens"] = tool_token_count(ev)
                    if not (need_reset_scan or reconcile_window or include_failed):
                        break
                elif need_reset_scan and kind == "usage" and inp * 2 < lim:
                    delta["hysteresis_reset"] = True
                    if not (reconcile_window or include_failed):
                        break
        return delta
    except OSError:
        return None


def context_notice(stage, pct, inp, lim, is_builder=False, tool_tokens=None):
    tokens = "/".join(f"{n // 1000}K" if n >= 1000 else str(n) for n in (inp, lim))
    sample = f"Last observed Main request used ~{pct:.0f}% ({tokens})"
    profile_note = ""
    if tool_tokens is not None and lim > 0 and tool_tokens / lim >= 0.30:
        profile_note = (f" Tool definitions alone use ~{100 * tool_tokens / lim:.0f}% of window; "
                        "narrow your MCP/tool profile rather than restarting with the same profile.")
    if stage == 60:
        advice = ("Keep context lean: prefer targeted reads/commands over dumping large raw logs, and checkpoint verified progress to disk."
                  if is_builder else
                  "Checkpoint the decision, evidence and first unproven dependency. Aggregate large results; "
                  "use source-scout for independent discovery. Keep a continuous trace together.")
        return f"[agent-os context budget] {sample}. {advice}{profile_note}"
    restart = " for a clean restart." if is_builder else ": `chief -i 'Read <abs-path> and check HEAD before taking the next step.'`."
    return (f"[agent-os context handoff] {sample}. For a same-environment reset, prefer session_artifacts "
            "(checkpoint.md) then new_context when available. For a cross-terminal handoff, write a 1-page spine "
            f"outside git repos with repo/worktree, expected commit SHA, verified state and next step{restart}{profile_note}")


def mark_expected_summary(state, count, *, flag_data=None, delta_count=1):
    last = _as_int(state.get("summary_count"))
    # A flag has a *before* snapshot. Without any baseline, a count already
    # visible at its prompt is the observed result, not a promise of count + 1.
    before = _as_int(flag_data.get("summary_count")) if flag_data is not None else None
    prior = [n for n in (before, last) if n is not None]
    expected = max(prior) + delta_count if prior else None
    state["summary_count"] = max(expected, count or 0) if prior else count
    state["pending_summary_bump"] = count is None or (expected is not None and count < expected)


def _budget_from_delta(state, events, delta, stage, note):
    usage = delta["usage"]
    if delta["hysteresis_reset"] and stage:
        stage = state["context_stage"] = 0
        set_cursor(state, events, delta["usage_pos"])
    if usage is None or usage[0] != "usage":
        return note
    _, inp, lim = usage
    pct = (inp / lim) * 100.0
    early = _as_int(state.pop("early_stage", None)) or 0
    if pct < 50 and stage != 0:
        state["context_stage"] = 0
        set_cursor(state, events, delta["usage_pos"])
    else:
        for threshold in (75, 60):
            if pct >= threshold and stage < threshold:
                state["context_stage"] = threshold
                set_cursor(state, events, delta["usage_pos"])
                if early >= threshold and not note and not delta["window_reset"] and not delta["file_reset"]:
                    return None
                budget = context_notice(threshold, pct, inp, lim, is_builder=os.environ.get("AGENT_OS_ROLE") == "builder",
                                        tool_tokens=delta["tool_tokens"])
                return f"{note}\n{budget}" if note else budget
    if note:
        set_cursor(state, events, delta["usage_pos"])  # Confirmed trace with a below-threshold post-reset sample.
    return note


def milestone_notice(state, events):
    """Sample the tail between user prompts without advancing the lifecycle cursor."""
    stage = max(_as_int(state.get(k)) or 0 for k in ("context_stage", "early_stage"))
    if stage >= 75 or not events.is_file():
        return None
    delta = scan_context_delta(events, max_bytes=256 * 1024)
    sample = delta and delta["usage"]
    if not sample or sample[0] != "usage":
        return None
    _, inp, lim = sample
    pct = inp / lim * 100
    for threshold in (75, 60):
        if pct >= threshold > stage:
            state["early_stage"] = threshold
            return context_notice(threshold, pct, inp, lim, tool_tokens=delta["tool_tokens"])
    return None


def context_budget(state, events, count=None):
    return prompt_notice(state, events, count, None)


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


def native_rollover(events, *, prompt=None, reset_pos=None):
    """Recognize only the just-finished host handoff, never a clear or a quoted instruction."""
    try:
        with events.open("rb") as stream:
            end = stream.seek(0, os.SEEK_END)
            lines = _reverse_lines(stream, 0, max(0, end - SCAN_STAGES[0]), end, SCAN_STAGES,
                                   time.monotonic() + .1, {"safe_eof": None})
            chain = []
            for line, pos in lines:
                ev = json.loads(line)
                if not isinstance(ev, dict) or not isinstance(data := ev.get("data"), dict):
                    return False
                if ev.get("checkpoint") or ev.get("isReplay"):
                    return False
                if any(obj.get(k) for obj in (ev, data) for k in ("agentId", "agent_id", "agentTaskId")):
                    continue
                if ev.get("type") in ("hook.start", "hook.end"):
                    continue
                if ev.get("type") != ("assistant.turn_end", "tool.execution_complete",
                                     "session.context_cleared", "tool.execution_start")[len(chain)]:
                    return False
                if len(chain) == 2 and reset_pos is not None and pos != reset_pos:
                    return False
                chain.append(data)
                if len(chain) == 4:
                    _, result, clear, start = chain
                    key = start.get("toolCallId")
                    initial = clear.get("initialMessage")
                    return (start.get("toolName") == "new_context" and isinstance(key, str) and bool(key)
                            and result.get("toolCallId") == key and result.get("success") is True
                            and isinstance(initial, str) and bool(initial)
                            and (prompt is None or initial == prompt))
    except (OSError, ValueError, RecursionError):
        return False
    return False


def prompt_notice(state, events, count, flag_data, *, prompt=None):
    has_events = events.is_file()
    if (flag_data is not None and flag_data.get("events_pos") is None and flag_data.get("summary_count") is None
            and not flag_data.get("workspace") and not has_events and not events.with_name("workspace.yaml").is_file()):
        state["context_stage"] = 0
        state.pop("early_stage", None)
        state["pending_trace_compaction"] = True
        return ANCHOR

    stage = _as_int(state.get("context_stage")) or 0
    seen_pos = _as_int(state.get("context_seen_pos")) or 0
    delta = None
    if has_events:
        delta = scan_context_delta(events, seen_pos, state.get("context_seen_fp"), reconcile_window=True,
                                   need_reset_scan=(stage > 0 or bool(state.get("pending_trace_compaction"))
                                                    or flag_data is not None), include_failed=flag_data is not None)
    window = delta["window_reset"] if delta else None
    flag_pos = None
    failed_after_flag = False
    unknown_replacement = False
    if delta:
        unknown_replacement = (delta["file_reset"] and delta["scan_capped"] and window is None
                               and (delta["usage"] is None or delta["usage"][0] != "usage"))
        if delta["file_reset"] and not unknown_replacement:
            stage = state["context_stage"] = 0
            set_cursor(state, events, 0)
        if flag_data is not None:
            pos = _as_int(flag_data.get("events_pos"))
            if (pos is not None and pos >= 0 and (pos == 0 or flag_data.get("events_fp") is not None)
                    and file_fingerprint(events, pos) == flag_data.get("events_fp")):
                flag_pos = pos
            failed_after_flag = delta["failed_pos"] is not None and (flag_pos is None or delta["failed_start"] >= flag_pos)
        if window and state.get("ignored_reset_fp"):
            if state["ignored_reset_fp"] == file_fingerprint(events, delta["reset_content_end"]):
                window = None
            else:
                state.pop("ignored_reset_fp")
    before = _as_int(flag_data.get("summary_count")) if flag_data is not None else None
    last = _as_int(state.get("summary_count"))
    if count is None and before is not None:
        if last is None or not state.get("pending_summary_bump") or before >= last:
            state["summary_count"] = before if last is None else max(last, before)
            if last is not None and before >= last:
                state.pop("pending_summary_bump", None)

    pending_trace = False
    if window:
        state.pop("early_stage", None)
        pending_trace = state.pop("pending_trace_compaction", False)
    if delta and delta["cleared_pos"] is not None:
        if (window == "cleared" and prompt and native_rollover(events, prompt=prompt, reset_pos=delta["cleared_pos"])):
            state["native_turn"] = True
            # A truncated interval may hide an earlier manual clear. Require the
            # real origin in the observed suffix before carrying it across a gap.
            if delta.get("multiple_clears") or ((delta["scan_capped"] or delta["file_reset"])
                                               and delta.get("prior_request") != state.get("work_origin")):
                state.pop("work_origin", None)
        else:
            state.pop("work_origin", None)
            state.pop("native_turn", None)
    if window == "cleared":
        stage = state["context_stage"] = 0
        set_cursor(state, events, delta["usage_pos"] or delta["reset_pos"])
        if flag_pos is not None and delta["cleared_start"] < flag_pos and before is not None:
            # The flag sampled YAML after the clear. Only a later bump can confirm it.
            state["summary_count"] = before
            state.pop("pending_summary_bump", None)
        else:
            # All applied records in this scan precede the newest reset (the clear).
            # A completion already accounted for by YAML does not predict another bump.
            unmatched = delta["compacted_count"] - int(bool(pending_trace))
            if unmatched > 0:
                mark_expected_summary(state, count, flag_data=flag_data, delta_count=unmatched)
            elif count is not None and (not state.get("pending_summary_bump") or last is None or count >= last):
                state["summary_count"] = count
                state.pop("pending_summary_bump", None)
            return _budget_from_delta(state, events, delta, stage, None)

    trace_compacted = window == "compacted"
    if trace_compacted:
        reset_pos = delta["reset_pos"]
        if flag_pos is not None and delta["reset_start"] < flag_pos:
            # The flag is one-shot. Remember the pre-flag completion without acknowledging newer usage.
            state["ignored_reset_fp"] = file_fingerprint(events, delta["reset_content_end"])
            trace_compacted = False
        elif pending_trace and delta["compacted_count"] == 1 and flag_pos is None and delta["cleared_pos"] is None:
            set_cursor(state, events, reset_pos)
            trace_compacted = False
    last = _as_int(state.get("summary_count"))
    yaml_new = False
    if count is not None:
        if state.get("pending_summary_bump") and last is not None and count <= last:
            if count == last:
                state.pop("pending_summary_bump")
        else:
            yaml_new = ((last is not None and count > last) or
                        (before is not None and count > before and (last is None or count > last)))
            if not yaml_new and not trace_compacted:
                state["summary_count"] = count
                state.pop("pending_summary_bump", None)

    note = None
    if trace_compacted or yaml_new:
        note = ANCHOR
        stage = state["context_stage"] = 0
        state.pop("pending_trace_compaction", None)
        if yaml_new:
            state["summary_count"] = count
            state.pop("pending_summary_bump", None)
        else:
            mark_expected_summary(state, count, flag_data=flag_data)
        if trace_compacted:
            set_cursor(state, events, delta["reset_pos"])
        else:
            if delta and delta["safe_eof"] is not None:
                set_cursor(state, events, delta["safe_eof"])
            if not failed_after_flag:
                state["pending_trace_compaction"] = True
            return note
    if delta and not unknown_replacement:
        return _budget_from_delta(state, events, delta, stage, note)


SCOPE_CHECK = ("[agent-os] Check the outcome against the user's request: who will use the result, "
               "what proves it works, and is there a simpler or higher-leverage route? "
               "Keep intermediate work in next_step. Respect advice-only scope.")
STEERING = ("[agent-os] Reconcile this message with the current task. If this is a side question or clarification, "
            "answer directly and continue the next authorized step in the same turn. "
            "Pause or pivot only on explicit stop, scope change, or a decision requiring the user.")
RECONCILE = ("[agent-os] Active outcome changed or closed. Check the consumer-facing result against "
             "the original request and later decisions before finishing. If authorized work remains, "
             "restore and continue instead of stopping early.")
RECHECK = ("Agent OS checkpoint, not new authorization. Compare the original request and latest changes "
           "with the actual result and active session SQL work. Continue only work still authorized and ready. "
           "Honor stops and approvals. If finished or blocked, record that and stop. Check uncertain effects before retrying.")


def queued_origin(event):
    data = event["data"]
    if data.get("delivery") != "queued" or data.get("source") or data.get("clientTurnId"):
        return None
    if event.get("__copilotOriginatingMessageId") and data.get("content") == RECHECK:
        return "recheck"
    return "unknown"


def request_ref(event):
    key = event["data"].get("interactionId")
    if not key and event["type"] == "user.message":
        key = event.get("id")
    if isinstance(key, str) and key:
        return hashlib.sha256(key.encode("utf-8")).hexdigest()[:24]


def opening_request(events, *, during_turn=False, recovery_state=None):
    """Use the main interaction ID without storing or replaying the user's text."""
    tags = (b"user.message", b"session.context_cleared")
    if during_turn:
        tags += (b"assistant.turn_", b"session.start", b"session.resume", b"session.shutdown", b"session.idle")
    ceiling = SCAN_STAGES[0] if during_turn else MAX_SCAN_BYTES
    try:
        # Windows can expose the home directory through a short path. Keep the session and file literal.
        root = events.parent.parent.resolve(strict=True)
        expected = root / events.parent.name / events.name
        if events.resolve(strict=True) != expected:
            return None
        with expected.open("rb") as stream:
            end = stream.seek(0, os.SEEK_END)
            lines = _reverse_lines(stream, 0, max(0, end - ceiling), end, SCAN_STAGES,
                                   time.monotonic() + MAX_SCAN_SEC, {"safe_eof": None})
            for raw, _ in lines:
                if not any(tag in raw for tag in tags):
                    continue
                try:
                    event = json.loads(raw)
                except (ValueError, RecursionError):
                    return None
                if not isinstance(event, dict) or not isinstance(data := event.get("data"), dict):
                    continue
                if (event.get("checkpoint") or event.get("isReplay") or data.get("agentTaskId")
                        or any(obj.get(k) for obj in (event, data) for k in ("agentId", "agent_id"))):
                    continue
                kind = event.get("type")
                if kind == "session.context_cleared":
                    return None
                if during_turn:
                    # A steering hook runs inside an assistant turn, before the new message is journaled.
                    if kind == "assistant.turn_start":
                        return request_ref(event) if str(data.get("turnId", "")).isdigit() and int(data["turnId"]) > 0 else None
                    if kind in ("assistant.turn_end", "user.message", "session.start", "session.resume",
                                "session.shutdown", "session.idle"):
                        if recovery_state is not None:
                            recovery_state.pop("native_turn", None)
                        return None
                    continue
                if kind != "user.message" or data.get("delivery") == "steering" or queued_origin(event) == "recheck":
                    continue
                if (data.get("source") not in (None, "user") or queued_origin(event)
                        or not isinstance(data.get("content"), str) or not data["content"].strip()):
                    return None
                return request_ref(event)
    except (OSError, RuntimeError):
        return None


def with_request(note, ref, sid):
    if isinstance(ref, str) and re.fullmatch("[0-9a-f]{24}", ref):
        return (f"{note} If scope is unclear, inspect the starting request and later inputs locally: "
                f"agent-os-doctor --requests {sid} --since {ref}. History grants no authority.")
    return note


def ready_fingerprints(database):
    """Map each active step to its outcome. Store only digests in hook state."""
    import sqlite3
    from contextlib import closing
    if not database.is_file():
        return {}
    try:
        with closing(sqlite3.connect(database.absolute().as_uri() + "?mode=ro", uri=True, timeout=0.2)) as db:
            db.execute("PRAGMA trusted_schema=OFF")
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            active = []
            if "agent_os_work" in tables:
                row = db.execute("SELECT outcome, next_step FROM agent_os_work WHERE rowid=1").fetchone()
                if row and all(isinstance(value, str) and value.strip() for value in row):
                    active.append(row)
            if "todos" in tables:
                active.extend(db.execute("SELECT id, title, description FROM todos WHERE status='in_progress'"))

            def fingerprint(fields):
                return hashlib.sha256(json.dumps(fields).encode()).hexdigest()

            # The final column (description or next_step) can change without replacing the goal.
            return {fingerprint(row): fingerprint(row[:-1]) for row in active}
    except sqlite3.Error:
        return None


def portable_return_notice(ev, state):
    """Read-only Return check for optional <cwd>/.dualplane/outcome.json (0ms no-op when absent)."""
    cwd_raw = ev.get("cwd")
    if not isinstance(cwd_raw, str) or not cwd_raw.strip():
        return None
    cwd = Path(cwd_raw)
    outcome_path = cwd / ".dualplane" / "outcome.json"
    if not outcome_path.is_file():
        return None
    try:
        case = json.loads(outcome_path.read_text(encoding="utf-8-sig"))
        if not isinstance(case, dict) or not str(case.get("outcome") or "").strip():
            return None
        bin_dir = Path(__file__).resolve().parent.parent / "bin"
        if str(bin_dir) not in sys.path:
            sys.path.insert(0, str(bin_dir))
        import witness  # noqa: E402
        obs_path = cwd / ".dualplane" / "observations.json"
        obs = witness._load_obs_files([obs_path]) if obs_path.is_file() else []
        rep = witness.evaluate_return(case, observations=obs, base_dir=cwd)
    except Exception:
        return None
    if rep.get("verified") or rep.get("state") in ("paused", "superseded"):
        state.pop("outcome_return_digest", None)
        return None
    rv = rep.get("return") or {}
    recheck = rv.get("recheck") or []
    remaining = rv.get("remaining") or []
    failed = rv.get("failed") or []
    needs_owner = rv.get("needs_owner") or []
    if not (recheck or remaining or failed or needs_owner or rep.get("origin_drift")):
        return None
    sig = hashlib.sha256(json.dumps({
        "outcome": rep.get("outcome"), "state": rep.get("state"),
        "recheck": recheck, "remaining": remaining, "failed": failed,
        "needs_owner": needs_owner, "drift": bool(rep.get("origin_drift")),
    }, sort_keys=True).encode()).hexdigest()[:16]
    if state.get("outcome_return_digest") == sig:
        return None
    state["outcome_return_digest"] = sig
    parts = []
    if recheck:
        parts.append(f"recheck={','.join(recheck)} (input changed/stale)")
    if failed:
        parts.append(f"failed={','.join(failed)}")
    if needs_owner:
        parts.append(f"needs_owner={','.join(needs_owner)}")
    if remaining:
        parts.append(f"remaining={','.join(remaining)}")
    if rep.get("origin_drift"):
        parts.append("origin_drift=true")
    return (
        f"[Return] Active outcome ({rep['outcome'][:90]}): {'; '.join(parts)}. "
        "Reconcile disk changes and continue authorized work; do not treat prior cached checks as valid."
    )


def handle(event, ev, root):
    name = str(ev.get("toolName") or ev.get("tool_name") or "").lower()
    args = tool_args(ev.get("toolArgs", ev.get("tool_input")))
    if event == "pre-tool" and name != "sql":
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
    database = cp / "session-state" / sid / "session.db"
    events = database.with_name("events.jsonl")
    result = ev.get("toolResult")
    succeeded = isinstance(result, dict) and result.get("resultType") == "success"
    work_call = name == "sql" and event in ("pre-tool", "post-tool")
    if work_call:
        call_id = ev.get("toolCallId")
        if (os.environ.get("AGENT_OS_ROLE") == "builder" or not isinstance(call_id, str) or not call_id
                or not re.search(r"\b(?:agent_os_work|todos)\b", str(args.get("query", "")), re.I)):
            return
    elif event == "agent-stop":
        if os.environ.get("AGENT_OS_ROLE") == "builder" or not path.is_file():
            return
    elif event in ("pre-compact", "user-prompt"):
        workspace = cp / "session-state" / sid / "workspace.yaml"
        cwd_raw = ev.get("cwd")
        has_outcome = isinstance(cwd_raw, str) and bool(cwd_raw.strip()) and (Path(cwd_raw) / ".dualplane" / "outcome.json").is_file()
        if event == "user-prompt" and not has_outcome and not any(p.is_file() for p in (workspace, flag, events, path)):
            return
    elif event == "post-tool":
        if os.environ.get("AGENT_OS_ROLE") == "builder":
            return
        files = edit_paths(name, args, ev.get("cwd"))
        role = args.get("agent_type") or args.get("subagent_type")
        if isinstance(result, dict) and result.get("resultType") not in (None, "success"):
            return
        verifier = role == "clean-verifier" and args.get("mode") != "background"
        if not files and (name not in ("task", "agent") or (not verifier and not (succeeded and events.is_file()))):
            return
    else:
        return
    with session_lock(root, sid):
        if event == "pre-compact":
            snapshot = {"summary_count": summary_count(workspace)}
            if workspace.is_file():
                snapshot["workspace"] = True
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
        if work_call:
            if event == "pre-tool":
                state["work_call"] = {"id": call_id, "before": ready_fingerprints(database)}
            else:
                call = state.get("work_call")
                if not isinstance(call, dict) or call.get("id") != call_id:
                    return
                del state["work_call"]
                before = call.get("before")
                after = ready_fingerprints(database)
                armed = set(state.pop("work_armed", [])) & set(after or [])
                if after is not None and isinstance(before, dict) and succeeded:
                    armed.update(set(after) - set(before))
                    prior_goals, current_goals = set(before.values()), set(after.values())
                    if not prior_goals and current_goals:
                        state.pop("work_origin", None)
                        ref = opening_request(events)
                        if ref:
                            state["work_origin"] = ref
                    if prior_goals - current_goals:
                        note = with_request(RECONCILE, state.get("work_origin"), sid)
                    elif current_goals - prior_goals:
                        note = with_request(SCOPE_CHECK, state.get("work_origin"), sid)
                    if not current_goals:
                        state.pop("work_origin", None)
                if armed:
                    state["work_armed"] = sorted(armed)
        elif event == "agent-stop":
            armed = state.pop("work_armed", None)
            if not state.pop("work_call", None) and not armed:
                return
            # Default stop behavior is silent; opt in with AGENT_OS_STOP_CHECK=1 only when explicitly desired.
            if (os.environ.get("AGENT_OS_STOP_CHECK") == "1" and armed
                    and ev.get("stopReason") == "end_turn"
                    and ev.get("stop_hook_active", ev.get("stopHookActive")) is False
                    and set(armed).intersection(ready_fingerprints(database) or [])
                    and not native_rollover(events)):
                note = RECHECK
        elif event == "user-prompt":
            orig_state = json.dumps(state, sort_keys=True)
            recovering = state.get("native_turn", False)
            state.pop("work_call", None)
            state.pop("work_armed", None)
            had_flag = flag.is_file()
            note = prompt_notice(state, events, summary_count(workspace), read_state(flag) if had_flag else None,
                                 prompt=ev.get("prompt"))
            # Surface the open commitment, but never carry stop permission across user input.
            if os.environ.get("AGENT_OS_ROLE") != "builder":
                ret_note = portable_return_notice(ev, state)
                if ret_note:
                    note = f"{ret_note}\n{note}" if note else ret_note
                active = ready_fingerprints(database)
                ref = state.get("work_origin") if active else None
                turn = None
                if (not ref or recovering) and ev.get("prompt") and ev["prompt"] != RECHECK:
                    turn = opening_request(events, during_turn=True, recovery_state=state if recovering else None)
                    if not recovering and not ref:
                        ref = turn
                if active or turn:
                    steering = with_request(STEERING, ref, sid)
                    note = f"{steering}\n{note}" if note else steering
            if json.dumps(state, sort_keys=True) == orig_state:
                if had_flag:
                    flag.unlink(missing_ok=True)
                if note:
                    return hook_output(ev, "UserPromptSubmit", additionalContext=note)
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
        elif verifier:
            prev = _as_int(state.get("verifier_passes")) or 0
            n = state["verifier_passes"] = prev + 1
            if n >= 3:
                note = (f"[agent-os convergence check] Completed {n} clean-verifier runs in this session. For the same deliverable and "
                        "acceptance criteria, Pass 2 closes named defects and unresolved disagreement escalates to the human. "
                        "Confirm this is a distinct deliverable or explicit scope change rather than a ping-pong loop.")
        if event == "post-tool" and succeeded and not flag.is_file():
            budget = milestone_notice(state, events)
            if budget:
                note = f"{note}\n{budget}" if note else budget
            elif not work_call and not files and not verifier:
                return
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state), encoding="utf-8")
        tmp.replace(path)
        if had_flag:
            flag.unlink(missing_ok=True)
        prune(root, cp)
        if note:
            if event == "agent-stop":
                return {"decision": "block", "reason": note}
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
