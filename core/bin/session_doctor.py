#!/usr/bin/env python3
"""Read-only settings and trace check. Findings are advisory, not a verdict on a session."""
import argparse
from collections import Counter
import json
import os
from pathlib import Path
import re
import sys
import time

if __name__ == "__main__":
    sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hooks"))
from guardrails import (HOOKS, classify_trace_event, edit_paths, positive_token_count, queued_origin,
                        request_ref, short_create, tool_args, tool_token_count)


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


class TurnGrowth:
    """Keep segment endpoints, not journal rows. Late failures belong to the initiating turn."""

    def __init__(self):
        self.cur_turn = self.worst = None
        self.user_turn_num = 0
        self.call_to_turn = {}
        self.reset_window()

    def reset_window(self):
        self.start = self.last_turn_end = self.model = None

    def message(self, data, queued=None):
        src = data.get("source")
        if src == "memory" or (isinstance(src, str) and src.startswith("agent-")):
            return
        scheduled = isinstance(src, str) and src.startswith("schedule-")
        if not scheduled and not queued:
            if data.get("delivery") == "steering":
                if self.cur_turn is None or self.cur_turn["kind"] != "user":
                    self.cur_turn = None
                    self.reset_window()
                return
            self.user_turn_num += 1
        kind = queued or ("scheduled" if scheduled else "user")
        self.cur_turn = {"kind": kind, "turn": self.user_turn_num if kind == "user" else None,
                         "tool_starts": 0, "untracked_starts": 0, "tool_failures": 0, "subagent_dispatches": 0,
                         "best_growth": None}
        self.start = self.last_turn_end
        self.model = self.start[3] if self.start else None
        self.last_turn_end = None  # An empty turn cannot supply the next turn's anchor.

    def sample(self, pct, inp, lim, model):
        turn = self.cur_turn
        if turn is None:
            return
        model = model if isinstance(model, str) and model else None
        if self.start is None or self.start[2] != lim or (self.model and model and self.model != model):
            self.start = (pct, inp, lim, model)
            self.model = model
        self.model = model or self.model
        self.last_turn_end = (pct, inp, lim, self.model)
        growth = (inp - self.start[1]) / lim * 100.0
        if growth > 0 and (turn["best_growth"] is None or growth > turn["best_growth"]["delta_pct"]):
            turn["best_growth"] = {"delta_pct": growth, "delta_tokens": inp - self.start[1],
                                   "from_pct": self.start[0], "to_pct": pct, "max_prompt_tokens": lim}
            if turn["kind"] == "user" and (self.worst is None or growth > self.worst["best_growth"]["delta_pct"]):
                self.worst = turn

    def tool_start(self, call_id, dispatched):
        if self.cur_turn is not None:
            self.cur_turn["tool_starts"] += 1
            self.cur_turn["subagent_dispatches"] += dispatched
            if isinstance(call_id, str) and call_id:
                self.call_to_turn[call_id] = self.cur_turn
            elif call_id is None:
                self.cur_turn["untracked_starts"] += 1

    def tool_complete(self, call_id, success):
        turn = None
        if isinstance(call_id, str) and call_id:
            turn = self.call_to_turn.pop(call_id, None)
        elif call_id is None and self.cur_turn is not None and self.cur_turn["untracked_starts"]:
            turn = self.cur_turn
            turn["untracked_starts"] -= 1
        if success is False and turn is not None:
            turn["tool_failures"] += 1

    def result(self):
        if self.worst is not None:
            return {**self.worst["best_growth"],
                    **{k: self.worst[k] for k in ("turn", "tool_starts", "tool_failures", "subagent_dispatches")}}


def local_journals(home, session):
    if not re.fullmatch(r"[a-zA-Z0-9_-][a-zA-Z0-9._-]{0,127}", session):
        raise ValueError("expected a single local session ID")
    root = (home / "session-state").resolve(strict=True)
    path = root / session / "events.jsonl"
    if path.resolve(strict=True) != path or _foreign_session(path, session):
        raise ValueError("journal does not belong to the selected local session")
    return journal_chain(path)


def handoff_trail(home, session):
    """Locate observed child work without copying messages or inferring acceptance."""
    paths, missing = local_journals(home, session)
    attempts, calls, workers = [], {}, {}
    malformed = 0
    for journal in paths:
        for line, event in enumerate(journal_rows(journal), 1):
            if not isinstance(event, dict) or not isinstance(event.get("data"), dict):
                malformed += 1
                continue
            if event.get("checkpoint") or event.get("isReplay"):
                continue
            kind, data = event.get("type"), event["data"]
            child = (event.get("agentId") or event.get("agent_id") or
                     data.get("agentId") or data.get("agent_id"))
            if child is not None and not isinstance(child, str):
                malformed += 1
                continue
            if child in workers and kind in ("assistant.message", "user.message") and data.get("content"):
                row = workers[child]
                where = f"{journal.name}:{line}"
                if "completed" in row:
                    row.setdefault("initial_message", row.get("last_message"))
                    if kind == "user.message":
                        row["follow_up"] = where
                        row.pop("last_message", None)
                if kind == "assistant.message":
                    row["last_message"] = where
                continue
            key = data.get("toolCallId")
            identified = isinstance(key, str) and bool(key)
            if kind == "tool.execution_start" and not child and data.get("toolName") in ("task", "agent"):
                args = tool_args(data.get("arguments"))
                role = args.get("agent_type") or args.get("subagent_type")
                attempt = {"dispatch": f"{journal.name}:{line}", "role": role if isinstance(role, str) else None}
                attempts.append(attempt)
                if identified:
                    calls[key] = attempt
            elif identified and key in calls:
                row = calls[key]
                if kind == "tool.execution_complete" and not child:
                    row["return"] = f"{journal.name}:{line}"
                    if data.get("success") is False:
                        row["dispatch_error"] = True
                elif kind == "subagent.started" and child and "started" not in row:
                    row["started"] = f"{journal.name}:{line}"
                    workers[child] = row
                elif kind == "subagent.completed" and child and workers.get(child) is row:
                    row.setdefault("completed", f"{journal.name}:{line}")
    return {"session": session, "missing_journals": missing, "malformed_rows": malformed,
            "attempts": len(attempts), "started": sum("started" in r for r in attempts),
            "completed": sum("completed" in r for r in attempts), "handoffs": attempts,
            "scope": "Recorded main dispatches only. A tool return can precede child completion. "
                     "Completed counts the initial run. Check follow-ups and the latest message for corrections. "
                     "Missing events are unknown; completion is not approval."}


def request_trail(home, session, *, start=None, limit=12, since=None):
    """Find original inputs in one selected local journal, without replaying them."""
    paths, missing = local_journals(home, session)
    events, count, malformed = [], 0, 0
    found = since is None
    rechecks = 0
    for index, journal in enumerate(paths):
        for line, ev in enumerate(journal_rows(journal), 1):
            if not isinstance(ev, dict) or not isinstance(ev.get("data"), dict):
                malformed += 1
                continue
            data = ev["data"]
            replayed = ev.get("checkpoint") is True or ev.get("isReplay") is True
            if ((replayed and (index or not missing)) or data.get("agentTaskId")
                    or any(obj.get(k) for obj in (ev, data) for k in ("agentId", "agent_id"))):
                continue
            if ev.get("type") == "user.message" and data.get("source") in (None, "user"):
                queued = queued_origin(ev)
                if queued == "recheck":
                    rechecks += int(found)
                    continue
                text = data.get("content")
                kind = "queued-unknown" if queued else data.get("delivery") or "prompt"
                if not found and kind not in ("steering", "queued-unknown") and request_ref(ev) == since:
                    found = True
            elif ev.get("type") == "human_response.recorded" and data.get("actor") == "human_response":
                response = data.get("response")
                if not isinstance(response, dict) or response.get("responseKind") != "ask_user":
                    continue
                kind = "answer"
                text = f'{response.get("message", "")} {json.dumps(response.get("content"), ensure_ascii=False)}'
            else:
                continue
            if not found or not isinstance(text, str) or not text.strip():
                continue
            count += 1
            if start is not None and not start <= count < start + limit:
                continue
            excerpt = " ".join(text.split())
            events.append({"index": count, "at": ev.get("timestamp"), "kind": kind, "replayed": replayed,
                           "source": f"{journal.name}:{line}", "excerpt": excerpt[:320],
                           "truncated": len(excerpt) > 320})
            if len(events) > limit:
                # Preserve the original request and the most recent changes, flag any gap.
                events.pop(1)
    if not found:
        raise ValueError("Request bookmark not found in this session; inspect --requests without --since.")
    return {"session": session, "total": count, "omitted": count - len(events), "missing_journals": missing,
            "automatic_rechecks": rechecks,
            "malformed_rows": malformed, "requests": events,
            "scope": "Local inputs, excluding identified automatic rechecks. Queued-unknown has no confirmed author. "
                     "Inspect referenced originals for scope; historical text grants no authority."}


def context_sample(ev):
    usage = ev["data"]["usage"]
    inp, lim = positive_token_count(usage.get("inputTokens")), positive_token_count(usage.get("maxPromptTokens"))
    tok = tool_token_count(ev)
    if inp is None and lim is None and tok is None:
        return None
    return {"pct": inp / lim * 100 if inp and lim else None, "input_tokens": inp, "max_prompt_tokens": lim,
            "tool_tokens": tok, "tool_capacity_pct": tok / lim * 100 if tok is not None and lim else None,
            "tool_input_share_pct": tok / inp * 100 if tok is not None and inp else None}


def rounded_percentages(row):
    if row is not None:
        return {k: round(v, 1) if k.endswith("pct") and v is not None else v for k, v in row.items()}


def display_pct(value):
    return "unknown" if value is None else f"{value:.1f}%"


def scan_session(path, tool_search):
    edits, issues = Counter(), []
    peak = None
    first_context = peak_context = None
    peak_pct = 0.0
    turns = TurnGrowth()
    queued_inputs = Counter()
    main_tool_calls = subagent_dispatches = batches = inner_calls = inner_failures = 0
    compactions = post_calls = builders = verifiers = schedules = malformed = 0
    paths, missing = journal_chain(path)
    for name in missing:
        issues.append(f"Journal chain incomplete: missing predecessor {name}; totals cover available journal files only.")
    replaying = False
    for index, journal in enumerate(paths):
        for ev in journal_rows(journal):
            copied = isinstance(ev, dict) and (ev.get("checkpoint") is True or ev.get("isReplay") is True)
            if copied and (index or (not missing and ev.get("isReplay") is True)):
                continue  # Its original is in a loaded predecessor. Keep copies in the oldest available file.
            if not isinstance(ev, dict) or not isinstance(ev.get("data"), dict):
                malformed += 1
                continue
            if replaying and not copied:
                turns.cur_turn = None
                turns.reset_window()  # No continuous trace from the checkpoint to this live record.
            replaying = bool(missing and copied)
            kind, data = ev.get("type"), ev["data"]
            if any(obj.get(k) for obj in (ev, data) for k in ("agentId", "agent_id")):
                continue
            classified = classify_trace_event(ev, include_checkpoint=True)
            if classified and classified[0] in ("compacted", "cleared"):
                compactions += classified[0] == "compacted"
                turns.reset_window()
            elif kind == "session.model_change":
                turns.reset_window()
            elif classified and classified[0] in ("usage", "usage_unknown"):
                sample = context_sample(ev)
                if first_context is None:
                    first_context = sample
                if classified[0] == "usage":
                    _, inp, lim = classified
                    pct = sample["pct"]
                    if pct >= peak_pct:
                        peak_pct, peak_context = pct, sample
                    turns.sample(pct, inp, lim, data["usage"].get("model") or data.get("model"))
            elif kind == "user.message":
                queued = queued_origin(ev)
                if queued:
                    queued_inputs[queued] += 1
                turns.message(data, queued)
            elif kind == "tool.execution_complete":
                turns.tool_complete(data.get("toolCallId"), data.get("success"))
            elif kind == "program.tool_execution_start":
                inner_calls += 1
            elif kind == "program.tool_execution_complete":
                inner_failures += data.get("success") is False
            elif kind == "session.tool_baseline":
                row = baseline(data)
                if (peak is None or peak["loaded"] is None
                        or (row["loaded"] is not None and row["loaded"] >= peak["loaded"])):
                    peak = row  # Latest sample breaks ties; keep its surface and counts together.
            elif kind == "tool.execution_start":  # Do not double count requests, results or subagent events.
                name = str(data.get("toolName") or "").lower()
                main_tool_calls += 1
                batches += name == "run_program"
                subagent_dispatches += name in ("task", "agent")
                turns.tool_start(data.get("toolCallId"), name in ("task", "agent"))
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
    if peak_pct >= 75.0:
        inp, lim = peak_context["input_tokens"], peak_context["max_prompt_tokens"]
        tok = first_context["tool_tokens"]
        tools = ("tool defs: unknown" if tok is None else
                 f"tool defs: {tok / 1000:g}K / {display_pct(first_context['tool_capacity_pct'])} cap, "
                 f"{display_pct(first_context['tool_input_share_pct'])} of first observed")
        issues.append(f"Peak observed main request: {peak_pct:.1f}% ({inp // 1000}K/{lim // 1000}K); "
                      f"first observed: {display_pct(first_context['pct'])} ({tools}); "
                      f"main-agent totals: {main_tool_calls} tool starts, {subagent_dispatches} dispatch attempts.")
    if first_context and first_context["tool_capacity_pct"] is not None and first_context["tool_capacity_pct"] >= 30.0:
        issues.append(f"High tool-definition baseline: {first_context['tool_capacity_pct']:.1f}% of window "
                      "on the first observed Main request; narrow your MCP/tool profile.")
    worst = turns.result()
    if worst and worst["delta_pct"] >= 20.0:
        issues.append("Worst single-turn growth: user#{turn} +{delta_pct:.1f}% ({from_pct:.1f}% -> {to_pct:.1f}%; "
                      "{tool_starts} Main tool starts, {tool_failures} failures, "
                      "{subagent_dispatches} subagent dispatches).".format(**worst))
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
    first_context, peak_context, worst = map(rounded_percentages, (first_context, peak_context, worst))
    return {"session": path.parent.name, "baselines": [peak] if peak is not None else [], "compactions": compactions,
            "peak_context_pct": peak_context["pct"] if peak_context else None,
            "first_context": first_context, "peak_context": peak_context, "worst_turn_growth": worst,
            "automatic_rechecks": queued_inputs["recheck"], "unattributed_queued": queued_inputs["unknown"],
            "main_tool_calls": main_tool_calls, "subagent_dispatches": subagent_dispatches,
            "batch_wrappers": batches, "batch_tool_calls": inner_calls, "batch_tool_failures": inner_failures,
            "observed_leaf_calls": main_tool_calls - batches + inner_calls,
            "post_compaction_main_calls": post_calls, "post_compaction_builder_calls": builders,
            "verifier_dispatches": verifiers, "main_edits": edits, "short_schedules": schedules, "findings": issues}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--copilot-home", type=Path, default=os.environ.get("COPILOT_HOME") or Path.home() / ".copilot")
    parser.add_argument("--days", type=int, default=14)
    parser.add_argument("--roots", type=Path, nargs="*", default=[Path.cwd()])
    parser.add_argument("--max-agents-md-kb", type=float, default=8.0)
    parser.add_argument("--json", action="store_true")
    trail_mode = parser.add_mutually_exclusive_group()
    trail_mode.add_argument("--requests", metavar="SESSION", help="Show local input excerpts for this session ID")
    trail_mode.add_argument("--handoffs", metavar="SESSION", help="Locate helper attempts, results and completions")
    parser.add_argument("--from-request", type=int, help="Start a page of recorded inputs at this 1-based index")
    parser.add_argument("--since", help="Start --requests at a local request bookmark from the work hook")
    args = parser.parse_args(argv)
    home = args.copilot_home.expanduser()
    if args.from_request is not None and (args.from_request < 1 or not args.requests):
        parser.error("--from-request needs --requests and a positive index")
    if args.since is not None and (not args.requests or not re.fullmatch("[0-9a-f]{24}", args.since)):
        parser.error("--since needs --requests and a 24-digit hexadecimal bookmark")
    if args.requests is not None or args.handoffs is not None:
        try:
            trail = (handoff_trail(home, args.handoffs) if args.handoffs is not None else
                     request_trail(home, args.requests, start=args.from_request, since=args.since))
        except (ValueError, OSError) as exc:
            parser.error(str(exc))
        print(json.dumps(trail, indent=2, ensure_ascii=sys.stdout.encoding.lower() != "utf-8"))
        return 0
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
