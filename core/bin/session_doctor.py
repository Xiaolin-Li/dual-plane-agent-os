#!/usr/bin/env python3
"""Read-only settings and trace check. Findings are advisory, not a verdict on a session."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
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


def settings_health(home, *, agent_os_home=None):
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
    hook_path = home / "hooks/agent-os.json"
    hooks = read_object(hook_path, issues)
    entries = hooks.get("hooks")
    def installed(event, action, matcher):
        rows = entries.get(event) if isinstance(entries, dict) else None
        return isinstance(rows, list) and any(
            isinstance(row, dict) and row.get("matcher") == matcher and row.get("type") == "command" and
            all("guardrails.py" in str(row.get(shell)) and str(row[shell]).endswith(" " + action)
                for shell in ("powershell", "bash")) for row in rows)
    disabled = settings.get("disableAllHooks") is True
    found = {event: not disabled and installed(event, *spec) for event, spec in HOOKS.items()}
    retired = []
    if not disabled and isinstance(entries, dict):
        rows = entries.get("agentStop")
        if isinstance(rows, list) and any(
                isinstance(row, dict) and row.get("type") == "command"
                and any("guardrails.py" in str(row.get(sh)) and str(row[sh]).endswith(" agent-stop")
                        for sh in ("powershell", "bash")) for row in rows):
            retired.append("agentStop")
    managed_hooks = False
    if hook_path.is_file() and not hook_path.is_symlink():
        try:
            app = agent_os_home or (Path.home() / ".agent-os")
            key = hashlib.sha256(os.fsencode(os.path.normcase(str(home.resolve())))).hexdigest()
            stamp = app / "state" / f"hooks-{key}.sha256"
            managed_hooks = stamp.is_file() and stamp.read_bytes() == hashlib.sha256(hook_path.read_bytes()).digest()
        except OSError:
            managed_hooks = False
    if disabled:
        issues.append("Session hooks disabled by disableAllHooks in settings.json.")
    elif not all(found.values()) or hooks.get("version") != 1:
        issues.append("Session hooks incomplete; reinstall to register guardrails.py, or keep your intentional opt-out.")
    if retired:
        fix = "reinstall to remove" if managed_hooks else "remove manually from user-owned agent-os.json"
        issues.append(f"Retired hook(s) still registered in agent-os.json: {', '.join(retired)}; {fix}.")
    return {"controls": controls, "hooks": found, "retired_hooks": retired,
            "managed_hooks": managed_hooks, "findings": issues}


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
        if src in ("memory", "session-memory-rollover") or (isinstance(src, str) and src.startswith("agent-")):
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
    attempts, calls, workers, reads = [], {}, {}, {}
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
                        row["follow_ups"] = row.get("follow_ups", 0) + 1
                        row.pop("last_message", None)
                        row.pop("read_after_message", None)
                if kind == "assistant.message":
                    row.pop("read_after_message", None)
                    row["last_message"] = where
                continue
            key = data.get("toolCallId")
            identified = isinstance(key, str) and bool(key)
            if kind == "tool.execution_start" and not child and identified and data.get("toolName") == "read_agent":
                args = tool_args(data.get("arguments"))
                agent = args.get("agent_id")
                row = workers.get(agent) if isinstance(agent, str) else None
                since = args.get("since_turn", 0)
                turn = row.get("follow_ups", 0) if row else 0
                if row and isinstance(since, (int, float)) and 0 <= since <= turn:
                    reads[key] = (row, turn, row.get("last_message"), args.get("wait") is True)
            elif kind == "tool.execution_complete" and not child and identified and key in reads:
                row, turn, message, waited = reads.pop(key)
                if (data.get("success") is True and "completed" in row and row.get("last_message")
                        and turn == row.get("follow_ups", 0) and (waited or row["last_message"] == message)):
                    row["read_after_message"] = f"{journal.name}:{line}"
            elif kind == "tool.execution_start" and not child and data.get("toolName") in ("task", "agent"):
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
                    if "completed" not in row and "return" in row:
                        row["returned_early"] = True
                    row.setdefault("completed", f"{journal.name}:{line}")
    for row in attempts:
        if row.get("dispatch_error"):
            row["check"] = "dispatch failed; reconcile the actual result"
        elif "completed" not in row or not row.get("last_message") or "return" not in row:
            row["check"] = "missing completion, return or current message"
        elif (row.get("returned_early") or row.get("follow_up")) and not row.get("read_after_message"):
            row["check"] = "no successful read observed after the latest message"
    return {"session": session, "missing_journals": missing, "malformed_rows": malformed,
            "attempts": len(attempts), "started": sum("started" in r for r in attempts),
            "completed": sum("completed" in r for r in attempts), "handoffs": attempts,
            "returned_early": sum(bool(r.get("returned_early")) for r in attempts),
            "check": sum("check" in r for r in attempts),
            "scope": "Recorded main dispatches only. Completed counts the initial run. A later successful read "
                     "is a locator, not proof of delivery, use or approval. Missing events are unknown."}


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
    clears = rollovers = 0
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
                clears += classified[0] == "cleared"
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
                rollovers += data.get("source") == "session-memory-rollover"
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
            "context_clears": clears, "native_resumes": rollovers,
            "peak_context_pct": peak_context["pct"] if peak_context else None,
            "first_context": first_context, "peak_context": peak_context, "worst_turn_growth": worst,
            "automatic_rechecks": queued_inputs["recheck"], "unattributed_queued": queued_inputs["unknown"],
            "main_tool_calls": main_tool_calls, "subagent_dispatches": subagent_dispatches,
            "batch_wrappers": batches, "batch_tool_calls": inner_calls, "batch_tool_failures": inner_failures,
            "observed_leaf_calls": main_tool_calls - batches + inner_calls,
            "post_compaction_main_calls": post_calls, "post_compaction_builder_calls": builders,
            "verifier_dispatches": verifiers, "main_edits": edits, "short_schedules": schedules, "findings": issues}


CORE_PAYLOAD_FILES = (
    "verifiers/check_artifact.py", "verifiers/verify_html.py", "verifiers/verify_pr_scope.py",
    "verifiers/watch_delta.py", "contracts/artifact-schemas.json", "bin/set_models.py",
    "bin/sync_instructions.py", "bin/session_doctor.py", "bin/decision_view.py",
    "bin/witness.py", "bin/probe.py", "bin/dream.py", "bin/knowledge.py", "bin/agent_os.py",
    "hooks/guardrails.py", "launchers/launchers.sh", "launchers/launchers.ps1",
    "models.default.json", "models.gemini-forward.json", "AGENTS.md", "copilot-instructions-snippet.md",
)


def _find_git_root(path):
    cur = path.resolve() if path.exists() else path
    for cand in (cur, *cur.parents):
        if (cand / ".git").exists():
            return cand
    return None


def _git_summary(repo_dir):
    """Fast read-only git status summary (branch, head, modified, untracked, worktree) in one git call."""
    root = _find_git_root(repo_dir)
    if root is None:
        return None
    try:
        proc = subprocess.run(
            ["git", "--no-optional-locks", "-C", str(root), "status", "--porcelain=v2", "-b"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=2.5,
        )
        if proc.returncode != 0:
            return None
        branch, head, modified, untracked = "detached", "unborn", 0, 0
        for line in proc.stdout.splitlines():
            if line.startswith("# branch.head "):
                val = line[14:].strip()
                branch = "detached" if val == "(detached)" else val
            elif line.startswith("# branch.oid "):
                val = line[13:].strip()
                head = "unborn" if val == "(initial)" else val[:7]
            elif line.startswith("? "):
                untracked += 1
            elif line and line[0] in ("1", "2", "u"):
                modified += 1
        git_entry = root / ".git"
        return {"name": root.name, "path": str(root), "branch": branch, "head": head,
                "modified": modified, "untracked": untracked, "is_worktree": git_entry.is_file()}
    except (OSError, subprocess.SubprocessError):
        return None


def _file_sha256(path, *, normalize_eol=False):
    raw = path.read_bytes()
    if normalize_eol:
        raw = raw.replace(b"\r\n", b"\n")
    return hashlib.sha256(raw).hexdigest()


def _detect_host():
    if os.environ.get("ORCA_PANE_KEY") or os.environ.get("ORCA_TAB_ID"):
        return "orca"
    if os.environ.get("TERM_PROGRAM", "").lower() == "vscode":
        return "vscode"
    if os.environ.get("WT_SESSION"):
        return "windows-terminal"
    return "terminal"


ALLOWED_EXTENSION_FIELDS = frozenset({"$schema", "schemaVersion", "version", "initialization", "tools", "canvases", "commands"})


def _discover_extensions(roots, home):
    """Discover extension manifests with executable extension.mjs and validate top-level schema keys."""
    found, seen = [], set()
    candidates = [(home / "extensions", "user")] + [(r / ".github" / "extensions", "project") for r in roots]
    for base, scope in candidates:
        if not base.is_dir():
            continue
        for manifest in sorted(base.glob("*/extension.json")):
            if not (manifest.parent / "extension.mjs").is_file():
                continue
            key = str(manifest.resolve()) if manifest.exists() else str(manifest)
            if key in seen:
                continue
            seen.add(key)
            try:
                data = json.loads(manifest.read_text(encoding="utf-8-sig"))
                if not isinstance(data, dict):
                    continue
                unknown_keys = sorted(k for k in data.keys() if k not in ALLOWED_EXTENSION_FIELDS)
                canvases = [c.get("id") for c in (data.get("canvases") or []) if isinstance(c, dict) and c.get("id")]
                tools = [t.get("name") for t in (data.get("tools") or []) if isinstance(t, dict) and t.get("name")]
                found.append({"name": manifest.parent.name, "scope": scope,
                              "status": "invalid_manifest" if unknown_keys else "discovered",
                              "unknown_fields": unknown_keys,
                              "path": str(manifest.parent),
                              "canvases": canvases, "tools": tools})
            except (OSError, ValueError):
                continue
    return found


def _core_parity(installed_core, repo_dir):
    src_core = repo_dir / "core"
    if not (src_core / "hooks/guardrails.py").is_file():
        return None
    if not installed_core.is_dir():
        return {"repo": repo_dir.name, "path": str(repo_dir), "status": "not_installed",
                "matched": 0, "eol_only": [], "drifted": [], "missing_live": []}
    drifted, eol_only, missing_live, matched = [], [], [], 0
    for rel in CORE_PAYLOAD_FILES:
        src = src_core / rel
        if not src.is_file():
            continue
        dst = installed_core / rel
        if not dst.is_file():
            missing_live.append(f"core/{rel}")
        elif _file_sha256(src) == _file_sha256(dst):
            matched += 1
        elif _file_sha256(src, normalize_eol=True) == _file_sha256(dst, normalize_eol=True):
            eol_only.append(f"core/{rel}")
        else:
            drifted.append(f"core/{rel}")
    status = "drifted" if (drifted or missing_live) else ("matched_crlf" if eol_only else "matched")
    return {"repo": repo_dir.name, "path": str(repo_dir), "status": status,
            "matched": matched, "eol_only": eol_only, "drifted": drifted, "missing_live": missing_live}


def quick_ground(home, roots, *, repo=None, agent_os_home=None):
    """Fast read-only situational reality probe. Never scans traces or spawns Node."""
    cwd = Path.cwd()
    app_home = agent_os_home or (Path.home() / ".agent-os")
    installed_core = app_home / "core"
    host = _detect_host()
    issues = []
    settings = read_object(home / "settings.json", issues)
    health = settings_health(home, agent_os_home=app_home)

    # Other hook manifests under $COPILOT_HOME/hooks/ (count only non-empty event lists)
    other_hooks = []
    hooks_dir = home / "hooks"
    if hooks_dir.is_dir():
        for hpath in sorted(hooks_dir.glob("*.json")):
            if hpath.name == "agent-os.json":
                continue
            try:
                hdata = json.loads(hpath.read_text(encoding="utf-8-sig"))
                ev_map = hdata.get("hooks") if isinstance(hdata, dict) else None
                active_evs = sorted(k for k, v in ev_map.items() if isinstance(v, list) and len(v) > 0) if isinstance(ev_map, dict) else []
                other_hooks.append({"file": hpath.name, "events": active_evs, "count": len(active_evs)})
            except (OSError, ValueError):
                other_hooks.append({"file": hpath.name, "events": [], "count": 0, "error": "unreadable"})

    extensions = _discover_extensions(roots, home)
    canvases = [cid for ext in extensions for cid in ext["canvases"]]

    # Fast parallel git inspection of enclosing cwd repo and immediate child repos of roots
    cwd_git = _git_summary(cwd)
    child_git_dirs = []
    seen_dirs = set()
    if cwd_git:
        seen_dirs.add(str(Path(cwd_git["path"]).resolve()))
    for root in roots:
        if not root.is_dir():
            continue
        root_git = _find_git_root(root)
        if root_git is not None and str(root_git.resolve()) not in seen_dirs:
            seen_dirs.add(str(root_git.resolve()))
            child_git_dirs.append(root_git)
        try:
            for child in sorted(root.iterdir()):
                if child.is_dir() and not child.name.startswith(".") and (child / ".git").exists():
                    rkey = str(child.resolve())
                    if rkey not in seen_dirs:
                        seen_dirs.add(rkey)
                        child_git_dirs.append(child)
        except OSError:
            continue
    child_git_dirs = child_git_dirs[:20]
    repos = []
    if child_git_dirs:
        with ThreadPoolExecutor(max_workers=min(6, len(child_git_dirs))) as pool:
            repos = [r for r in pool.map(_git_summary, child_git_dirs) if r is not None]

    # Live installed ~/.agent-os/core parity against discovered or explicit Agent OS repo(s)
    parity_targets = []
    if repo is not None:
        parity_targets.append(repo.expanduser())
    else:
        search_cands = ([Path(cwd_git["path"])] if cwd_git else []) + [cwd, *child_git_dirs]
        for cand in search_cands:
            if (cand / "core/hooks/guardrails.py").is_file() and (cand / "scripts/install_payload.py").is_file():
                if str(cand.resolve()) not in {str(p.resolve()) for p in parity_targets}:
                    parity_targets.append(cand)
    parity = [p for cand in parity_targets if (p := _core_parity(installed_core, cand)) is not None]

    # Advisories (high signal, domain-neutral)
    advisories = list(health["findings"]) + issues
    for ext in extensions:
        if ext.get("unknown_fields"):
            advisories.append(f"Invalid extension.json for {ext['scope']}:{ext['name']} (unknown field(s): {', '.join(ext['unknown_fields'])}).")
    active_other = [f"{oh['file']}:{oh['count']}" for oh in other_hooks if oh["count"] > 0]
    if active_other:
        advisories.append(f"Additional hook manifest(s) configured: {', '.join(active_other)}.")
    dirty_repos = [r["name"] for r in ([cwd_git] if cwd_git else []) + repos if r["modified"] or r["untracked"]]
    for p in parity:
        if p["status"] == "drifted":
            advisories.append(f"Live ~/.agent-os/core differs from {p['repo']} ({len(p['drifted'])} drifted, {len(p['missing_live'])} missing).")

    sub = settings.get("subagents") if isinstance(settings.get("subagents"), dict) else {}
    smt = settings.get("sessionManagementTools") if isinstance(settings.get("sessionManagementTools"), dict) else {}
    surface = {
        "host": host, "copilot_home": str(home),
        "defaultMode": settings.get("defaultMode", "interactive"),
        "effortLevel": settings.get("effortLevel"), "contextTier": settings.get("contextTier"),
        "experimental": bool(settings.get("experimental")),
        "toolSearch": health["controls"].get("toolSearch"),
        "contextManagementTools": health["controls"].get("contextManagementTools"),
        "sessionManagementTools": bool(smt.get("enabled")),
        "subagents_maxConcurrency": sub.get("maxConcurrency"),
        "subagents_maxDepth": sub.get("maxDepth"),
        "hooks_agent_os": health["hooks"], "hooks_retired": health["retired_hooks"],
        "hooks_managed": health["managed_hooks"], "hooks_other": other_hooks,
        "extensions_discovered": extensions, "canvases_discovered": canvases,
    }
    return {"where": {"cwd": str(cwd), "git": cwd_git}, "surface": surface, "parity": parity,
            "repos": repos, "dirty_repos": dirty_repos, "advisories": advisories}


def format_quick_ground(data):
    where = data["where"]
    if where["git"]:
        g = where["git"]
        where_tail = f"{g['name']} ({g['branch']}@{g['head']}, {g['modified']}M {g['untracked']}?)"
    else:
        dirty = data["dirty_repos"]
        where_tail = f"workspace ({len(data['repos'])} git repos; {len(dirty)} dirty: {', '.join(dirty[:6])})" if dirty else f"workspace ({len(data['repos'])} clean git repos)"
    s = data["surface"]
    canv = ",".join(s["canvases_discovered"]) or "none"
    on_off = lambda v: "on" if v is True else ("off" if v is False else "unset")
    surf_line = (f"{s['host']} | mode={s['defaultMode']} effort={s['effortLevel'] or 'default'} "
                 f"ctx={s['contextTier'] or 'default'} toolSearch={on_off(s['toolSearch'])} "
                 f"ctxTools={on_off(s['contextManagementTools'])} peers={on_off(s['sessionManagementTools'])} canvases_discovered=[{canv}]")
    ao_ok = sum(1 for v in s["hooks_agent_os"].values() if v)
    ao_tot = len(s["hooks_agent_os"])
    other = ", ".join(f"{h['file']}:{h['count']}" for h in s["hooks_other"]) or "none"
    ret = f" | retired=[{','.join(s['hooks_retired'])}]" if s.get("hooks_retired") else ""
    hooks_line = f"agent-os={ao_ok}/{ao_tot}{ret} | other=[{other}]"
    if data["parity"]:
        parts = []
        for p in data["parity"]:
            if p["status"] == "matched":
                parts.append(f"{p['repo']}:matched")
            elif p["status"] == "matched_crlf":
                parts.append(f"{p['repo']}:matched(eol-only:{len(p['eol_only'])})")
            elif p["status"] == "not_installed":
                parts.append(f"{p['repo']}:not-installed")
            else:
                sample = ", ".join((p["drifted"] + p["missing_live"])[:3])
                more = f" +{len(p['drifted']) + len(p['missing_live']) - 3}" if len(p["drifted"]) + len(p["missing_live"]) > 3 else ""
                parts.append(f"{p['repo']}:DRIFTED({sample}{more})")
        parity_line = " | ".join(parts)
    else:
        parity_line = "no Agent OS repo in scope (pass --repo to check)"
    adv_line = " ; ".join(data["advisories"][:3]) if data["advisories"] else "clean"
    return "\n".join([
        f"WHERE:    {where['cwd']} | {where_tail}",
        f"SURFACE:  {surf_line}",
        f"HOOKS:    {hooks_line}",
        f"PARITY:   {parity_line}",
        f"ADVISORY: {adv_line}",
    ])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--copilot-home", type=Path, default=os.environ.get("COPILOT_HOME") or Path.home() / ".copilot")
    parser.add_argument("--days", type=int, default=14)
    parser.add_argument("--roots", type=Path, nargs="*", default=[Path.cwd()])
    parser.add_argument("--max-agents-md-kb", type=float, default=8.0)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--quick", "--ground", dest="quick", action="store_true",
                        help="Fast read-only situational check (host, hooks, canvases, repo/live parity; skips trace scan)")
    parser.add_argument("--repo", type=Path, help="Explicit Agent OS repository path for --quick live-install parity check")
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
    if args.quick:
        if args.requests is not None or args.handoffs is not None:
            parser.error("--quick cannot be combined with --requests or --handoffs")
        data = quick_ground(home, args.roots, repo=args.repo)
        print(json.dumps(data, indent=2, allow_nan=False) if args.json else format_quick_ground(data))
        return 0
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
