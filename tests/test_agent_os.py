#!/usr/bin/env python3
"""Automated Plane-0 test suite for Dual-Plane Agent OS (stdlib only)."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, redirect_stdout
import copy
import hashlib
from html import unescape
from io import BytesIO, StringIO
import json
import os
import pathlib
import random
import re
import shlex
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
VERIFIERS = REPO_ROOT / "core" / "verifiers"
BIN_DIR = REPO_ROOT / "core" / "bin"
OPTIONAL = REPO_ROOT / "optional"
WORKFLOW = OPTIONAL / "workflows/dual-plane-mission/extension.mjs"
LEGACY = REPO_ROOT / "tests/fixtures/v2.2"
sys.path.insert(0, str(VERIFIERS))
sys.path.insert(0, str(BIN_DIR))
sys.path.insert(0, str(OPTIONAL / "hooks"))
sys.path.insert(0, str(OPTIONAL / "bin"))

import check_artifact  # noqa: E402
import cockpit  # noqa: E402
import continuation_gate  # noqa: E402
import session_doctor  # noqa: E402
import guardrails  # noqa: E402
import set_models  # noqa: E402
import spawn_worker  # noqa: E402
import sync_instructions  # noqa: E402
import verify_html  # noqa: E402
import verify_pr_scope  # noqa: E402
import watch_delta  # noqa: E402


def setUpModule():
    # Discovery, launchers and optional workspace scans must not inherit personal settings.
    home = tempfile.TemporaryDirectory()
    unittest.addModuleCleanup(home.cleanup)
    env = mock.patch.dict(os.environ, HOME=home.name, USERPROFILE=home.name,
                          COPILOT_HOME=str(pathlib.Path(home.name) / ".copilot"))
    env.start()
    os.environ.pop("AGENT_OS_ROLE", None)
    unittest.addModuleCleanup(env.stop)


def bash_for_tests():
    if os.name == "nt":
        shell = pathlib.Path(shutil.which("git")).resolve().parents[1] / "bin/bash.exe"
        if not shell.is_file():
            raise unittest.SkipTest("Git Bash not installed")
        return str(shell)
    return "bash"


class TestGuardrails(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = pathlib.Path(temp.name)
        self.state = self.home / "state"
        self.env = dict(os.environ, HOME=temp.name, USERPROFILE=temp.name, COPILOT_HOME=str(self.home / "cp"),
                        AGENT_OS_STATE_DIR=str(self.state))

    def hook(self, event=None, raw=None, env_extra=None, **data):
        cmd = [sys.executable, "-B", REPO_ROOT / "core/hooks/guardrails.py"]
        if event:
            cmd.extend([event, "--state-dir", self.state])
        env = {**self.env, **(env_extra or {})}
        proc = subprocess.run(cmd, input=raw if raw is not None else json.dumps(data), env=env,
                              capture_output=True, text=True)
        self.assertEqual((proc.returncode, proc.stderr), (0, ""))
        return json.loads(proc.stdout) if proc.stdout else None

    def ready_work(self):
        folder = self.home / "cp/session-state/session1"
        folder.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(folder / "session.db")
        self.addCleanup(db.close)
        query = ("CREATE TABLE IF NOT EXISTS agent_os_work(outcome TEXT, next_step TEXT); "
                 "INSERT OR REPLACE INTO agent_os_work(rowid,outcome,next_step) "
                 "VALUES(1,'final decision','private information');")
        return db, dict(sessionId="session1", toolName="sql", toolCallId="call-1", toolArgs={"query": query},
                        toolResult={"resultType": "success"})

    def execute_work(self, db, call, query=None):
        if query is not None:
            call = {**call, "toolArgs": {"query": query}}
        self.hook("pre-tool", **call)
        db.executescript(call["toolArgs"]["query"])
        return self.hook("post-tool", **call)

    def test_side_question_keeps_context_but_cannot_authorize_a_retry(self):
        db, call = self.ready_work()
        stop = dict(sessionId="session1", stopReason="end_turn", stopHookActive=False)
        opt_in = {"AGENT_OS_STOP_CHECK": "1"}
        self.assertEqual(self.execute_work(db, call), {"additionalContext": guardrails.SCOPE_CHECK})
        notice = self.hook("user-prompt", sessionId="session1", prompt="By the way, which version?")
        self.assertIn(guardrails.STEERING, notice["additionalContext"])
        self.assertNotIn("private information", json.dumps(notice))
        self.assertIsNone(self.hook("agent-stop", env_extra=opt_in, **stop))
        self.assertIsNone(self.execute_work(db, call, "UPDATE agent_os_work SET next_step='test the new result'"))
        self.assertIsNone(self.hook("agent-stop", **stop))
        self.assertIsNone(self.execute_work(db, call, "UPDATE agent_os_work SET next_step='verify opt-in retry'"))
        self.assertEqual(self.hook("agent-stop", env_extra=opt_in, **stop)["decision"], "block")
        followup = self.hook("user-prompt", sessionId="session1", prompt="What about the deadline?")
        self.assertIn(guardrails.STEERING, followup["additionalContext"])
        self.assertIsNone(self.hook("agent-stop", env_extra=opt_in, **stop))

    def test_check_outcome_when_registered_not_on_reads_or_step_changes(self):
        db, call = self.ready_work()
        notice = self.execute_work(db, call)
        self.assertEqual(notice, {"additionalContext": guardrails.SCOPE_CHECK})
        self.assertIsNone(self.execute_work(db, call, "SELECT outcome FROM agent_os_work"))
        self.assertIsNone(self.execute_work(db, call, "UPDATE agent_os_work SET next_step='inspect output'"))
        db.execute("CREATE TABLE todos(id TEXT PRIMARY KEY,title TEXT,description TEXT,status TEXT)")
        self.assertIsNone(self.execute_work(db, call, "INSERT INTO todos VALUES ('2','also private',NULL,'pending')"))
        self.assertEqual(self.execute_work(db, call, "UPDATE todos SET status='in_progress'"), notice)
        self.assertNotIn("private", json.dumps(notice))
        self.assertNotIn("private", (self.state / "session-session1.json").read_text())
        self.assertEqual(self.execute_work(db, call, "UPDATE todos SET status='blocked'"),
                         {"additionalContext": guardrails.RECONCILE})

    def test_bookmark_follows_the_request_across_steering_reframing_and_rotation(self):
        db, call = self.ready_work()
        path = self.home / "cp/session-state/session1/events.jsonl"
        old = {"type": "user.message", "id": "old", "data": {"content": "Other work"}}
        first = {"type": "user.message", "id": "first", "data": {"content": "Fix the missing total"}}
        aside = {"type": "user.message", "id": "aside", "data": {"delivery": "steering", "content": "How?"}}
        path.write_bytes(b"\r\n".join(map(record_bytes, [old, first, aside, {**old, "agentId": "child"}])))
        opened = self.execute_work(db, call)["additionalContext"]
        ref = re.search(r"--requests session1 --since ([0-9a-f]+)", opened)[1]
        self.assertNotIn("missing total", opened)
        self.assertNotIn("missing total", (self.state / "session-session1.json").read_text())
        path.replace(path.with_name("archive.jsonl"))
        link = {"type": "session.journal_link", "data": {"previousFile": "archive.jsonl"}}
        answer = {"type": "human_response.recorded", "data": {"actor": "human_response",
                  "response": {"responseKind": "ask_user", "message": "Scope?", "content": "local"}}}
        path.write_bytes(b"\n".join(map(record_bytes, [link, {**first, "checkpoint": True}, answer])))
        self.assertIn(ref, self.hook("user-prompt", sessionId="session1", prompt="Update?")["additionalContext"])
        renamed = self.execute_work(db, call, "UPDATE agent_os_work SET outcome='just a plan'")
        closed = self.execute_work(db, call, "DELETE FROM agent_os_work")
        for notice in (renamed, closed):
            self.assertIn(ref, notice["additionalContext"])
        result = subprocess.run([sys.executable, "-B", BIN_DIR / "session_doctor.py",
                                 "--requests", "session1", "--since", ref],
                                env=self.env, capture_output=True, text=True, check=True)
        inputs = json.loads(result.stdout)["requests"]
        self.assertEqual([r["excerpt"] for r in inputs], ["Fix the missing total", "How?", 'Scope? "local"'])
        self.assertNotIn(ref, (self.state / "session-session1.json").read_text())
        path.write_bytes(record_bytes(old))
        with self.assertRaisesRegex(ValueError, "bookmark not found"):
            session_doctor.request_trail(self.home / "cp", "session1", since=ref)
        self.assertNotIn(ref, self.execute_work(db, call)["additionalContext"])

    def test_bookmark_normalizes_the_root_but_not_a_redirected_session(self):
        root = self.home / "cp/session-state"
        path = root / "one" / "events.jsonl"
        path.parent.mkdir(parents=True)
        event = {"type": "user.message", "id": "req", "data": {"content": "Compare"}}
        path.write_bytes(record_bytes(event))
        alias = root / ".." / "session-state" / "one" / "events.jsonl"
        self.assertEqual(guardrails.opening_request(alias), guardrails.request_ref(event))
        if os.name != "nt":
            (root / "other").symlink_to(path.parent, target_is_directory=True)
            self.assertIsNone(guardrails.opening_request(root / "other" / "events.jsonl"))

    def test_bookmark_never_uses_a_request_before_clear_or_an_ambiguous_queue(self):
        path = self.home / "events.jsonl"
        request = {"type": "user.message", "id": "one", "data": {"content": "Unrelated task"}}
        for last in ({"type": "session.context_cleared", "data": {}},
                     {"type": "user.message", "id": "two", "data": {"delivery": "queued", "content": "Wait"}},
                     {"type": "user.message", "id": "three", "data": {"source": "schedule-1", "content": "Run"}}):
            path.write_bytes(b"\n".join(map(record_bytes, [request, last])))
            self.assertIsNone(guardrails.opening_request(path))

    def test_native_rollover_keeps_only_the_original_locator_without_a_second_wakeup(self):
        db, call = self.ready_work()
        path = self.home / "cp/session-state/session1/events.jsonl"
        request = {"type": "user.message", "id": "first", "data": {"content": "private original"}}
        path.write_bytes(record_bytes(request))
        self.execute_work(db, call)
        ref = guardrails.request_ref(request)
        stop = dict(sessionId="session1", stopReason="end_turn", stopHookActive=False)
        chain = [
            {"type": "tool.execution_start", "data": {"toolName": "new_context", "toolCallId": "a"}},
            {"type": "hook.end", "data": {}},
            {"type": "session.context_cleared", "data": {"initialMessage": "private continuation"}},
            {"type": "tool.execution_complete", "data": {"toolCallId": "a", "success": True}},
            {"type": "assistant.turn_end", "data": {}},
            {"type": "hook.start", "data": {}},
        ]
        path.write_bytes(b"\r\n".join(map(record_bytes, [request, *chain])) + b"\r\n")
        self.assertIsNone(self.hook("agent-stop", **stop))
        note = self.hook("user-prompt", sessionId="session1", prompt="private continuation")
        self.assertIn(ref, note["additionalContext"])
        self.assertNotIn("private", (self.state / "session-session1.json").read_text())
        recovery = {"type": "user.message", "data": {"source": "session-memory-rollover",
                    "interactionId": "automatic", "content": "recovered"}}
        turn = {"type": "assistant.turn_start", "data": {"interactionId": "automatic", "turnId": "6"}}
        with path.open("ab") as stream:
            stream.write(b"\n".join(map(record_bytes, [recovery, turn])) + b"\n")
        steer = self.hook("user-prompt", sessionId="session1", prompt="Wait")
        self.assertIn(ref, steer["additionalContext"])
        original = session_doctor.request_trail(self.home / "cp", "session1", since=ref)
        self.assertEqual([r["excerpt"] for r in original["requests"]], ["private original"])
        self.assertIsNone(self.hook("agent-stop", **stop))
        self.execute_work(db, call, "DELETE FROM agent_os_work")
        with path.open("ab") as stream:
            stream.write(record_bytes({"type": "tool.execution_complete", "data": {"result": "x" * 82000}}) + b"\n")
        self.assertIsNone(self.hook("user-prompt", sessionId="session1", prompt="How?"))
        with path.open("ab") as stream:
            stream.write(record_bytes(turn) + b"\n")
        self.assertNotIn("--since", self.hook("user-prompt", sessionId="session1", prompt="How?")["additionalContext"])
        self.execute_work(db, call)
        with path.open("ab") as stream:
            stream.write(record_bytes(CLEAR) + b"\n")
        note = self.hook("user-prompt", sessionId="session1", prompt="private continuation")
        self.assertNotIn(ref, note["additionalContext"])
        for index, change in [(0, {"agentId": "other"}), (0, {"isReplay": True}),
                              (3, {"data": {"toolCallId": "a", "success": False}}),
                              (3, {"data": {"toolCallId": "b", "success": True}}),
                              (4, {"type": "user.message"}), (0, {})]:
            with self.subTest(index=index, change=change):
                trial = list(chain)
                trial[index] = {**trial[index], **change}
                path.write_bytes(b"\n".join(map(record_bytes, trial)))
                state = {"work_origin": ref}
                guardrails.prompt_notice(state, path, None, None, prompt="private continuation" if change else "new")
                self.assertNotIn("work_origin", state)
                if change:
                    self.assertFalse(guardrails.native_rollover(path))
        big = {"type": "session.info", "data": {"value": "x" * (guardrails.MAX_SCAN_BYTES + 1)}}
        for events, keep in [([CLEAR, compaction()], False), ([dict(CLEAR, isReplay=True)], True),
                             ([dict(CLEAR, data={"agentTaskId": "child"})], True),
                             ([CLEAR, *chain], False), ([CLEAR, big, *chain], False),
                             ([big, request, *chain], True)]:
            path.write_bytes(b"\n".join(map(record_bytes, events)))
            state = {"work_origin": ref}
            guardrails.prompt_notice(state, path, None, None, prompt="private continuation")
            self.assertEqual("work_origin" in state, keep)

    def test_long_turn_reports_each_threshold_before_the_next_prompt_without_consuming_reset(self):
        path = self.home / "cp/session-state/session1/events.jsonl"
        path.parent.mkdir(parents=True)
        args = dict(sessionId="session1", toolName="task", toolArgs={"agent_type": "source-scout"},
                    toolResult={"resultType": "success"})
        path.write_bytes(record_bytes(usage_record(61000)) + b"\n")
        self.assertIsNone(self.hook("post-tool", **{**args, "toolResult": {"resultType": "failure"}}))
        self.assertIn("context budget", self.hook("post-tool", **args)["additionalContext"])
        self.assertIsNone(self.hook("post-tool", **args))
        self.assertIsNone(self.hook("user-prompt", sessionId="session1"))
        with path.open("ab") as stream:
            stream.write(record_bytes(usage_record(79000)) + b"\n")
        self.assertIn("context handoff", self.hook("post-tool", **args)["additionalContext"])
        self.assertIsNone(self.hook("user-prompt", sessionId="session1"))
        with path.open("ab") as stream:
            stream.write(record_bytes(compaction()) + b"\n" + record_bytes(usage_record(12000)))
        self.assertIsNone(self.hook("post-tool", **args))
        self.assertIn(guardrails.ANCHOR, self.hook("user-prompt", sessionId="session1")["additionalContext"])

    def test_untracked_steering_finds_the_current_request_without_arming_a_restart(self):
        path = self.home / "cp/session-state/session1/events.jsonl"
        path.parent.mkdir(parents=True)
        start = {"type": "user.message", "id": "initial", "data": {"interactionId": "current", "content": "Fix totals"}}
        turn = {"type": "assistant.turn_start", "data": {"interactionId": "current", "turnId": "2"}}
        extra = {"type": "user.message", "data": {"interactionId": "current", "content": "Only local",
                                                      "delivery": "steering"}}
        path.write_bytes(b"\n".join(map(record_bytes, [start, extra, {"asset": "x" * (5 * 1024 * 1024)}, turn])))
        note = self.hook("user-prompt", sessionId="session1", prompt="How will you test?")
        ref = re.search(r"--since ([0-9a-f]+)", note["additionalContext"])[1]
        trail = session_doctor.request_trail(self.home / "cp", "session1", since=ref)
        self.assertEqual([i["excerpt"] for i in trail["requests"]], ["Fix totals", "Only local"])
        self.assertNotIn("Fix totals", note["additionalContext"])
        self.assertIsNone(self.hook("agent-stop", sessionId="session1", stopReason="end_turn", stopHookActive=False))
        with path.open("ab") as stream:
            stream.write(b"\n" + record_bytes({"type": "assistant.turn_end", "data": {}}))
        self.assertIsNone(self.hook("user-prompt", sessionId="session1", prompt="A new question"))

    def test_replay_and_automatic_checkpoint_cannot_replace_a_later_boundary(self):
        path = self.home / "cp/session-state/session1/events.jsonl"
        path.parent.mkdir(parents=True)
        first = {"type": "user.message", "id": "one", "data": {"content": "Publish"}}
        hold = {"type": "user.message", "id": "two", "data": {"content": "Plan only"}}
        checkpoint = {"type": "user.message", "__copilotOriginatingMessageId": "two",
                      "data": {"delivery": "queued", "content": guardrails.RECHECK}}
        path.write_bytes(b"\n".join(map(record_bytes, [first, CLEAR, hold, {**first, "isReplay": True}, checkpoint])))
        ref = guardrails.opening_request(path)
        self.assertEqual(ref, guardrails.request_ref(hold))
        trail = session_doctor.request_trail(self.home / "cp", "session1", since=ref)
        self.assertEqual([i["excerpt"] for i in trail["requests"]], ["Plan only"])
        self.assertEqual(trail["automatic_rechecks"], 1)

    def test_finishing_one_of_two_active_outcomes_still_prompts_reconciliation(self):
        db, call = self.ready_work()
        db.executescript("CREATE TABLE todos(id TEXT PRIMARY KEY,title TEXT,description TEXT,status TEXT);"
                         "INSERT INTO todos VALUES ('a','output A',NULL,'in_progress'),"
                         "('b','output B',NULL,'in_progress');")
        notice = self.execute_work(db, call, "UPDATE todos SET status='done' WHERE id='a'")
        self.assertEqual(notice, {"additionalContext": guardrails.RECONCILE})
        self.assertIsNone(self.hook("agent-stop", sessionId="session1", stopReason="end_turn", stopHookActive=False))

    def test_changing_or_finishing_an_outcome_reconciles_without_restarting(self):
        db, call = self.ready_work()
        self.execute_work(db, call)
        for query in ("UPDATE agent_os_work SET outcome='narrower fix'", "DELETE FROM agent_os_work"):
            notice = self.execute_work(db, call, query)
            self.assertEqual(notice, {"additionalContext": guardrails.RECONCILE})
        self.assertIsNone(self.hook("agent-stop", sessionId="session1", stopReason="end_turn", stopHookActive=False))
        self.assertIsNone(self.hook("user-prompt", sessionId="session1"))

    def test_native_progress_keeps_same_goal_and_steering_does_not_hide_compaction(self):
        db, call = self.ready_work()
        db.execute("CREATE TABLE todos(id TEXT PRIMARY KEY,title TEXT,description TEXT,status TEXT)")
        self.execute_work(db, call, "INSERT INTO todos VALUES ('1','deliver the result','one','in_progress')")
        self.assertIsNone(self.execute_work(db, call, "UPDATE todos SET description='two'"))
        self.hook("pre-compact", sessionId="session1")
        note = self.hook("user-prompt", sessionId="session1", prompt="Wait for me")["additionalContext"]
        self.assertIn(guardrails.ANCHOR, note)
        self.assertIn(guardrails.STEERING, note)
        self.assertIsNone(self.hook("agent-stop", sessionId="session1", stopReason="end_turn", stopHookActive=False))

    def test_unfinished_step_rechecks_once_only_for_its_request(self):
        db, call = self.ready_work()
        stop = dict(sessionId="session1", stopReason="end_turn", stop_hook_active=False)
        opt_in = {"AGENT_OS_STOP_CHECK": "1"}
        self.assertIsNone(self.hook("agent-stop", env_extra=opt_in, **stop))
        self.execute_work(db, call)
        # Default stop behavior is silent so completed turns never trigger an empty checkpoint spin.
        self.assertIsNone(self.hook("agent-stop", **stop))
        self.execute_work(db, call, "UPDATE agent_os_work SET next_step='verify opt-in'")
        self.assertIsNone(self.hook("agent-stop", env_extra=opt_in, agentId="child", **stop))
        self.assertIsNone(self.hook("agent-stop", env_extra=opt_in, **{**stop, "sessionId": "other"}))
        result = self.hook("agent-stop", env_extra=opt_in, **stop)
        self.assertEqual(result["decision"], "block")
        self.assertNotIn("private information", result["reason"])
        self.assertIsNone(self.hook("agent-stop", env_extra=opt_in, **stop))
        self.execute_work(db, call, "UPDATE agent_os_work SET next_step='next'")
        self.assertIsNone(self.hook("agent-stop", env_extra=opt_in, **{**stop, "stop_hook_active": True}))
        self.execute_work(db, call)
        db.execute("DELETE FROM agent_os_work")
        db.commit()
        self.assertIsNone(self.hook("agent-stop", env_extra=opt_in, **stop))

    def test_new_input_or_interruption_retires_pending_step(self):
        db, call = self.ready_work()
        stop = dict(sessionId="session1", stopReason="end_turn", stopHookActive=False)
        opt_in = {"AGENT_OS_STOP_CHECK": "1"}
        self.execute_work(db, call)
        self.hook("user-prompt", sessionId="session1", prompt="Pause")
        self.assertIsNone(self.hook("agent-stop", env_extra=opt_in, **stop))
        self.execute_work(db, call, "UPDATE agent_os_work SET next_step='next'")
        self.assertIsNone(self.hook("agent-stop", env_extra=opt_in, **{**stop, "stopReason": "cancelled"}))
        for changed in ({"agentId": "child"}, {"toolResult": {"resultType": "failure"}}):
            self.execute_work(db, {**call, **changed}, "UPDATE agent_os_work SET next_step=next_step||'a'")
            self.assertIsNone(self.hook("agent-stop", env_extra=opt_in, **stop))
        self.hook("pre-tool", **call)
        self.hook("user-prompt", sessionId="session1", prompt="New scope")
        db.executescript(call["toolArgs"]["query"])
        self.hook("post-tool", **call)
        self.assertIsNone(self.hook("agent-stop", env_extra=opt_in, **stop))

    def test_only_a_real_current_record_change_can_resume(self):
        db, call = self.ready_work()
        stop = dict(sessionId="session1", stopReason="end_turn", stopHookActive=False)
        opt_in = {"AGENT_OS_STOP_CHECK": "1"}
        db.executescript(call["toolArgs"]["query"])
        for sql in ("SELECT '; INSERT INTO agent_os_work'", "UPDATE agent_os_work SET outcome=outcome",
                    "INSERT INTO agent_os_work(rowid,outcome,next_step) VALUES(1,'B','B') ON CONFLICT DO NOTHING"):
            self.execute_work(db, call, sql)
            self.assertIsNone(self.hook("agent-stop", env_extra=opt_in, **stop))
        self.execute_work(db, call, "UPDATE agent_os_work SET outcome='B',next_step='B' WHERE rowid=1")
        self.assertEqual(self.hook("agent-stop", env_extra=opt_in, **stop)["decision"], "block")

    def test_native_todos_only_resume_newly_active_work(self):
        db, call = self.ready_work()
        stop = dict(sessionId="session1", stopReason="end_turn", stop_hook_active=False)
        opt_in = {"AGENT_OS_STOP_CHECK": "1"}
        db.executescript("CREATE TABLE todos(id TEXT PRIMARY KEY,title TEXT,description TEXT,status TEXT);"
                         "INSERT INTO todos VALUES ('old','other',NULL,'in_progress');")
        self.execute_work(db, call, "INSERT INTO todos VALUES ('new','verify',NULL,'pending')")
        self.assertIsNone(self.hook("agent-stop", env_extra=opt_in, **stop))
        for status in ("done", "blocked"):
            self.execute_work(db, call, "UPDATE todos SET status='in_progress' WHERE id='new'")
            self.execute_work(db, call, f"UPDATE todos SET status='{status}' WHERE id='new'")
            self.assertIsNone(self.hook("agent-stop", env_extra=opt_in, **stop))
        self.execute_work(db, call, "UPDATE todos SET status='in_progress' WHERE id='new'")
        self.execute_work(db, call, "SELECT * FROM todos")
        self.assertEqual(self.hook("agent-stop", env_extra=opt_in, **stop)["decision"], "block")
        self.assertIsNone(self.hook("agent-stop", env_extra=opt_in, **stop))

    def test_flag_is_consumed_once_in_its_own_session(self):
        self.assertIsNone(self.hook(hook_event_name="PreCompact", session_id="abc"))
        flag = self.state / "compacted-abc.flag"
        self.assertEqual(json.loads(flag.read_text()), {"summary_count": None})
        self.assertIsNone(self.hook("user-prompt", sessionId="other"))
        note = self.hook(hook_event_name="UserPromptSubmit", session_id="abc")
        self.assertEqual(note, {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit",
                                                       "additionalContext": guardrails.ANCHOR}})
        self.assertFalse(flag.exists())
        self.assertIsNone(self.hook("user-prompt", sessionId="abc"))

    def test_summary_delta_alone_and_together_with_flag(self):
        workspace = self.home / "cp/session-state/abc/workspace.yaml"
        workspace.parent.mkdir(parents=True)
        for count, compact, expected in ((2, False, False), (2, False, False), (3, False, True),
                                         (3, False, False), (4, True, True), (4, False, False)):
            workspace.write_text(f"session: abc\nsummary_count: {count}\n")
            if compact:
                self.hook("pre-compact", sessionId="abc")
            self.assertEqual(bool(self.hook(eventType="userPromptSubmitted", sessionId="abc")), expected)

    def test_flag_and_summary_are_one_event_before_or_after_prompt(self):
        for timing in ("before", "after"):
            with self.subTest(timing=timing):
                workspace = self.home / "cp/session-state" / timing / "workspace.yaml"
                workspace.parent.mkdir(parents=True)
                workspace.write_text("summary_count: 7\n")
                self.hook("pre-compact", sessionId=timing)  # No prior prompt baseline.
                if timing == "before":
                    workspace.write_text("summary_count: 8\n")
                expected = {"additionalContext": guardrails.ANCHOR}
                self.assertEqual(self.hook("user-prompt", sessionId=timing), expected if timing == "before" else None)
                self.assertIsNone(self.hook("user-prompt", sessionId=timing))
                workspace.write_text("summary_count: 8\n")
                self.assertEqual(self.hook("user-prompt", sessionId=timing), expected if timing == "after" else None)
                workspace.write_text("summary_count: 9\n")  # Independent summary-only event.
                self.assertEqual(self.hook("user-prompt", sessionId=timing), expected)
                self.assertIsNone(self.hook("user-prompt", sessionId=timing))

    def test_corrupt_state_recovers_and_consumes_flag(self):
        for bad in ('{"edits":', json.dumps({"summary_count": "bad", "edits": "bad"})):
            with self.subTest(bad=bad):
                sid = f"s{abs(hash(bad)) % 1000}"
                self.hook("pre-compact", sessionId=sid)
                path = self.state / f"session-{sid}.json"
                path.write_text(bad)
                self.assertEqual(self.hook("user-prompt", sessionId=sid), {"additionalContext": guardrails.ANCHOR})
                self.assertIsNone(self.hook("user-prompt", sessionId=sid))
                self.assertFalse((self.state / f"compacted-{sid}.flag").exists())

    def test_flag_with_initially_missing_workspace_tracks_observed_baseline(self):
        # Case 1: workspace not yet written when prompt arrives -> first summary establishes baseline without replay.
        ws_delay = self.home / "cp/session-state/delay/workspace.yaml"
        ws_delay.parent.mkdir(parents=True)
        self.hook("pre-compact", sessionId="delay")
        anchor = {"additionalContext": guardrails.ANCHOR}
        self.assertEqual(self.hook("user-prompt", sessionId="delay"), anchor)
        ws_delay.write_text("summary_count: 1\n")
        self.assertIsNone(self.hook("user-prompt", sessionId="delay"))
        ws_delay.write_text("summary_count: 2\n")
        self.assertEqual(self.hook("user-prompt", sessionId="delay"), anchor)

        # Case 2: no pre-compaction snapshot, workspace already at 1 when prompt arrives -> saves 1, so next bump to 2 fires.
        ws_vis = self.home / "cp/session-state/vis/workspace.yaml"
        ws_vis.parent.mkdir(parents=True)
        self.hook("pre-compact", sessionId="vis")
        ws_vis.write_text("summary_count: 1\n")
        self.assertIsNone(self.hook("user-prompt", sessionId="vis"))
        self.assertEqual(json.loads((self.state / "session-vis.json").read_bytes())["summary_count"], 1)
        self.assertIsNone(self.hook("user-prompt", sessionId="vis"))
        ws_vis.write_text("summary_count: 2\n")
        self.assertEqual(self.hook("user-prompt", sessionId="vis"), anchor)

    def test_edit_survives_brief_lock_contention(self):
        lock = self.state / ".session-s.lock"
        lock.mkdir(parents=True)
        release = threading.Timer(.8, lock.rmdir)
        release.start()
        try:
            guardrails.handle("post-tool", {"sessionId": "s", "toolName": "edit", "toolArgs": {"path": "a"}}, self.state)
        finally:
            release.join()
        self.assertEqual(json.loads((self.state / "session-s.json").read_text())["edits"], {"a": 1})

    def test_schedule_only_asks_for_unambiguous_short_creates(self):
        def schedule(name, **args):
            return self.hook("pre-tool", toolName=name, toolArgs=json.dumps(args))
        for cadence in ("5m", "15m", "30s", "900sec", "0.2h", "15 min", "0.01day",
                        "*/5 * * * *", "* * * * *", "0,15,30,45 * * * *", "0-59/5 8-17 * * MON-FRI",
                        "0-20/10 * * * *", "*/15,10 * * * *", "0,10,20 * * * *", "0,0,15,30 * * * *",
                        "0-59/19 * * * *", "3,53 * * * *", "5,55 9,10 * * *", "10-11 9 * * *"):
            field = "cron" if "*" in cadence else "interval"
            with self.subTest(cadence=cadence):
                ans = schedule("manage_schedule", action="create", **{field: cadence})
                self.assertEqual(ans["permissionDecision"], "ask")
                self.assertIn("watch_delta.py", ans["permissionDecisionReason"])
        for interval in ("30m", "1h", "1hr", "901s", "often", "0.2", ""):
            self.assertIsNone(schedule("manage_schedule", action="create", interval=interval, cron="* * * * *"))
        for cron in ("0 9 * * 1-5", "0 1,3,7 * * *", "*/20 * * * *", "*/0 * * * *", "* * * *",
                     "0,30 * * * *", "*/30 * * * *", "1,1 * * * *", "1,17,33 * * * *", "* 50 * * *",
                     "5,55 9 * * *", "unclear * * * *", "*/5,60 * * * *"):
            self.assertIsNone(schedule("manage_schedule", action="create", cron=cron))
        for action in ("stop", "list", "wakeup"):
            self.assertIsNone(schedule("manage_schedule", action=action, interval="1s"))
        self.assertIsNone(schedule("another_tool", action="create", interval="1s"))
        self.assertFalse(self.state.exists())

    def test_pre_tool_and_post_tool_native_envelopes(self):
        args = {"action": "create", "interval": "15m"}
        decision = {"permissionDecision": "ask", "permissionDecisionReason": guardrails.BRAKE}
        self.assertEqual(self.hook("pre-tool", toolName="manage_schedule", toolArgs=args), decision)
        self.assertEqual(self.hook("pre-tool", tool_name="manage_schedule", tool_input=args),
                         {"hookSpecificOutput": {"hookEventName": "PreToolUse", **decision}})
        result = {}
        for sid, event in (("camel", {"eventType": "postToolUse", "toolName": "edit", "toolArgs": {"path": "a"}}),
                           ("snake", {"hook_event_name": "PostToolUse", "tool_name": "Edit", "tool_input": {"file_path": "a"}})):
            event["sessionId" if sid == "camel" else "session_id"] = sid
            for _ in range(3):
                self.assertIsNone(self.hook(**event))
            result[sid] = self.hook(**event)
        self.assertEqual(set(result["camel"]), {"additionalContext"})
        self.assertEqual(result["snake"], {"hookSpecificOutput": {"hookEventName": "PostToolUse", **result["camel"]}})
        self.hook("pre-compact", session_id="s")
        self.assertEqual(self.hook("user-prompt", session_id="s"),
                         {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": guardrails.ANCHOR}})

    def test_patch_counts_each_target_once_in_hook_and_doctor(self):
        patch = ("*** Begin Patch\r\n*** Update File: a\r\n@@\r\n+text\r\n*** Add File: b\r\n+file\r\n"
                 "*** Delete File: c\r\n*** Update File: ./a\r\n@@\r\n+again\r\n*** End Patch")
        trace = self.home / "events.jsonl"
        events = []
        for i, args in enumerate([patch, {"patch": patch}, {"input": patch}, patch], 1):
            events.append({"type": "tool.execution_start", "data": {"toolName": "apply_patch", "arguments": args}})
            note = self.hook("post-tool", sessionId="p", toolName="apply_patch", toolArgs=args)
            if i < 4:
                self.assertIsNone(note)
        self.assertEqual(re.findall(r"edited (\w+) 4 times", note["additionalContext"]), ["a", "b", "c"])
        trace.write_text("\n".join(map(json.dumps, events)))
        counts = [("a", 4), ("b", 4), ("c", 4)]
        self.assertEqual(list(session_doctor.scan_session(trace, True)["main_edits"].items()), counts)
        self.assertEqual(list(json.loads((self.state / "session-p.json").read_text())["edits"].items()), counts)

    def test_main_edits_throttle_and_skip_subagents(self):
        path = "Work/File.md"
        for i in range(1, 9):
            self.assertIsNone(self.hook("post-tool", toolName="edit", sessionId="abc", agentId="child",
                                        toolArgs={"path": path}))
            if i % 2:
                note = self.hook("post-tool", tool_name="Edit", session_id="abc", tool_input={"file_path": path})
            else:
                spelling = path.lower() if os.name == "nt" else path
                patch = f"*** Begin Patch\n*** Update File: {spelling}\n@@\n+text\n*** End Patch"
                note = self.hook("post-tool", toolName="apply_patch", sessionId="abc", toolArgs=patch)
            if i % 4:
                self.assertIsNone(note)
            else:
                self.assertIn("churn check", note["additionalContext"])
                self.assertIn(f" {i} times", note["additionalContext"])

    def test_verifier_third_dispatch_and_session_isolation(self):
        args = {"agent_type": "clean-verifier"}
        self.assertIsNone(self.hook("post-tool", tool_name="Agent", session_id="a", agent_id="child", tool_input=args))
        for sid, tool, expected in (("a", "task", 0), ("a", "Agent", 0), ("b", "task", 0),
                                    ("a", "task", 3), ("a", "task", 4)):
            note = self.hook("post-tool", sessionId=sid, toolName=tool, toolArgs=json.dumps(args))
            if expected:
                self.assertIn(f"convergence check] Completed {expected}", note["additionalContext"])
            else:
                self.assertIsNone(note)

    def test_builder_child_and_background_verifier_do_not_advance_principal_guards(self):
        edit = dict(toolName="edit", toolArgs={"path": "a"})
        verify = dict(toolName="task", toolArgs={"agent_type": "clean-verifier"})
        self.env["AGENT_OS_ROLE"] = "builder"
        for data in (edit, verify):
            self.assertIsNone(self.hook("post-tool", sessionId="s", **data))
        del self.env["AGENT_OS_ROLE"]
        for key in ("agentId", "agent_id"):
            for data in (edit, verify):
                self.assertIsNone(self.hook("post-tool", sessionId="s", **{key: "child"}, **data))
        self.assertIsNone(self.hook("post-tool", sessionId="s", toolName="task",
                                    toolArgs={**verify["toolArgs"], "mode": "background"}))
        self.assertFalse(self.state.exists())
        for i in range(1, 4):
            note = self.hook("post-tool", sessionId="s", **verify)
            if i < 3:
                self.assertIsNone(note)
            else:
                self.assertIn("Completed 3", note["additionalContext"])

    def test_fail_open_and_prune_only_stale_owned_state(self):
        for raw in ("{", "[]", '{"sessionId":[]}', "null", ""):
            self.assertIsNone(self.hook("pre-compact", raw=raw))
        self.assertIsNone(self.hook("pre-compact", sessionId="../outside"))
        self.assertFalse(self.state.exists())
        self.state.mkdir()
        old = ["session-old.json", "compacted-old.flag", "user.json"]
        for name in old:
            (self.state / name).touch()
            os.utime(self.state / name, (0, 0))
        self.env["AGENT_OS_STATE_DIR"] = str(self.home / "unused")
        self.assertIsNone(self.hook("pre-compact", sessionId="new"))
        self.assertEqual({p.name for p in self.state.iterdir()}, {"compacted-new.flag", "user.json"})
        self.assertFalse((self.home / "unused").exists())


def usage_record(inp, lim=100_000, interaction="conversation-agent", **usage):
    return {"type": "session.usage_record",
            "data": {"usage": {"interactionType": interaction, "inputTokens": inp, "maxPromptTokens": lim, **usage}}}


def compaction(success=True, outcome="applied"):
    return {"type": "session.compaction_complete", "data": {"success": success, "outcome": outcome}}


CLEAR = {"type": "session.context_cleared", "data": {}}


def record_bytes(event):
    return json.dumps(event, ensure_ascii=False).encode("utf-8")


class TestContextLifecycle(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        home = pathlib.Path(temp.name)
        env = mock.patch.dict(os.environ, COPILOT_HOME=str(home))
        env.start()
        self.addCleanup(env.stop)
        self.root = home / "state"
        self.state_file = self.root / "session-s.json"
        self.events = home / "session-state/s/events.jsonl"
        self.events.parent.mkdir(parents=True)

    def append(self, *rows):
        with self.events.open("ab") as stream:
            for row in rows:
                stream.write(record_bytes(row) + b"\n")

    def hook(self, event="user-prompt", **data):
        return guardrails.handle(event, {"sessionId": "s", **data}, self.root)

    def state(self):
        return json.loads(self.state_file.read_bytes())

    def assert_cursor(self, pos):
        state = self.state()
        self.assertEqual(state["context_seen_pos"], pos)
        self.assertEqual(state["context_seen_fp"], guardrails.file_fingerprint(self.events, pos))

    def test_flag_with_vanished_journal_or_yaml_is_not_bare(self):
        yaml = self.events.with_name("workspace.yaml")
        for source in ("journal", "yaml", "yaml_empty"):
            with self.subTest(source=source):
                self.append(usage_record(76_000))
                self.hook()
                if source != "journal":
                    self.events.unlink()
                    yaml.write_text("summary_count: 0\n" if source == "yaml" else "session: s\n")
                self.hook("pre-compact")
                self.events.unlink(missing_ok=True)
                yaml.unlink(missing_ok=True)
                self.assertIsNone(self.hook())
                self.assertEqual(self.state()["context_stage"], 75)
                self.state_file.unlink()

    def test_flag_excludes_completion_after_cursor_but_before_flag(self):
        self.append(usage_record(76_000))
        self.hook()
        self.assert_cursor(self.events.stat().st_size)
        with self.events.open("ab") as stream:
            stream.write(record_bytes(compaction()))  # No trailing LF yet.
        self.hook("pre-compact")
        with self.events.open("ab") as stream:
            stream.write(b"\n")  # Appending only LF must not promote pre-flag completion.
        self.assertIsNone(self.hook())
        self.assertIsNone(self.hook())
        self.assertEqual(self.state()["context_stage"], 75)
        self.append(compaction())
        self.assertEqual(self.hook(), {"additionalContext": guardrails.ANCHOR})

    def test_checkpoint_copies_are_not_live_trace_events(self):
        self.append(usage_record(76_000))
        self.hook()
        initial = self.state()
        for row in (compaction(), CLEAR, usage_record(10_000)):
            with self.subTest(kind=row["type"]):
                copied = {**row, "checkpoint": True}
                self.append(copied)
                self.assertIsNone(guardrails.classify_trace_event(copied))
                self.assertIsNone(self.hook())
                self.assertEqual(self.state(), initial)

    def test_yaml_before_journal_matches_one_late_completion(self):
        yaml = self.events.with_name("workspace.yaml")
        yaml.write_text("summary_count: 4\n")
        self.hook("pre-compact")
        yaml.write_text("summary_count: 5\n")
        self.assertEqual(self.hook(), {"additionalContext": guardrails.ANCHOR})
        self.append(compaction())
        self.assertIsNone(self.hook())
        self.append(compaction())
        self.assertEqual(self.hook(), {"additionalContext": guardrails.ANCHOR})

    def test_delayed_and_fresh_completions_in_one_prompt(self):
        yaml = self.events.with_name("workspace.yaml")
        for flag_timing in ("none", "between", "before_both", "only_fresh"):
            with self.subTest(flag_timing=flag_timing):
                self.events.write_bytes(b"")
                self.state_file.unlink(missing_ok=True)
                yaml.write_text("summary_count: 4\n")
                self.hook()
                yaml.write_text("summary_count: 5\n")
                self.assertEqual(self.hook(), {"additionalContext": guardrails.ANCHOR})
                if flag_timing in ("before_both", "only_fresh"):
                    self.hook("pre-compact")
                if flag_timing != "only_fresh":
                    self.append(compaction())
                if flag_timing == "between":
                    self.hook("pre-compact")
                self.append(compaction(), usage_record(76_000))
                self.assertEqual(self.hook()["additionalContext"],
                                 guardrails.ANCHOR + "\n" + guardrails.context_notice(75, 76, 76_000, 100_000))
                yaml.write_text("summary_count: 6\n")
                self.assertIsNone(self.hook())
                self.assertEqual(self.state()["context_stage"], 75)

    def test_unreadable_yaml_retains_flag_baseline(self):
        yaml = self.events.with_name("workspace.yaml")
        for previous in (None, 2):
            with self.subTest(previous=previous):
                self.state_file.unlink(missing_ok=True)
                if previous is not None:
                    yaml.write_text(f"summary_count: {previous}\n")
                    self.hook()
                yaml.write_text("summary_count: 4\n")
                self.hook("pre-compact")
                yaml.write_bytes(b"\xff")
                self.assertIsNone(self.hook())
                self.assertEqual(self.state()["summary_count"], 4)
                yaml.write_text("summary_count: 5\n")
                self.assertEqual(self.hook(), {"additionalContext": guardrails.ANCHOR})

        # Newer flag baseline (> pending prediction) reconciles before unreadable YAML.
        self.state_file.unlink(missing_ok=True)
        self.events.write_bytes(b"")
        yaml.write_text("summary_count: 7\n")
        self.hook()
        self.append(compaction())  # Predicts 8 (pending_summary_bump=True).
        self.assertEqual(self.hook(), {"additionalContext": guardrails.ANCHOR})
        yaml.write_text("summary_count: 9\n")
        self.hook("pre-compact")
        yaml.write_bytes(b"\xff")
        self.assertIsNone(self.hook())
        self.assertEqual(self.state()["summary_count"], 9)
        self.assertFalse(self.state().get("pending_summary_bump"))
        self.append(compaction(), usage_record(76_000))
        self.assertIn(guardrails.ANCHOR, self.hook()["additionalContext"])
        yaml.write_text("summary_count: 10\n")
        self.assertIsNone(self.hook())
        self.assertEqual(self.state()["context_stage"], 75)

    def test_delayed_yaml_from_before_clear_preserves_post_clear_stage(self):
        yaml = self.events.with_name("workspace.yaml")
        for separate_prompts in (False, True):
            with self.subTest(separate_prompts=separate_prompts):
                self.events.write_bytes(b"")
                self.state_file.unlink(missing_ok=True)
                yaml.write_text("summary_count: 7\n")
                self.hook()
                self.append(compaction())
                if separate_prompts:
                    self.assertEqual(self.hook(), {"additionalContext": guardrails.ANCHOR})
                self.append(CLEAR)
                self.assertIsNone(self.hook())
                self.append(usage_record(76_000))
                self.assertEqual(self.hook()["additionalContext"], guardrails.context_notice(75, 76, 76_000, 100_000))
                yaml.write_text("summary_count: 8\n")
                self.assertIsNone(self.hook())
                self.assertEqual(self.state()["context_stage"], 75)
                yaml.write_text("summary_count: 9\n")
                self.assertEqual(self.hook(), {"additionalContext": guardrails.ANCHOR})
        # Two pre-clear compactions predict +2 (7 -> 9) so delayed YAML 9 preserves post-clear stage 75.
        self.events.write_bytes(b"")
        self.state_file.unlink(missing_ok=True)
        yaml.write_text("summary_count: 7\n")
        self.hook()
        self.append(compaction(), compaction(), CLEAR)
        self.assertIsNone(self.hook())
        self.append(usage_record(76_000))
        self.assertIn("context handoff]", self.hook()["additionalContext"])
        yaml.write_text("summary_count: 9\n")
        self.assertIsNone(self.hook())
        self.assertEqual(self.state()["context_stage"], 75)

    def test_clear_before_flag_allows_post_flag_yaml(self):
        yaml = self.events.with_name("workspace.yaml")
        yaml.write_text("summary_count: 7\n")
        self.append(usage_record(76_000))
        self.hook()
        with self.events.open("ab") as stream:
            stream.write(record_bytes(CLEAR))  # Complete CLEAR without trailing LF.
        self.hook("pre-compact")
        with self.events.open("ab") as stream:
            stream.write(b"\n")  # Appending LF must not reorder CLEAR after preCompact.
        yaml.write_text("summary_count: 8\n")
        self.assertEqual(self.hook(), {"additionalContext": guardrails.ANCHOR})
        self.assertEqual(self.state()["context_stage"], 0)
        self.append(compaction())
        self.assertIsNone(self.hook())

    def test_capped_replacement_with_unknown_usage_preserves_cursor_and_stage(self):
        self.append(usage_record(76_000))
        self.hook()
        initial = self.state()
        self.events.unlink()
        self.append({"asset": "x" * (guardrails.MAX_SCAN_BYTES + 128)}, usage_record(25_000), usage_record(None))
        delta = guardrails.scan_context_delta(self.events, initial["context_seen_pos"], initial["context_seen_fp"],
                                              need_reset_scan=True, reconcile_window=True)
        self.assertEqual((delta["file_reset"], delta["scan_capped"], delta["window_reset"], delta["usage"][0]),
                         (True, True, None, "usage_unknown"))
        self.assertIsNone(self.hook())
        self.assertEqual(self.state(), initial)

    def test_clear_fences_stale_usage_and_resets_without_anchor(self):
        self.append(usage_record(80_000), CLEAR)
        self.assertIsNone(self.hook())
        self.assertEqual(self.state()["context_stage"], 0)
        self.assert_cursor(self.events.stat().st_size)
        self.append(usage_record(80_000))
        self.assertIn("context handoff]", self.hook()["additionalContext"])
        self.append(compaction(), CLEAR)
        self.assertIsNone(self.hook())  # Do not anchor across the clear.
        self.assertEqual(self.state()["context_stage"], 0)
        self.append(CLEAR, usage_record(61_000))
        self.assertIn("context budget]", self.hook()["additionalContext"])
        self.assert_cursor(self.events.stat().st_size)
        self.hook("pre-compact")
        self.append(CLEAR)
        self.assertIsNone(self.hook())
        self.assertEqual(self.state()["context_stage"], 0)
        self.assertFalse((self.root / "compacted-s.flag").exists())

    def test_intervening_low_between_prompts_rearms_only_newest_notice(self):
        self.append(usage_record(75_000))
        self.assertIn("context handoff]", self.hook()["additionalContext"])
        self.append(usage_record(42_000), usage_record(62_000), usage_record(77_000))
        self.assertEqual(self.hook()["additionalContext"], guardrails.context_notice(75, 77, 77_000, 100_000))
        self.assertIsNone(self.hook())

    def test_failed_attempt_consumes_only_its_flag(self):
        self.append(usage_record(78_000))
        self.hook()
        flag = self.root / "compacted-s.flag"
        for failed in (compaction(False), compaction(True, "aborted")):
            with self.subTest(failed=failed):
                initial = self.state()
                self.hook("pre-compact")
                pos = self.events.stat().st_size
                self.assertEqual(json.loads(flag.read_bytes()), {"summary_count": None, "events_pos": pos,
                                                                 "events_fp": guardrails.file_fingerprint(self.events, pos)})
                self.append(failed)
                self.assertIsNone(self.hook())
                self.assertFalse(flag.exists())
                self.assertEqual(self.state(), initial)
                self.append(usage_record(78_000))
                self.assertIsNone(self.hook())

    def test_yaml_can_independently_prove_bump_after_failed_attempt(self):
        yaml = self.events.with_name("workspace.yaml")
        yaml.write_text("summary_count: 7\n")
        self.append(usage_record(78_000))
        self.hook()
        self.hook("pre-compact")
        self.append(compaction(False))
        yaml.write_text("summary_count: 8\n")
        self.assertEqual(self.hook(), {"additionalContext": guardrails.ANCHOR})
        self.assertEqual(self.state()["context_stage"], 0)
        self.assertFalse(self.state().get("pending_summary_bump"))
        self.assertIsNone(self.hook())
        self.append(compaction())
        self.assertEqual(self.hook(), {"additionalContext": guardrails.ANCHOR})

    def test_trace_anchor_then_delayed_yaml_preserves_rearmed_stage(self):
        self.append(compaction())
        self.assertEqual(self.hook(), {"additionalContext": guardrails.ANCHOR})
        self.assertIsNone(self.hook())
        self.assertTrue(self.state()["pending_summary_bump"])
        self.append(usage_record(60_000))
        self.assertIn("context budget]", self.hook()["additionalContext"])
        yaml = self.events.with_name("workspace.yaml")
        yaml.write_text("summary_count: 1\n")
        self.assertIsNone(self.hook())
        self.assertNotIn("pending_summary_bump", self.state())
        self.assertEqual(self.state()["context_stage"], 60)
        # With an established baseline, a trace-only anchor predicts the next count.
        self.append(compaction(), usage_record(61_000))
        self.assertTrue(self.hook()["additionalContext"].startswith(guardrails.ANCHOR + "\n[agent-os context budget]"))
        self.assertEqual(self.state()["summary_count"], 2)
        yaml.write_text("summary_count: 2\n")
        self.assertIsNone(self.hook())
        self.assertEqual(self.state()["context_stage"], 60)
        self.assertNotIn("pending_summary_bump", self.state())

    def test_workspace_only_attempt_preserves_high_stage(self):
        yaml = self.events.with_name("workspace.yaml")
        yaml.write_text("summary_count: 7\n")
        self.append(usage_record(75_000))
        self.hook()
        initial = self.state()
        self.events.unlink()
        self.hook("pre-compact")
        self.assertIsNone(self.hook())
        self.assertEqual(self.state(), initial)
        self.assertFalse((self.root / "compacted-s.flag").exists())

    def test_first_visible_count_with_trace_does_not_predict_an_extra_bump(self):
        self.hook("pre-compact")  # Neither source had a before-snapshot.
        yaml = self.events.with_name("workspace.yaml")
        yaml.write_text("summary_count: 1\n")
        self.append(compaction(), usage_record(25_000))
        self.assertEqual(self.hook(), {"additionalContext": guardrails.ANCHOR})
        self.assertEqual(self.state()["summary_count"], 1)
        self.assert_cursor(self.events.stat().st_size)
        yaml.write_text("summary_count: 2\n")
        self.assertEqual(self.hook(), {"additionalContext": guardrails.ANCHOR})

    def test_first_install_flag_excludes_history_without_losing_new_completion(self):
        self.append(compaction())
        self.hook("pre-compact")
        self.assertIsNone(self.hook())
        self.assertFalse(self.state().get("context_seen_pos"))
        self.assertIsNone(self.hook())  # History must not fire once the flag is gone either.
        self.append(compaction())
        self.assertEqual(self.hook(), {"additionalContext": guardrails.ANCHOR})
        self.assert_cursor(self.events.stat().st_size)

    def test_clear_fences_yaml_and_preceding_success_even_with_flag(self):
        yaml = self.events.with_name("workspace.yaml")
        yaml.write_text("summary_count: 1\n")
        self.append(usage_record(77_000))
        self.hook()
        self.hook("pre-compact")
        self.append(compaction(), CLEAR, usage_record(61_000))
        yaml.write_text("summary_count: 2\n")
        self.assertEqual(self.hook()["additionalContext"], guardrails.context_notice(60, 61, 61_000, 100_000))
        self.assert_cursor(self.events.stat().st_size)
        self.assertEqual(self.state()["summary_count"], 2)
        self.assertIsNone(self.hook())

    def test_yaml_anchor_uses_last_complete_line_and_only_post_flag_failure(self):
        yaml = self.events.with_name("workspace.yaml")
        yaml.write_text("summary_count: 5\n")
        self.append(compaction(False), {"asset": "é"})
        self.hook("pre-compact")  # Older failure is not part of this attempt.
        pos = self.events.stat().st_size
        applied = record_bytes(compaction())
        with self.events.open("ab") as f:
            f.write(applied[:20])
        yaml.write_text("summary_count: 6\n")
        self.assertEqual(self.hook(), {"additionalContext": guardrails.ANCHOR})
        self.assert_cursor(pos)
        self.assertTrue(self.state()["pending_trace_compaction"])
        with self.events.open("ab") as f:
            f.write(applied[20:])  # Clean object, no trailing LF.
        self.assertIsNone(self.hook())
        self.assert_cursor(self.events.stat().st_size)
        self.assertNotIn("pending_trace_compaction", self.state())

    def test_trace_anchor_and_new_window_usage_before_first_prompt(self):
        self.append(compaction(), usage_record(77_000))
        self.assertEqual(self.hook()["additionalContext"],
                         guardrails.ANCHOR + "\n" + guardrails.context_notice(75, 77, 77_000, 100_000))
        self.assertEqual(self.state()["context_stage"], 75)
        self.assert_cursor(self.events.stat().st_size)
        self.append(compaction(), usage_record(42_000), usage_record(57_000))
        self.assertEqual(self.hook(), {"additionalContext": guardrails.ANCHOR})
        self.assertEqual(self.state()["context_stage"], 0)
        self.assertIsNone(self.hook())

    def test_flag_anchor_absorbs_only_one_delayed_trace_completion(self):
        yaml = self.events.with_name("workspace.yaml")
        yaml.write_text("summary_count: 0\n")
        self.events.touch()
        self.hook("pre-compact")
        yaml.write_text("summary_count: 1\n")
        self.assertEqual(self.hook(), {"additionalContext": guardrails.ANCHOR})
        self.assertTrue(self.state()["pending_trace_compaction"])
        self.append(compaction(), usage_record(77_000))
        self.assertEqual(self.hook()["additionalContext"], guardrails.context_notice(75, 77, 77_000, 100_000))
        self.assertNotIn("pending_trace_compaction", self.state())
        self.append(compaction())
        self.assertEqual(self.hook(), {"additionalContext": guardrails.ANCHOR})

    def test_late_completion_preserves_rearmed_stage_and_handles_missing_precompact_journal(self):
        # Delayed completion after stage already re-armed must not reset stage back to 0.
        self.hook("pre-compact")
        self.assertEqual(self.hook(), {"additionalContext": guardrails.ANCHOR})
        self.append(usage_record(77_000))
        self.assertIn("context handoff]", self.hook()["additionalContext"])
        self.append(compaction())
        self.assertIsNone(self.hook())
        self.assertEqual(self.state()["context_stage"], 75)
        self.append(usage_record(78_000))
        self.assertIsNone(self.hook())

        # No journal at pre-compact: completion after consumption does not double-anchor.
        self.events.unlink()
        self.state_file.unlink()
        self.hook("pre-compact")
        self.assertEqual(self.hook(), {"additionalContext": guardrails.ANCHOR})
        self.append(compaction())
        self.assertIsNone(self.hook())

        # No journal at pre-compact: journal appears with completion + 77% before flag is consumed.
        self.events.unlink()
        self.state_file.unlink()
        self.hook("pre-compact")
        self.append(compaction(), usage_record(77_000))
        self.assertEqual(self.hook()["additionalContext"],
                         guardrails.ANCHOR + "\n" + guardrails.context_notice(75, 77, 77_000, 100_000))
        self.assertEqual(self.state()["context_stage"], 75)
        self.assertIsNone(self.hook())

    def test_flag_or_yaml_anchor_keeps_post_completion_sample(self):
        yaml = self.events.with_name("workspace.yaml")
        yaml.write_text("summary_count: 1\n")
        self.events.touch()
        self.hook()
        for count, flag in ((2, True), (3, False)):
            with self.subTest(flag=flag):
                if flag:
                    self.hook("pre-compact")
                self.append(compaction(False), compaction())
                self.append(usage_record(77_000))
                yaml.write_text(f"summary_count: {count}\n")
                self.assertEqual(self.hook()["additionalContext"],
                                 guardrails.ANCHOR + "\n" + guardrails.context_notice(75, 77, 77_000, 100_000))
                self.assert_cursor(self.events.stat().st_size)
                self.assertFalse(self.state().get("pending_trace_compaction"))
                self.assertIsNone(self.hook())

    def test_thresholds_fire_once_and_only_below_half_rearms(self):
        for inp, notice in ((59_999, None), (60_000, "budget"), (73_000, None), (75_000, "handoff"),
                            (90_000, None), (50_000, None), (78_000, None), (25_000, None),
                            (60_000, "budget"), (59_000, None), (60_000, None), (75_000, "handoff")):
            with self.subTest(inp=inp, notice=notice):
                self.append(usage_record(inp))
                result = self.hook()
                if notice:
                    self.assertIn(f"context {notice}] Last observed Main request used ~{inp // 1000}% ({inp // 1000}K/100K)",
                                  result["additionalContext"])
                    self.assertIsNone(self.hook())
                else:
                    self.assertIsNone(result)

    def test_unconfirmed_flag_leaves_state_cursor_and_mtime_alone(self):
        self.append(usage_record(40_000))
        self.assertIsNone(self.hook())
        self.append(usage_record(78_000))
        self.assertIn("context handoff]", self.hook()["additionalContext"])
        self.append(usage_record(65_000))
        self.assertIsNone(self.hook())  # No late 60% warning.
        self.append(usage_record(78_000))
        self.hook("pre-compact")
        initial = self.state()
        os.utime(self.state_file, (1_500_000_000, 1_500_000_000))
        stamp = self.state_file.stat().st_mtime_ns
        with mock.patch.object(guardrails, "scan_context_delta", wraps=guardrails.scan_context_delta) as scan:
            self.assertIsNone(self.hook())
            scan.assert_called_once_with(self.events, initial["context_seen_pos"], initial["context_seen_fp"],
                                         reconcile_window=True, need_reset_scan=True, include_failed=True)
        self.assertEqual(self.state(), initial)
        self.assertEqual(self.state_file.stat().st_mtime_ns, stamp)
        self.assertFalse((self.root / "compacted-s.flag").exists())
        self.assertIsNone(self.hook())

    def test_trace_fence_orders_usage_even_with_later_failed_compaction(self):
        self.append(usage_record(78_000))
        self.assertIn("context handoff]", self.hook()["additionalContext"])
        failures = [compaction(False), compaction(None), compaction(1), compaction(True, "aborted"),
                    compaction(True, "unknown"), {"type": "session.compaction_complete", "data": {}}]
        self.append(*failures, usage_record(77_000))
        self.assertIsNone(self.hook())
        self.append(compaction(), *failures, usage_record(77_000))
        self.assertIn("context handoff] Last observed Main request used ~77%", self.hook()["additionalContext"])
        self.append(usage_record(80_500), compaction(outcome=None), compaction(False))
        applied_end = self.events.stat().st_size - len(record_bytes(compaction(False))) - 1
        self.assertEqual(self.hook(), {"additionalContext": guardrails.ANCHOR})
        self.assertEqual(self.state()["context_stage"], 0)
        self.assert_cursor(applied_end)
        self.assertIsNone(self.hook())

    def test_newest_unknown_main_sample_blocks_older_usage(self):
        missing = usage_record(20_000)
        del missing["data"]["usage"]["maxPromptTokens"]
        for unknown in (missing, usage_record(78_000, "100000"), usage_record(78_000, True),
                        usage_record(78_000, 0), usage_record(-1)):
            with self.subTest(unknown=unknown):
                self.append(usage_record(78_000), unknown)
                self.assertEqual(guardrails.classify_trace_event(unknown), ("usage_unknown", None, None))
                self.assertIsNone(self.hook())
                self.assertFalse(self.state_file.exists())
        self.append(usage_record(78_000))
        self.assertIn("context handoff]", self.hook()["additionalContext"])
        self.append(compaction())
        end = self.events.stat().st_size
        self.append(usage_record(79_000), missing)
        self.assertEqual(self.hook(), {"additionalContext": guardrails.ANCHOR})
        self.assertEqual(self.state()["context_stage"], 0)
        self.assert_cursor(end)
        self.assertIsNone(self.hook())

    def test_child_hooks_cannot_plant_or_consume_main_state(self):
        self.append(usage_record(78_000))
        for key in ("agentId", "agent_id"):
            self.hook("pre-compact", **{key: "child"})
            self.assertIsNone(self.hook(**{key: "child"}))
        self.assertFalse(self.root.exists())
        self.hook("pre-compact")
        self.assertIsNone(self.hook(agent_id="child"))
        self.append(compaction())
        self.assertEqual(self.hook(), {"additionalContext": guardrails.ANCHOR})

    def test_ignores_non_main_and_malformed_trace_records(self):
        missing = usage_record(99_000)
        del missing["data"]["usage"]["interactionType"]
        ignored = [None, [], {"type": "session.usage_record", "data": []},
                   {"type": "session.usage_record", "data": {"usage": []}}, missing,
                   usage_record(99_000, interaction="conversation-subagent"),
                   usage_record(99_000, interaction="conversation-background")]
        for row in (usage_record(99_000), compaction(), CLEAR):
            for key in ("agentId", "agent_id"):
                ignored.extend(({**row, key: "child"}, {**row, "data": {**row["data"], key: "child"}}))
        self.append(usage_record(61_000), *ignored)
        self.assertIn("context budget] Last observed Main request used ~61%", self.hook()["additionalContext"])
        for row in ignored:
            self.assertIsNone(guardrails.classify_trace_event(row), row)

    def test_lagging_yaml_catch_up_and_ordinary_prompt_mtime(self):
        yaml = self.events.with_name("workspace.yaml")
        yaml.write_text("summary_count: 5\n")
        self.hook("pre-compact")
        self.append(compaction())
        self.assertEqual(self.hook(), {"additionalContext": guardrails.ANCHOR})
        self.append(usage_record(60_000))
        self.assertIn("context budget]", self.hook()["additionalContext"])
        expected = self.state()
        self.assertTrue(expected.pop("pending_summary_bump"))
        yaml.write_text("summary_count: 6\n")
        self.assertIsNone(self.hook())
        self.assertEqual(self.state(), expected)  # Only the pending key changed.
        self.append(usage_record(61_000))
        stamp = self.state_file.stat().st_mtime_ns - 5_000_000_000
        os.utime(self.state_file, ns=(stamp, stamp))
        mtime = self.state_file.stat().st_mtime_ns
        for _ in range(2):
            self.assertIsNone(self.hook())
            self.assertEqual(self.state_file.stat().st_mtime_ns, mtime)
        self.append(usage_record(78_000))
        yaml.write_text("summary_count: 7\n")
        self.assertEqual(self.hook(), {"additionalContext": guardrails.ANCHOR})
        self.assertIsNone(self.hook())  # YAML-only anchor also fences the pending 78% sample.

    def test_prompt_and_edit_share_session_state_under_contention(self):
        self.append(usage_record(77_000))
        start = threading.Barrier(2)
        def run(event, **fields):
            start.wait(timeout=5)
            return self.hook(event, **fields)
        with ThreadPoolExecutor(max_workers=2) as pool:
            prompt = pool.submit(run, "user-prompt")
            edit = pool.submit(run, "post-tool", toolName="edit", toolArgs={"path": "a"})
            self.assertIn("context handoff]", prompt.result()["additionalContext"])
            self.assertIsNone(edit.result())
        self.assertEqual((self.state()["edits"], self.state()["context_stage"]), ({"a": 1}, 75))
        self.assert_cursor(self.events.stat().st_size)

    def test_builder_notices_and_absent_trace(self):
        self.assertIsNone(self.hook())
        self.assertFalse(self.root.exists())
        self.assertIsNone(guardrails.scan_context_delta(self.events))
        with mock.patch.dict(os.environ, AGENT_OS_ROLE="builder"):
            for inp, expected in ((60, "prefer targeted reads/commands"), (76, "for a clean restart")):
                self.append(usage_record(inp, 100))
                note = self.hook()["additionalContext"]
                self.assertIn(f"Last observed Main request used ~{inp}% ({inp}/100)", note)
                self.assertIn(expected, note)
                self.assertNotRegex(note, r"#1|deep-builder|source-scout|chief -i")

    def test_trace_shrink_rearms_budget_and_empty_replacement_resets_cursor(self):
        self.append({"padding": "x" * 100}, usage_record(78_000))
        self.assertIn("context handoff]", self.hook()["additionalContext"])
        self.events.write_bytes(record_bytes(usage_record(60_000)))
        self.assertIn("context budget]", self.hook()["additionalContext"])
        self.events.write_bytes(b"")
        self.assertIsNone(self.hook())
        self.assertEqual(self.state(), {"context_stage": 0, "context_seen_pos": 0})

    def test_equal_length_replacement_regrowth_and_legacy_cursor(self):
        prefix = record_bytes({"pad": "x" * 256}) + b"\n"
        def trace(inp):
            row = usage_record(inp)
            row["metadata"] = {"label": "k" * 256}
            return prefix + record_bytes(row) + b"\n"
        self.events.write_bytes(trace(78_000))
        self.hook()
        old_size = self.events.stat().st_size
        replacement = self.events.with_suffix(".new")
        replacement.write_bytes(trace(61_000))
        replacement.replace(self.events)
        self.assertEqual(self.events.stat().st_size, old_size)
        self.assertIn("context budget]", self.hook()["additionalContext"])
        self.assert_cursor(old_size)
        self.events.write_bytes(trace(62_000) + b'{"regrown":true}\n')
        self.assertIn("~62%", self.hook()["additionalContext"])
        state = self.state()
        del state["context_seen_fp"]
        self.state_file.write_text(json.dumps(state))
        self.assertIn("~62%", self.hook()["additionalContext"])
        self.assert_cursor(old_size)

    def test_other_session_prunes_only_inactive_state_and_flags(self):
        old = time.time() - 8 * 86400
        self.root.mkdir()
        for sid in ("journal", "workspace", "inactive"):
            directory = self.events.parent.parent / sid
            directory.mkdir()
            journal, yaml = directory / "events.jsonl", directory / "workspace.yaml"
            for path in (journal, yaml, self.root / f"session-{sid}.json", self.root / f"compacted-{sid}.flag"):
                path.touch()
                os.utime(path, (old, old))
            if sid != "inactive":
                (journal if sid == "journal" else yaml).touch()
        self.hook("pre-compact")
        self.assertEqual({p.name for p in self.root.iterdir()},
                         {"compacted-s.flag", "session-journal.json", "compacted-journal.flag",
                          "session-workspace.json", "compacted-workspace.flag"})
        guardrails.prune(self.root)  # No session home available.
        self.assertEqual([p.name for p in self.root.iterdir()], ["compacted-s.flag"])

    def test_multi_megabyte_output_does_not_hide_sample_or_combined_anchor(self):
        burst = record_bytes({"asset": "x" * 3_800_000}) + b"\r\n"
        for inp, applied in ((78_000, False), (77_000, True)):
            if applied:
                self.append(compaction())
            self.append(usage_record(inp))
            end = self.events.stat().st_size
            with self.events.open("ab") as stream:
                stream.write(burst)
            notice = guardrails.context_notice(75, inp / 1000, inp, 100_000)
            self.assertEqual(self.hook()["additionalContext"], (guardrails.ANCHOR + "\n" if applied else "") + notice)
            self.assert_cursor(end)
            self.assertIsNone(self.hook())

    def test_staged_reads_do_not_overlap_when_usage_straddles_first_chunk(self):
        usage = record_bytes(usage_record(75_000)) + b"\n"
        prefix = record_bytes({"asset": "x" * 800_000}) + b"\n"
        suffix = b" " * (64 * 1024 - len(usage) // 2 - 1) + b"\n"
        raw = prefix + usage + suffix
        path = mock.MagicMock()
        path.stat.return_value.st_size = len(raw)
        stream = mock.Mock(wraps=BytesIO(raw))
        path.open.return_value.__enter__.return_value = stream
        delta = guardrails.scan_context_delta(path)
        self.assertEqual((delta["usage_pos"], delta["scan_capped"], delta["safe_eof"]),
                         (len(prefix + usage), False, len(raw)))
        self.assertEqual(stream.read.call_args_list, [mock.call(64 * 1024), mock.call(512 * 1024)])
        self.assertEqual(stream.seek.call_args_list, [mock.call(len(raw) - 64 * 1024),
                                                     mock.call(len(raw) - 576 * 1024)])

    def test_unknown_tail_preserves_cursor_on_append_and_replacement(self):
        self.append(usage_record(75_000))
        self.hook()
        initial = self.state()
        for replace in (False, True):
            with self.subTest(replace=replace):
                if replace:
                    self.events.unlink()
                self.append(usage_record(25_000), {"asset": "x" * (4 * 1024 * 1024 + 128)})
                delta = guardrails.scan_context_delta(self.events, initial["context_seen_pos"], initial["context_seen_fp"])
                self.assertEqual((delta["file_reset"], delta["usage"], delta["scan_capped"]), (replace, None, True))
                self.assertIsNone(self.hook())
                self.assertEqual(self.state(), initial)
        # A timed-out scan of a short replacement is also unknown.
        self.events.write_bytes(record_bytes(usage_record(61_000)))
        with mock.patch.object(guardrails, "MAX_SCAN_SEC", 0):
            self.assertIsNone(self.hook())
            self.assertEqual(self.state(), initial)
        self.assertIn("~61%", self.hook()["additionalContext"])

    def test_safe_eof_and_newest_failure_offsets(self):
        prefix = record_bytes(compaction(False)) + b"\r\n\n"
        for tail, safe in ((b'{"k": true}', 11), (b'{"k":', 0), (b'{"k": NaN}', 0), (b'[]', 0), (b'', 0)):
            self.events.write_bytes(prefix + tail)
            delta = guardrails.scan_context_delta(self.events, chunk_size=1, include_failed=True)
            self.assertEqual(delta["safe_eof"], len(prefix) + safe)
            self.assertEqual(delta["failed_pos"], len(prefix) - 1)
            self.assertFalse(delta["scan_capped"])
        self.append(compaction(False), CLEAR)
        self.assertEqual(guardrails.scan_context_delta(self.events, include_failed=True)["failed_pos"],
                         self.events.stat().st_size - len(record_bytes(CLEAR)) - 1)
        self.assertIsNone(guardrails.scan_context_delta(self.events)["failed_pos"])

    def test_tool_token_baseline_is_optional_and_belongs_to_newest_main_sample(self):
        for val in (None, False, -1, "30000", 30.0, 60_001, 100_001, guardrails.MAX_TOKENS + 1):
            self.assertIsNone(guardrails.tool_token_count(usage_record(60_000, toolTokenCount=val)))
        for val in (0, 60_000):
            self.assertEqual(guardrails.tool_token_count(usage_record(60_000, toolTokenCount=val)), val)
        over_lim = usage_record(120_000, lim=100_000, toolTokenCount=100_001)
        self.assertIsNone(guardrails.tool_token_count(over_lim))
        partial = usage_record(50_000, toolTokenCount=50_000)
        del partial["data"]["usage"]["maxPromptTokens"]
        self.assertEqual(guardrails.tool_token_count(partial), 50_000)
        partial["data"]["usage"]["toolTokenCount"] = 50_001
        self.assertIsNone(guardrails.tool_token_count(partial))
        self.append(usage_record(60_000, toolTokenCount=30_000), usage_record(99_000, interaction="other"))
        note = self.hook()["additionalContext"]
        self.assertIn("Last observed Main request used ~60% (60K/100K)", note)
        self.assertIn("source-scout", note)
        self.assertIn("Tool definitions alone use ~30% of window", note)
        self.assertIn("MCP/tool profile", note)
        self.append(usage_record(75_000, toolTokenCount=35_000))
        note = self.hook()["additionalContext"]
        self.assertIn("session_artifacts", note)
        self.assertIn("new_context", note)
        self.assertIn("Tool definitions alone use ~35% of window", note)
        self.assertIn("SPINE.md", guardrails.ANCHOR)
        self.assertIn("source-scout", guardrails.ANCHOR)
        self.assertIn("#2 deep-builder", guardrails.ANCHOR)
        self.assertNotIn("new_context", guardrails.ANCHOR)
        self.append(usage_record(40_000), usage_record(75_000, toolTokenCount=29_999))
        note = self.hook()["additionalContext"]
        self.assertIn("session_artifacts", note)
        self.assertNotIn("Tool definitions alone", note)

    def test_chunked_scan_matches_seeded_forward_oracle(self):
        rng = random.Random(40219)
        choices = [record_bytes(row) for row in (compaction(), CLEAR, compaction(False), usage_record(78_000),
                   usage_record(49_999), usage_record(50_000), usage_record(None), {"tool": "月é" * 40})]
        choices += [b"", b"\xff", b'{"type":"session.usage_record"']
        for trial in range(120):
            lines = [rng.choice(choices) + rng.choice((b"\r\n", b"\n")) for _ in range(rng.randint(1, 24))]
            lines[-1] = lines[-1].rstrip(b"\r\n") if trial % 2 else lines[-1]
            raw = b"".join(lines)
            self.events.write_bytes(raw)
            starts = [0]
            for line in lines:
                starts.append(starts[-1] + len(line))
            floor = rng.choice(starts) if trial % 3 == 0 else 0
            cap = rng.choice((len(raw), len(raw) - rng.choice(starts), rng.randint(0, len(raw))))
            stop = max(floor, len(raw) - cap)
            sample = sample_pos = window = window_pos = None
            low_before = False
            for start, line in zip(starts, lines):  # Chronological forward oracle, independent of chunk boundaries.
                if start < stop:
                    continue
                try:
                    record = guardrails.classify_trace_event(json.loads(line))
                except ValueError:
                    continue
                if record is None or record[0] == "compaction_failed":
                    continue
                if record[0] in ("compacted", "cleared"):
                    window, window_pos = record[0], start + len(line)
                    sample = sample_pos = None
                    low_before = False
                else:
                    if sample and sample[0] == "usage" and sample[1] * 2 < sample[2]:
                        low_before = True
                    sample, sample_pos = record, start + len(line)
            for need in (False, True):
                with self.subTest(trial=trial, need=need):
                    delta = guardrails.scan_context_delta(self.events, floor, guardrails.file_fingerprint(self.events, floor),
                                                          need, chunk_size=rng.choice((1, 7, 63, 512)), max_bytes=cap)
                    early = sample is not None and (not need or low_before)
                    safe = delta["safe_eof"]
                    if safe is not None:
                        last_lf = raw.rfind(b"\n") + 1
                        try:
                            complete = isinstance(json.loads(raw[last_lf:]), dict)
                        except ValueError:
                            complete = False
                        self.assertEqual(safe, len(raw) if complete else last_lf)
                    self.assertEqual(delta, {"usage": sample, "usage_pos": sample_pos, "file_reset": False,
                                             "window_reset": None if early else window,
                                             "reset_pos": None if early else window_pos, "hysteresis_reset": need and low_before,
                                             "scan_capped": stop > floor and not early and window is None,
                                             "safe_eof": safe, "failed_pos": None, "tool_tokens": None})

    def test_scanner_cap_probe_and_no_record_reads_at_verified_floor(self):
        line = record_bytes(usage_record(78_000))  # Valid final object, no LF.
        for separator in (b"\n", b"x"):
            raw = b"outside cap" + separator + line
            path = mock.MagicMock()
            path.stat.return_value.st_size = len(raw)
            stream = mock.Mock(wraps=BytesIO(raw))
            path.open.return_value.__enter__.return_value = stream
            delta = guardrails.scan_context_delta(path, max_bytes=len(line))
            self.assertEqual(stream.read.call_args_list, [mock.call(len(line)), mock.call(1)])
            expected = (("usage", 78_000, 100_000), len(raw)) if separator == b"\n" else (None, None)
            self.assertEqual((delta["usage"], delta["usage_pos"]), expected)
            self.events.write_bytes(raw)
            fp = guardrails.file_fingerprint(self.events, len(raw))
            delta = guardrails.scan_context_delta(self.events, floor_pos=len(raw), floor_fp=fp)
            self.assertIsNone(delta["usage"])
            self.assertEqual(delta["safe_eof"], len(raw) if separator == b"\n" else 0)
            self.assertFalse(delta["scan_capped"])

    def test_scanner_byte_offsets_across_asset_gap_and_broken_tail(self):
        marker = record_bytes(compaction()) + b"\r\n"
        usage = record_bytes({**usage_record(61_000), "label": "月é"}) + b"\r\n"
        asset = record_bytes({"asset": "A" * (300 * 1024)}) + b"\r\n"
        broken = b'{"type":"session.usage_record","label":"\xff"}\r\n{"type":"session.usage_record"'
        self.events.write_bytes(marker + usage + asset + broken)
        with mock.patch.object(json, "loads", wraps=json.loads) as loads:
            delta = guardrails.scan_context_delta(self.events, need_reset_scan=True)
            self.assertEqual(loads.call_count, 4)  # Two bad fragments, main usage, applied fence; not the asset.
        self.assertEqual(delta, {"file_reset": False, "hysteresis_reset": False, "window_reset": "compacted", "reset_pos": len(marker),
                                 "usage": ("usage", 61_000, 100_000), "usage_pos": len(marker + usage),
                                 "scan_capped": False, "tool_tokens": None, "failed_pos": None,
                                 "safe_eof": self.events.read_bytes().rfind(b"\n") + 1})
        self.assertIsNone(guardrails.scan_context_delta(self.events)["window_reset"])  # Usage-only scan stops early.


class TestSessionDoctor(unittest.TestCase):
    def report(self, *rows):
        with tempfile.TemporaryDirectory() as td:
            path = pathlib.Path(td) / "events.jsonl"
            path.write_bytes(b"\n".join(map(record_bytes, rows)))
            return session_doctor.scan_session(path, True)

    def test_background_return_is_not_completion_and_finding_stays_local(self):
        with tempfile.TemporaryDirectory() as td:
            home = pathlib.Path(td)
            path = home / "session-state" / "one" / "events.jsonl"
            path.parent.mkdir(parents=True)
            def event(kind, key, **fields):
                return {"type": kind, "data": {"toolCallId": key, **fields}}
            task = event("tool.execution_start", "a", toolName="task",
                         arguments={"agent_type": "source-scout", "prompt": "private"})
            start = dict(event("subagent.started", "a"), agentId="worker")
            stop = dict(event("subagent.completed", "a"), agentId="worker")
            rows = [task, start, event("tool.execution_complete", "a", success=True),
                    dict(task, agentId="worker"), dict(stop, agentId="other"),
                    dict(stop, checkpoint=True), dict(event("assistant.message", "a", content="private"),
                                                       agentId="worker"),
                    event("tool.execution_start", "b", toolName="task"),
                    event("tool.execution_complete", "b", success=False)]
            path.write_bytes(b"\n".join(map(record_bytes, rows)))
            trail = session_doctor.handoff_trail(home, "one")
            self.assertEqual((trail["attempts"], trail["started"], trail["completed"]), (2, 1, 0))
            self.assertTrue(trail["handoffs"][1]["dispatch_error"])
            self.assertNotIn("private", str(trail))
            path.replace(path.with_name("earlier.jsonl"))
            link = {"type": "session.journal_link", "data": {"previousFile": "earlier.jsonl"}}
            path.write_bytes(b"\n".join(map(record_bytes, [link, dict(task, checkpoint=True), stop])))
            trail = session_doctor.handoff_trail(home, "one")
            self.assertEqual((trail["attempts"], trail["completed"]), (2, 1))
            self.assertEqual(trail["handoffs"][0]["last_message"], "earlier.jsonl:7")
            self.assertEqual(trail["handoffs"][0]["completed"], "events.jsonl:3")

    def test_later_correction_supersedes_a_completed_helpers_original_message(self):
        with tempfile.TemporaryDirectory() as td:
            home = pathlib.Path(td)
            path = home / "session-state" / "one" / "events.jsonl"
            path.parent.mkdir(parents=True)
            rows = [{"type": "tool.execution_start", "data": {"toolCallId": "a", "toolName": "task"}},
                    {"type": "subagent.started", "agentId": "x", "data": {"toolCallId": "a"}},
                    {"type": "assistant.message", "agentId": "x", "data": {"content": "approved"}},
                    {"type": "subagent.completed", "agentId": "x", "data": {"toolCallId": "a"}},
                    {"type": "user.message", "agentId": "x", "data": {"content": "what about the old reader?"}}]
            path.write_bytes(b"\n".join(map(record_bytes, rows)))
            pending, = session_doctor.handoff_trail(home, "one")["handoffs"]
            self.assertNotIn("last_message", pending)
            rows.append({"type": "assistant.message", "agentId": "x", "data": {"content": "lost a field"}})
            path.write_bytes(b"\n".join(map(record_bytes, rows)))
            corrected, = session_doctor.handoff_trail(home, "one")["handoffs"]
            self.assertEqual((corrected["initial_message"], corrected["follow_up"], corrected["last_message"]),
                             ("events.jsonl:3", "events.jsonl:5", "events.jsonl:6"))
            self.assertNotIn("lost a field", str(corrected))

    def test_receipt_must_follow_the_latest_message_and_cover_its_turn(self):
        with tempfile.TemporaryDirectory() as td:
            home = pathlib.Path(td)
            path = home / "session-state" / "one" / "events.jsonl"
            path.parent.mkdir(parents=True)
            rows = []
            def event(kind, agentId=None, **data):
                rows.append({"type": kind, "agentId": agentId, "data": data})
            def read(key, success, since=0):
                event("tool.execution_start", toolCallId=key, toolName="read_agent",
                      arguments={"agent_id": "x", "since_turn": since})
                event("tool.execution_complete", toolCallId=key, success=success)
            def trail():
                path.write_bytes(b"\n".join(map(record_bytes, rows)))
                return session_doctor.handoff_trail(home, "one")
            event("tool.execution_start", toolCallId="a", toolName="task")
            event("subagent.started", "x", toolCallId="a")
            event("tool.execution_complete", toolCallId="a", success=True)
            event("tool.execution_start", toolCallId="pending", toolName="read_agent",
                  arguments={"agent_id": "x", "wait": True})
            event("assistant.message", "x", content="private")
            event("subagent.completed", "x", toolCallId="a")
            read("a1", False)
            self.assertEqual(trail()["check"], 1)
            event("tool.execution_complete", toolCallId="pending", success=True)
            self.assertEqual(trail()["check"], 0)
            event("tool.execution_start", toolCallId="old", toolName="read_agent",
                  arguments={"agent_id": "x", "wait": True})
            event("user.message", "x", content="fix")
            event("assistant.message", "x", content="private correction")
            event("tool.execution_complete", toolCallId="old", success=True)
            read("a3", True, 2)
            self.assertEqual(trail()["check"], 1)
            read("a4", True, 1)
            result = trail()
            self.assertEqual((result["returned_early"], result["check"]), (1, 0))
            self.assertNotIn("private", str(result))

    def test_native_resume_is_not_another_user_request(self):
        prompt = {"type": "user.message", "data": {"content": "investigate"}}
        resume = {"type": "user.message", "data": {"source": "session-memory-rollover", "content": "continue"}}
        result = self.report(prompt, usage_record(20000), CLEAR, resume, usage_record(10000), usage_record(52000))
        self.assertEqual((result["native_resumes"], result["context_clears"], result["compactions"]), (1, 1, 0))
        self.assertEqual(result["worst_turn_growth"]["turn"], 1)

    def test_request_trail_keeps_human_decisions_and_steering_outside_the_normal_scan(self):
        with tempfile.TemporaryDirectory() as td:
            home = pathlib.Path(td)
            journal = home / "session-state" / "only" / "events.jsonl"
            journal.parent.mkdir(parents=True)
            request = {"type": "user.message", "data": {"content": "The original goal"}}
            rows = [request, {**request, "checkpoint": True}, {**request, "agentId": "worker"},
                    {"type": "user.message", "data": {"source": "memory", "content": "unrelated"}},
                    {"type": "user.message", "data": {"source": "schedule-2", "content": "scheduled"}},
                    {"type": "human_response.recorded", "data": {"actor": "human_response",
                        "response": {"responseKind": "ask_user", "message": "Which scope?", "content": "local"}}},
                    {"type": "user.message", "data": {"delivery": "steering", "content": "Another detail"}},
                    {"type": "assistant.message", "data": {"content": "Generated answer"}}]
            journal.write_bytes(b"\n".join(map(record_bytes, rows)))
            trail = session_doctor.request_trail(home, "only", limit=2)
            self.assertEqual((trail["total"], trail["omitted"]), (3, 1))
            self.assertEqual([e["excerpt"] for e in trail["requests"]], ["The original goal", "Another detail"])
            middle = session_doctor.request_trail(home, "only", start=2, limit=1)["requests"]
            self.assertEqual((middle[0]["source"], middle[0]["kind"]), ("events.jsonl:6", "answer"))
            self.assertIn("local", middle[0]["excerpt"])
            self.assertNotIn("The original goal", str(session_doctor.scan_session(journal, True)))
            with self.assertRaises(ValueError):
                session_doctor.request_trail(home, "../only")

    def test_checkpoint_turns_are_separate_from_queued_user_inputs_and_uncertain_origins(self):
        automatic = {"type": "user.message", "__copilotOriginatingMessageId": "initial",
                     "data": {"delivery": "queued", "content": guardrails.RECHECK}}
        unknown = {"type": "user.message", "data": dict(automatic["data"])}
        human = {**automatic, "data": dict(automatic["data"], clientTurnId="typed")}
        inputs = [automatic, unknown, human]
        with tempfile.TemporaryDirectory() as td:
            home = pathlib.Path(td)
            path = home / "session-state" / "one" / "events.jsonl"
            path.parent.mkdir(parents=True)
            path.write_bytes(b"\n".join(map(record_bytes, inputs)))
            trail = session_doctor.request_trail(home, "one")
            self.assertEqual((trail["total"], trail["automatic_rechecks"]), (2, 1))
            self.assertEqual([r["kind"] for r in trail["requests"]], ["queued-unknown", "queued"])
        report = self.report(automatic, usage_record(1_000), usage_record(40_000), unknown,
                             usage_record(45_000), usage_record(80_000), human, usage_record(90_000))
        self.assertEqual((report["automatic_rechecks"], report["unattributed_queued"]), (1, 1))
        self.assertEqual((report["worst_turn_growth"]["turn"], report["worst_turn_growth"]["delta_pct"]), (1, 10))

    def test_batch_call_counts_do_not_double_count_wrappers_or_workers(self):
        inner = {"type": "program.tool_execution_start", "data": {"toolName": "view"}}
        result = self.report({"type": "tool.execution_start", "data": {"toolName": "run_program"}},
                             inner, inner, {**inner, "agentId": "child"},
                             {"type": "program.tool_execution_complete", "data": {"success": False}},
                             {"type": "tool.execution_start", "data": {"toolName": "view"}})
        self.assertEqual(result["main_tool_calls"], 2)
        self.assertEqual((result["observed_leaf_calls"], result["batch_tool_failures"]), (3, 1))

    def test_missing_source_keeps_a_labeled_replay_of_the_original_boundary(self):
        with tempfile.TemporaryDirectory() as td:
            home = pathlib.Path(td)
            path = home / "session-state" / "s" / "events.jsonl"
            path.parent.mkdir(parents=True)
            link = {"type": "session.journal_link", "data": {"previousFile": "first.jsonl"}}
            original = {"type": "user.message", "data": {"content": "Only diagnose"}}
            aside = {"type": "user.message", "data": {"content": "Time?", "delivery": "steering"}}
            path.write_bytes(b"\n".join(map(record_bytes, [link, {**original, "checkpoint": True}, aside])))
            trail = session_doctor.request_trail(home, "s")
            self.assertEqual(trail["missing_journals"], ["first.jsonl"])
            self.assertEqual([(r["excerpt"], r["replayed"]) for r in trail["requests"]],
                             [("Only diagnose", True), ("Time?", False)])
            path.with_name("first.jsonl").write_bytes(record_bytes(original))
            trail = session_doctor.request_trail(home, "s")
            self.assertEqual([(r["excerpt"], r["replayed"]) for r in trail["requests"]],
                             [("Only diagnose", False), ("Time?", False)])

    def test_missing_predecessor_replay_is_not_a_live_growth_anchor(self):
        link = {"type": "session.journal_link", "data": {"previousFile": "missing.jsonl"}}
        user = {"type": "user.message", "data": {}}
        start = {"type": "tool.execution_start", "data": {"toolName": "view"}}
        for copied, live in ((10_000, 75_000), (80_000, 10_000)):
            with self.subTest(copied=copied):
                report = self.report(link, {**user, "checkpoint": True}, {**usage_record(copied), "checkpoint": True},
                                     user, usage_record(live))
                self.assertEqual(report["first_context"]["input_tokens"], copied)
                self.assertEqual(report["peak_context"]["input_tokens"], max(copied, live))
                self.assertIsNone(report["worst_turn_growth"])
        # Live samples without a live user message must not inherit copied turn ownership across the gap.
        inherited = self.report(link, {**user, "checkpoint": True}, {**start, "checkpoint": True},
                                usage_record(45_000), usage_record(80_000))
        self.assertIsNone(inherited["worst_turn_growth"])

    def test_explicit_main_model_change_breaks_unlabeled_growth(self):
        user = {"type": "user.message", "data": {}}
        switch = {"type": "session.model_change", "data": {}}
        for child in ({}, {"agentId": "c"}, {"data": {"agent_id": "c"}}):
            with self.subTest(child=child):
                report = self.report(user, usage_record(10_000), {**switch, **child}, usage_record(80_000))
                if child:
                    self.assertEqual(report["worst_turn_growth"]["delta_pct"], 70.0)
                else:
                    self.assertIsNone(report["worst_turn_growth"])
        report = self.report(user, usage_record(5_000), usage_record(10_000), switch, user, usage_record(80_000))
        self.assertEqual(report["worst_turn_growth"]["delta_pct"], 5.0)

    def test_scheduled_and_orphan_steering_do_not_charge_human_turns(self):
        steering = {"type": "user.message", "data": {"delivery": "steering"}}
        user = {"type": "user.message", "data": {}}
        orphan = self.report(steering, usage_record(10_000), usage_record(75_000), user,
                             usage_record(15_000), usage_record(20_000))
        self.assertEqual((orphan["worst_turn_growth"]["turn"], orphan["worst_turn_growth"]["delta_pct"]), (1, 5.0))
        scheduled = self.report(user, usage_record(10_000), usage_record(15_000),
                                {**steering, "data": {**steering["data"], "source": "schedule-tick"}},
                                usage_record(80_000))
        self.assertEqual(scheduled["worst_turn_growth"]["delta_pct"], 5.0)
        after_sched = self.report(user, usage_record(10_000), usage_record(15_000),
                                  {"type": "user.message", "data": {"source": "schedule-tick"}},
                                  usage_record(20_000), steering, usage_record(85_000),
                                  user, usage_record(25_000), usage_record(30_000))
        self.assertEqual((after_sched["worst_turn_growth"]["turn"], after_sched["worst_turn_growth"]["delta_pct"]), (1, 5.0))

    def test_anonymous_failures_require_an_unmatched_anonymous_main_start(self):
        user = {"type": "user.message", "data": {}}
        start = {"type": "tool.execution_start", "data": {"toolName": "view"}}
        failed = {"type": "tool.execution_complete", "data": {"success": False}}
        for starts, expected in (([], 0), ([start], 1), ([{**start, "data": {"toolCallId": "id"}}], 0),
                                 ([start, {**failed, "data": {"success": True}}], 0)):
            with self.subTest(starts=starts):
                report = self.report(user, start, usage_record(10_000), user, *starts, failed, failed,
                                     usage_record(80_000))
                self.assertEqual(report["worst_turn_growth"]["turn"], 2)
                self.assertEqual(report["worst_turn_growth"]["tool_failures"], expected)

    def test_partial_first_context_uses_each_available_denominator(self):
        for missing, pct_fields in (("maxPromptTokens", (None, 60.0)), ("inputTokens", (30.0, None))):
            with self.subTest(missing=missing):
                partial = usage_record(50_000, toolTokenCount=30_000)
                del partial["data"]["usage"][missing]
                report = self.report(usage_record(False, 0), partial, usage_record(75_000))
                first = report["first_context"]
                self.assertEqual((first["pct"], first["tool_tokens"], first["tool_capacity_pct"],
                                  first["tool_input_share_pct"]), (None, 30_000, *pct_fields))
                self.assertEqual(report["peak_context_pct"], 75.0)
                self.assertIsNone(self.report(partial)["peak_context"])
        tool_only = {"type": "session.usage_record",
                     "data": {"usage": {"interactionType": "conversation-agent", "toolTokenCount": 42}}}
        report = self.report(tool_only, usage_record(75_000, toolTokenCount=40_000))
        self.assertEqual(report["first_context"], {"pct": None, "input_tokens": None, "max_prompt_tokens": None,
                                                   "tool_tokens": 42, "tool_capacity_pct": None,
                                                   "tool_input_share_pct": None})
        self.assertEqual(report["peak_context_pct"], 75.0)

    def test_advisory_thresholds_precede_rounding(self):
        user = {"type": "user.message", "data": {}}
        for offset, advisory in ((-1, False), (0, True)):
            with self.subTest(offset=offset):
                report = self.report(user, usage_record(55_000, toolTokenCount=30_000 + offset),
                                     usage_record(75_000 + offset))
                self.assertEqual((report["peak_context_pct"], report["first_context"]["tool_capacity_pct"],
                                  report["worst_turn_growth"]["delta_pct"]), (75.0, 30.0, 20.0))
                for phrase in ("Peak observed", "High tool-definition baseline", "Worst single-turn growth"):
                    self.assertEqual(any(phrase in f for f in report["findings"]), advisory, phrase)

    def test_first_observed_tool_capacity_is_not_share_of_input_or_turn_zero(self):
        link = {"type": "session.journal_link", "data": {"previousFile": "missing.jsonl"}}
        report = self.report(link, usage_record(99_000, interaction="background"),
                             usage_record(50_000, toolTokenCount=30_000), usage_record(75_000))
        self.assertEqual(report["first_context"], {"pct": 50.0, "input_tokens": 50_000, "max_prompt_tokens": 100_000,
                                                  "tool_tokens": 30_000, "tool_capacity_pct": 30.0, "tool_input_share_pct": 60.0})
        self.assertEqual(report["peak_context_pct"], report["peak_context"]["pct"])
        for field in ("tool_tokens", "tool_capacity_pct", "tool_input_share_pct"):
            self.assertIsNone(report["peak_context"][field])
        notes = "\n".join(report["findings"])
        self.assertIn("missing predecessor missing.jsonl", notes)
        self.assertIn("first observed: 50.0% (tool defs: 30K / 30.0% cap, 60.0% of first observed)", notes)
        self.assertIn("High tool-definition baseline", notes)
        self.assertNotIn("Turn-0", notes)

    def test_worst_growth_counts_human_turns_and_late_main_failures(self):
        def msg(**data):
            return {"type": "user.message", "data": data}
        def start(name, cid):
            return {"type": "tool.execution_start", "data": {"toolName": name, "toolCallId": cid}}
        def failed(**data):
            return {"type": "tool.execution_complete", "data": {"success": False, **data}}
        report = self.report(msg(), usage_record(10_000), msg(source="schedule-tick"), usage_record(99_000),
                             CLEAR, usage_record(15_000), msg(), start("task", "a"), usage_record(16_000),
                             msg(source="memory"), msg(source="agent-worker"), msg(delivery="steering"),
                             {"type": "tool.execution_start", "data": {"toolName": "view"}}, usage_record(55_000), failed(), msg(),
                             failed(toolCallId="a", agentId="child"), {**failed(toolCallId="a"), "agent_id": "child"},
                             failed(toolCallId="a"), failed(toolCallId="not-a-main-start"), usage_record(55_000))
        self.assertEqual(report["worst_turn_growth"], {"turn": 2, "delta_pct": 40.0, "delta_tokens": 40_000,
                         "from_pct": 15.0, "to_pct": 55.0, "max_prompt_tokens": 100_000,
                         "tool_starts": 2, "tool_failures": 2, "subagent_dispatches": 1})
        self.assertIn("Worst single-turn growth: user#2 +40.0% (15.0% -> 55.0%; 2 Main tool starts, "
                      "2 failures, 1 subagent dispatches).", report["findings"])

    def test_turn_segments_never_bridge_resets_empty_turns_limits_or_models(self):
        user = {"type": "user.message", "data": {}}
        low = usage_record(10_000, model="a")
        for boundary, high in (([compaction()], usage_record(77_000)), ([CLEAR, user], usage_record(77_000)),
                               ([user, user], usage_record(77_000)), ([], usage_record(77_000, model="b")),
                               ([user], usage_record(77_000, model="b")), ([], usage_record(154_000, 200_000)),
                               ([user], usage_record(154_000, 200_000))):
            with self.subTest(boundary=boundary, high=high):
                self.assertIsNone(self.report(user, low, *boundary, high)["worst_turn_growth"])
        report = self.report(user, low, usage_record(40_000), compaction(), usage_record(90_000), usage_record(95_000))
        self.assertEqual(report["worst_turn_growth"]["delta_pct"], 30.0)  # Keep the pre-reset segment.
        self.assertEqual(self.report(user, low, compaction(False), usage_record(45_000))["worst_turn_growth"]["delta_pct"], 35.0)

    def test_peak_context_uses_one_main_sample_and_counts_session_starts(self):
        with tempfile.TemporaryDirectory() as td:
            path = pathlib.Path(td) / "events.jsonl"
            def start(name):
                return {"type": "tool.execution_start", "data": {"toolName": name}}
            rows = [usage_record(99_000, interaction="conversation-background"),
                    usage_record(99_000, interaction="conversation-subagent"), usage_record(99_000, None),
                    {**usage_record(99_000), "agent_id": "child"}, compaction(False), compaction(None),
                    compaction(True, "aborted"), start("task"), {**start("agent"), "agentId": "child"},
                    {"type": "tool.execution_complete", "data": {"toolName": "task"}}]
            path.write_bytes(b"\n".join(map(record_bytes, rows)))
            result = session_doctor.scan_session(path, True)
            self.assertEqual((result["peak_context_pct"], result["compactions"], result["main_tool_calls"],
                              result["subagent_dispatches"], result["findings"]), (None, 0, 1, 1, []))
            with path.open("ab") as f:
                for row in (usage_record(150_000, 200_000), compaction(), start("Agent"), start("view"),
                            usage_record(75_000), usage_record(149_000, 200_000)):
                    f.write(b"\n" + record_bytes(row))
            result = session_doctor.scan_session(path, True)
            self.assertEqual((result["peak_context_pct"], result["compactions"], result["main_tool_calls"],
                              result["subagent_dispatches"], result["post_compaction_main_calls"]), (75.0, 1, 3, 2, 2))
            self.assertEqual(result["first_context"]["input_tokens"], 99_000)
            self.assertIsNone(result["first_context"]["max_prompt_tokens"])
            self.assertEqual(result["peak_context"]["max_prompt_tokens"], 100_000)
            self.assertEqual(result["findings"], ["Peak observed main request: 75.0% (75K/100K); "
                                                  "first observed: unknown (tool defs: unknown); "
                                                  "main-agent totals: 3 tool starts, 2 dispatch attempts."])

    def test_journal_chain_orders_archives_and_counts_replay_only_without_original(self):
        with tempfile.TemporaryDirectory() as td:
            path = pathlib.Path(td) / "events.jsonl"
            first, mid = path.with_name("first.jsonl"), path.with_name("mid.jsonl")
            def link(prev):
                return {"type": "session.journal_link", "data": {"previousFile": prev, "sessionId": path.parent.name}}
            def write(p, *rows):
                p.write_bytes(b"\n".join(map(record_bytes, rows)))
            call = {"type": "tool.execution_start", "data": {"toolName": "task"}}
            write(first, call, usage_record(78_000), compaction())
            write(mid, link(first.name), {**call, "checkpoint": True}, {**compaction(), "checkpoint": True}, call)
            write(path, link(mid.name), {**call, "checkpoint": True}, call, {**call, "agentId": "child"})
            self.assertEqual(session_doctor.journal_chain(path), ([first, mid, path], []))
            report = session_doctor.scan_session(path, True)
            self.assertEqual((report["main_tool_calls"], report["post_compaction_main_calls"], report["compactions"]), (3, 2, 1))
            self.assertIn("main-agent totals: 3 tool starts, 3 dispatch attempts.", report["findings"][0])
            first.unlink()
            self.assertEqual(session_doctor.journal_chain(path), ([mid, path], [first.name]))
            report = session_doctor.scan_session(path, True)
            self.assertEqual(report["findings"], ["Journal chain incomplete: missing predecessor first.jsonl; "
                                                  "totals cover available journal files only."])
            self.assertEqual((report["main_tool_calls"], report["compactions"]), (3, 1))

    def test_journal_links_stay_in_session_and_stop_at_cycles_or_hop_limit(self):
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            path, other = root / "events.jsonl", root / "archive"
            def write(file, prev, **fields):
                file.write_bytes(record_bytes({"type": "session.journal_link", "data": {"previousFile": prev, **fields}}))
            other.touch()
            for prev in ("..", ".", "../archive", r"..\archive", str(other), None, ""):
                write(path, prev)
                self.assertEqual(session_doctor.journal_chain(path), ([path], []))
            write(path, other.name, sessionId="another-session")
            self.assertEqual(session_doctor.journal_chain(path), ([path], []))
            other.write_bytes(record_bytes({"type": "session.start", "data": {"sessionId": "another-session"}}))
            write(path, other.name, sessionId=root.name)
            self.assertEqual(session_doctor.journal_chain(path), ([path], [other.name]))
            other.write_bytes(b"")
            write(path, other.name)
            with mock.patch.object(pathlib.Path, "is_symlink", return_value=True):
                self.assertEqual(session_doctor.journal_chain(path), ([path], [other.name]))
            write(other, path.name)
            self.assertEqual(session_doctor.journal_chain(path), ([other, path], []))
            files = [path] + [root / f"part-{i}" for i in range(66)]
            for current, prev in zip(files, files[1:]):
                write(current, prev.name)
            self.assertEqual(session_doctor.journal_chain(path)[0], files[:65][::-1])

    def test_nonfinite_usage_is_unknown_and_doctor_emits_strict_json(self):
        with tempfile.TemporaryDirectory() as td:
            cp = pathlib.Path(td)
            trace = cp / "session-state/s/events.jsonl"
            trace.parent.mkdir(parents=True)
            bad = [usage_record(10**310, 1), usage_record(10**307, 1), usage_record(10**307, 100_000),
                   usage_record(10**310, 2 * 10**310), usage_record(1, 10**400)]
            for row in bad:
                self.assertEqual(guardrails.classify_trace_event(row), ("usage_unknown", None, None))
            trace.write_bytes(b"\n".join(map(record_bytes, [usage_record(79_000), *bad])))
            self.assertIsNone(guardrails.context_budget({}, trace))  # Newest Main sample is unknown.
            out = subprocess.check_output([sys.executable, BIN_DIR / "session_doctor.py", "--copilot-home", cp, "--json", "--roots"])
            report = json.loads(out, parse_constant=self.fail)
            self.assertEqual(report["sessions"][0]["peak_context_pct"], 79.0)

    def test_baseline_separates_trace_evidence_from_current_settings(self):
        with tempfile.TemporaryDirectory() as td:
            cp = pathlib.Path(td)
            (cp / "settings.json").write_text('{"toolSearch":true}')
            trace = cp / "session-state/s/events.jsonl"
            trace.parent.mkdir(parents=True)
            data = [
                {"surface": "responses", "loadedCount": 101, "deferredCount": 0, "toolSearchEnabled": False},
                {"surface": "responses", "tools": [{"state": "loaded"}] * 100 + [{"deferred": True}]},
                {"surface": "chat", "loaded": 100, "deferred": 0},
            ]
            trace.write_text("\n".join(json.dumps({"type": "session.tool_baseline", "data": d}) for d in data))
            out = subprocess.check_output([sys.executable, BIN_DIR / "session_doctor.py", "--json", "--roots"],
                                          env=dict(os.environ, COPILOT_HOME=str(cp)))
            session, = json.loads(out)["sessions"]
            self.assertEqual([(b["loaded"], b["deferred"]) for b in session["baselines"]], [(101, 0)])
            self.assertEqual(session["findings"], ["101 tools loaded: toolSearch was off."])

    def test_latest_peak_baseline_uses_its_own_surface_prefix(self):
        with tempfile.TemporaryDirectory() as td:
            path = pathlib.Path(td) / "events.jsonl"
            for surface, reason in (("chat", "chat surface loads tools eagerly"),
                                    ("responses", "check model surface and deferred loading")):
                rows = [{"surface": "responses", "loaded": 120, "toolSearch": False},
                        {"surface": surface + ":capi:none:agent=", "loaded": 120, "deferred": 3},
                        {"surface": "chat", "loaded": 101}, {}]
                path.write_text("\n".join(json.dumps({"type": "session.tool_baseline", "data": row}) for row in rows))
                session = session_doctor.scan_session(path, True)
                self.assertEqual(session["baselines"], [dict(surface=surface, loaded=120, deferred=3, toolSearch=None)])
                self.assertEqual(session["findings"], [f"120 tools loaded: {reason}."])

    def test_global_hook_disable_overrides_complete_registration(self):
        with tempfile.TemporaryDirectory() as td:
            home = pathlib.Path(td)
            (home / "hooks").mkdir()
            hooks = {key: [dict(type="command", matcher=matcher, powershell=f"guardrails.py {action}",
                                bash=f"guardrails.py {action}")] for key, (action, matcher) in guardrails.HOOKS.items()}
            (home / "hooks/agent-os.json").write_text(json.dumps({"version": 1, "hooks": hooks}))
            for disabled in (True, False):
                (home / "settings.json").write_text(json.dumps({"disableAllHooks": disabled}))
                result = session_doctor.settings_health(home)
                self.assertEqual(result["hooks"], dict.fromkeys(hooks, not disabled))
                self.assertEqual(any("disabled by disableAllHooks" in f for f in result["findings"]), disabled)

    def test_trace_report_and_instruction_scope_in_both_formats(self):
        with tempfile.TemporaryDirectory() as td:
            home = pathlib.Path(td)
            cp, root = home / "redirect", home / "work"
            trace = cp / "session-state/recent/events.jsonl"
            trace.parent.mkdir(parents=True)
            (cp / "settings.json").write_text("{}")
            for name in ("AGENTS.md", "CLAUDE.md", "child/AGENTS.md", "child/deeper/AGENTS.md",
                         "node_modules/AGENTS.md", ".git/AGENTS.md", "child/CLAUDE.md"):
                p = root / name
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(b"x" * 8193)
            def event(kind, **fields):
                return {"type": kind, "data": fields}
            def call(name, args=None):
                return event("tool.execution_start", toolName=name, arguments=args or {})
            builder = call("task", {"agent_type": "deep-builder"})
            edit = call("edit", {"path": "file.py"})
            events = [event("session.tool_baseline", surface="chat", loaded=["tool"] * 101, deferred=[]),
                      builder, event("session.compaction_complete", success=True), {**builder, "agentId": "child"},
                      event("tool.execution_complete", toolName="edit"), {**edit, "agentId": "child"},
                      *[edit] * 4, *[call("task", {"agent_type": "clean-verifier"})] * 3,
                      call("manage_schedule", json.dumps({"action": "create", "interval": "15m"})),
                      *[call("view")] * 92]
            trace.write_text("\n".join(map(json.dumps, events)) + "\n{partial")
            old = cp / "session-state/old/events.jsonl"
            old.parent.mkdir()
            shutil.copyfile(trace, old)
            os.utime(old, (0, 0))
            cmd = [sys.executable, BIN_DIR / "session_doctor.py", "--copilot-home", cp, "--roots", root]
            before = {p: p.stat().st_mtime_ns for p in home.rglob("*")}
            report = json.loads(subprocess.check_output([*cmd, "--json"]))
            text = subprocess.check_output(cmd, text=True)
            self.assertEqual(before, {p: p.stat().st_mtime_ns for p in home.rglob("*")})
            session, = report["sessions"]
            self.assertEqual(session["session"], "recent")
            self.assertEqual((session["baselines"][0]["loaded"], session["baselines"][0]["deferred"]), (101, 0))
            self.assertEqual((session["compactions"], session["post_compaction_main_calls"],
                              session["post_compaction_builder_calls"]), (1, 100, 0))
            self.assertEqual((session["verifier_dispatches"], session["main_edits"], session["short_schedules"]),
                             (3, {"file.py": 4}, 1))
            self.assertEqual({pathlib.Path(x["path"]).relative_to(root).as_posix() for x in report["oversized_instructions"]},
                             {"AGENTS.md", "CLAUDE.md", "child/AGENTS.md", "child/CLAUDE.md"})
            for phrase in ("toolSearch: missing", "footer.showSchedules: missing", "Session hooks incomplete",
                           "chat surface", "Post-compaction Main sprawl", "ping-pong", "Same-file churn",
                           "short-interval manage_schedule", "Oversized instructions", "malformed trace"):
                self.assertIn(phrase, text)
                self.assertIn(phrase, json.dumps(report))
            with trace.open("a") as f:
                f.write("\n" + json.dumps(builder))
            after = json.loads(subprocess.check_output([*cmd, "--json", "--max-agents-md-kb", "9", "--days", "1"]))
            self.assertEqual(after["oversized_instructions"], [])
            self.assertNotIn("Main sprawl", str(after))


    def test_quick_ground_reports_surface_parity_hooks_and_canvases(self):
        with tempfile.TemporaryDirectory() as td:
            home = pathlib.Path(td)
            cp, app, ws, fake_repo = home / "cp", home / ".agent-os", home / "ws", home / "repo"
            (cp / "hooks").mkdir(parents=True)
            (cp / "settings.json").write_text(json.dumps({
                "toolSearch": True, "contextManagementTools": True, "effortLevel": "xhigh",
                "contextTier": "long_context", "sessionManagementTools": {"enabled": False},
                "footer": {"showModelEffort": True, "showContextWindow": True, "showYolo": True, "showSchedules": True},
                "subagents": {"maxDepth": 1, "maxConcurrency": 4},
            }))
            hooks = {key: [dict(type="command", matcher=matcher, powershell=f"guardrails.py {action}",
                                bash=f"guardrails.py {action}")] for key, (action, matcher) in guardrails.HOOKS.items()}
            hooks["agentStop"] = [dict(type="command", powershell="guardrails.py agent-stop", bash="guardrails.py agent-stop")]
            (cp / "hooks/agent-os.json").write_text(json.dumps({"version": 1, "hooks": hooks}))
            # Empty arrays count as 0 active events; non-empty entries count accurately.
            (cp / "hooks/other.json").write_text(json.dumps({
                "version": 1, "hooks": {"Stop": [], "PreToolUse": [{"type": "command", "bash": "echo hi"}]}
            }))
            # Executable extension is discovered; manifest without extension.mjs is ignored; invalid top-level keys are flagged.
            ext = ws / ".github/extensions/demo-ext"
            ext.mkdir(parents=True)
            (ext / "extension.json").write_text(json.dumps({
                "schemaVersion": 1, "initialization": "module",
                "canvases": [{"id": "demo-canvas"}], "tools": [{"name": "demo_tool"}],
            }))
            (ext / "extension.mjs").write_text("export default {};\n")
            bad_ext = ws / ".github/extensions/bad-ext"
            bad_ext.mkdir(parents=True)
            (bad_ext / "extension.json").write_text(json.dumps({
                "schemaVersion": 1, "name": "bad-ext", "tools": [{"name": "x"}],
            }))
            (bad_ext / "extension.mjs").write_text("export default {};\n")
            dead_ext = ws / ".github/extensions/broken"
            dead_ext.mkdir(parents=True)
            (dead_ext / "extension.json").write_text(json.dumps({"schemaVersion": 1, "canvases": [{"id": "ghost"}]}))
            # Build a minimal repo with one non-payload file inside core/ and one CRLF-only vs one drifted file.
            for rel in session_doctor.CORE_PAYLOAD_FILES:
                src = fake_repo / "core" / rel
                dst = app / "core" / rel
                src.parent.mkdir(parents=True, exist_ok=True)
                dst.parent.mkdir(parents=True, exist_ok=True)
                src.write_bytes(b"line1\nline2\n")
                dst.write_bytes(b"line1\nline2\n")
            (fake_repo / "core/scratch_non_payload.txt").write_text("ignored\n")
            (app / "core/hooks/guardrails.py").write_bytes(b"line1\r\nline2\r\n")
            with mock.patch.dict(os.environ, {"ORCA_PANE_KEY": "", "ORCA_TAB_ID": "", "WT_SESSION": "wt-1"}, clear=False):
                data = session_doctor.quick_ground(cp, [ws], repo=fake_repo, agent_os_home=app)
            self.assertEqual(data["surface"]["host"], "windows-terminal")
            self.assertEqual(data["surface"]["canvases_discovered"], ["demo-canvas"])
            self.assertEqual(data["surface"]["hooks_retired"], ["agentStop"])
            self.assertFalse(data["surface"]["hooks_managed"])
            self.assertEqual(data["surface"]["hooks_other"][0]["count"], 1)
            self.assertEqual(data["parity"][0]["status"], "matched_crlf")
            self.assertEqual(data["parity"][0]["drifted"], [])
            self.assertEqual(data["parity"][0]["missing_live"], [])
            self.assertTrue(any("remove manually from user-owned agent-os.json" in a for a in data["advisories"]))
            self.assertTrue(any("Invalid extension.json for project:bad-ext" in a for a in data["advisories"]))
            # Enclosing git repo works even from a deep subdirectory like core/hooks.
            self.assertEqual(session_doctor._git_summary(REPO_ROOT / "core/hooks")["name"], REPO_ROOT.name)
            text = session_doctor.format_quick_ground(data)
            for needle in ("WHERE:", "SURFACE:", "canvases_discovered=[demo-canvas]", "retired=[agentStop]", "other.json:1", "matched(eol-only:1)"):
                self.assertIn(needle, text)

class TestVerifyHtml(unittest.TestCase):
    def test_nondefault_tab_overflow_is_not_hidden_by_the_first_tab(self):
        page = mock.Mock()
        tabs = page.locator.return_value
        tabs.count.return_value = 2
        tabs.nth.side_effect = [mock.Mock(), mock.Mock()]
        original = dict(brokenImgs=[], emptySvgs=0, overflowX=0, bodyHeight=500)
        page.evaluate.side_effect = [original.copy(), original.copy(), dict(original, overflowX=200), None]
        browser = mock.Mock()
        browser.new_page.return_value = page
        result = verify_html.render_verify_html(REPO_ROOT / "START-HERE.html", browser=browser,
                                                viewports=(("mobile", 390, 844),))
        self.assertEqual(result["errors"], [])
        self.assertIn("200px wider", result["warnings"][0])
        self.assertEqual(result["metrics"]["mobile"]["tabs"][1]["overflowX"], 200)

    def test_driver_start_failure_preserves_static_results(self) -> None:
        api = mock.Mock()
        api.sync_playwright.return_value.start.side_effect = OSError("driver missing")
        with tempfile.TemporaryDirectory() as td, mock.patch.dict(sys.modules, {"playwright.sync_api": api}):
            good, bad = (pathlib.Path(td) / name for name in ("good.html", "bad.html"))
            good.write_text("<title>Good</title>")
            bad.write_text('<title>Bad</title><a href="#missing">link</a>')
            for flags, files, expected in ((["--render"], [good], 0), (["--render", "--strict-warnings"], [good], 1),
                                           (["--require-render"], [good, bad], 1)):
                output = StringIO()
                with redirect_stdout(output):
                    self.assertEqual(verify_html.main(["--json", *flags, *map(str, files)]), expected)
                results = json.loads(output.getvalue())["results"]
                for result in results:
                    self.assertFalse(result["runtime"]["rendered"])
                    self.assertIn("driver missing", result["runtime"]["skipped_reason"])
                if bad in files:
                    self.assertTrue(any("driver missing" in err for err in results[0]["errors"]))
                    self.assertIn("Broken same-page anchor: #missing", results[1]["errors"])

    def test_local_markdown_occurrences_targets_base_and_strict_exit(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            (root / "notes.MD").touch()
            (root / "view").touch()
            (root / "asset.md").touch()
            page = root / "index.html"
            body = """<title>Links</title><a href="notes%2EMD?raw=1#sec">a</a>
                <a href="notes.MD">b</a><a href="notes.MD">c</a>
                <a href="https://example.com/README.md">web</a><a href="//example.com/x.md">network</a>
                <a href="view?file=notes.md">view</a><a href="mailto:user@example.com">mail</a>
                <img src="asset.md"><script src="asset.md"></script><link href="asset.md">"""
            page.write_text(body + f'<a href="{page.as_uri()}">file URL</a>')
            res = verify_html.verify_html(page)
            self.assertEqual(res["errors"], [])
            self.assertEqual(len(res["warnings"]), 1)
            self.assertIn("3 link(s), 1 unique targets", res["warnings"][0])
            self.assertIn("notes%2EMD?raw=1#sec", res["warnings"][0])
            with redirect_stdout(StringIO()):
                self.assertEqual(verify_html.main([str(page)]), 0)
                self.assertEqual(verify_html.main(["--strict-warnings", str(page)]), 1)
            page.write_text(body + '<a href="missing.md">404</a>')
            res = verify_html.verify_html(page)
            self.assertIn("Missing local asset/link: missing.md", res["errors"])
            self.assertEqual(len(res["warnings"]), 1)
            self.assertIn("4 link(s), 2 unique targets", res["warnings"][0])
            page.write_text('<base href="https://example.com/docs/">' + body + '<a href="#remote">remote</a>')
            res = verify_html.verify_html(page)
            self.assertEqual((res["errors"], res["warnings"]), ([], []))
            page.write_text('<base href="somewhere/"><title>Relative base</title><a href="notes.MD">doc</a>')
            self.assertIn("Missing local asset/link: notes.MD", verify_html.verify_html(page)["errors"])

    def test_required_paint_navigation_failures_and_unavailable_browser(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            page = pathlib.Path(td) / "index.html"
            page.write_text("<title>Paint</title>")
            browser = mock.Mock()
            desktop, mobile = mock.Mock(), mock.Mock()
            browser.new_page.side_effect = [desktop, mobile]
            desktop.goto.side_effect = RuntimeError("navigation failed")
            mobile.locator.return_value.count.return_value = 0
            mobile.evaluate.return_value = dict(brokenImgs=["img.png"], emptySvgs=0, overflowX=0, bodyHeight=18000)
            mobile.screenshot.side_effect = RuntimeError("paint failed")
            res = verify_html.render_verify_html(page, browser=browser, max_height=0)
            self.assertTrue(res["rendered"])
            self.assertEqual(len(res["errors"]), 3, res)
            self.assertIn("[desktop] Render check failed", res["errors"][0])
            self.assertIn("[mobile] Broken rendered images", res["errors"][1])
            self.assertIn("[mobile] Viewport paint failed", res["errors"][2])
            mobile.screenshot.assert_called_once_with(full_page=False, timeout=10000)
            desktop.close.assert_called_once()
            mobile.close.assert_called_once()
            self.assertFalse(res["screenshots"] or res["warnings"])

            @contextmanager
            def unavailable():
                yield None, "browser unavailable"
            with mock.patch.object(verify_html, "_browser_session", unavailable), redirect_stdout(StringIO()):
                self.assertEqual(verify_html.main(["--render", str(page)]), 0)
                self.assertEqual(verify_html.main(["--require-render", str(page)]), 1)

    def test_live_render_timeout_keeps_findings_and_unique_captures(self) -> None:
        try:
            from playwright.sync_api import BrowserType, Page
        except ImportError:
            self.skipTest("Playwright not installed")
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td).resolve()
            tall, small = [root / parent / "index.html" for parent in ("tall", "small")]
            tall.parent.mkdir()
            small.parent.mkdir()
            (tall.parent / "notes.MD").touch()
            tall.write_text('<title>Tall</title><div style="height:16000px"></div>'
                            '<a href="notes%2EMD?raw=1">notes</a><img src="missing.png">')
            small.write_text("<title>Short</title>")
            shots = root / "shots"
            launch, screenshot = BrowserType.launch, Page.screenshot

            def force_timeout(page, **kwargs):
                if kwargs["full_page"] and page.url == tall.as_uri():
                    self.assertEqual(kwargs["timeout"], 15000)
                    pathlib.Path(kwargs["path"]).write_bytes(b"partial")
                    raise TimeoutError("forced full-page timeout\nCall log:\n  waiting for paint")
                return screenshot(page, **kwargs)

            buffer = StringIO()
            with mock.patch.object(Page, "screenshot", force_timeout), redirect_stdout(buffer), \
                 mock.patch.object(BrowserType, "launch", autospec=True, side_effect=launch) as launches:
                exit_code = verify_html.main(["--require-render", "--json", "--screenshot-dir", str(shots),
                                              str(tall), str(small)])
            self.assertEqual(launches.call_count, 1)
            first, second = json.loads(buffer.getvalue())["results"]
            rt = first["runtime"]
            if not rt["rendered"]:
                self.skipTest(rt["skipped_reason"])
            self.assertEqual(exit_code, 1)
            self.assertTrue(any("Broken rendered images" in e for e in rt["errors"]), rt)
            self.assertTrue(any("Local raw Markdown" in w for w in first["warnings"]))
            self.assertTrue(any("Excessively tall page" in w for w in rt["warnings"]))
            warning, = (w for w in rt["warnings"] if "Full-page screenshot failed/timed out" in w)
            self.assertTrue(warning.endswith(": forced full-page timeout"))
            self.assertEqual(len(warning.splitlines()), 1)
            self.assertEqual(set(rt["metrics"]), {"desktop", "mobile"})
            self.assertGreater(rt["metrics"]["desktop"]["bodyHeight"], 15000)
            viewport, mobile = map(pathlib.Path, rt["screenshots"])
            self.assertTrue(viewport.name.endswith("index-desktop-viewport.png"))
            self.assertTrue(mobile.name.endswith("index-mobile.png"))
            self.assertFalse(viewport.with_name(viewport.name.replace("-viewport.png", ".png")).exists())
            self.assertTrue(second["passed"], second)
            self.assertEqual(len(second["runtime"]["screenshots"]), 3)
            listed = set(second["runtime"]["screenshots"] + rt["screenshots"])
            self.assertEqual(len(listed), 5)
            self.assertEqual(listed, {str(p) for p in shots.glob("*.png")})
            for name in listed:
                self.assertTrue(pathlib.Path(name).read_bytes().startswith(b"\x89PNG"))

    def test_desktop_height_budget_and_standalone_browser_ownership(self) -> None:
        browser = mock.Mock()
        page = browser.new_page.return_value
        page.locator.return_value.count.return_value = 0
        page.evaluate.return_value = dict(brokenImgs=[], emptySvgs=0, overflowX=0, bodyHeight=16000)

        @contextmanager
        def available():
            try:
                yield browser, "test-browser"
            finally:
                browser.close()

        with tempfile.TemporaryDirectory() as td, mock.patch.object(verify_html, "_browser_session", available):
            file = pathlib.Path(td) / "index.html"
            file.write_text("<title>Height</title>")
            standalone = verify_html.render_verify_html(file)
            self.assertTrue(standalone["rendered"])
            self.assertEqual(len(standalone["warnings"]), 1)
            self.assertIn("[desktop] Excessively tall page (16000px > 15000px)", standalone["warnings"][0])
            browser.close.assert_called_once()
            with redirect_stdout(StringIO()):
                self.assertEqual(verify_html.main(["--require-render", "--strict-warnings", str(file)]), 1)
                self.assertEqual(verify_html.main(["--require-render", "--strict-warnings", "--max-height", "0", str(file)]), 0)
                self.assertEqual(verify_html.main(["--require-render", "--strict-warnings", "--max-height", "16000", str(file)]), 0)

    def test_start_here_passes(self) -> None:
        res = verify_html.verify_html(REPO_ROOT / "START-HERE.html")
        self.assertTrue(res["passed"], f"START-HERE.html failed: {res['errors']}")
        self.assertGreaterEqual(res["anchors_checked"], 6)
        self.assertGreaterEqual(res["tabs_checked"], 3)

    def test_catches_broken_anchor_tab_and_dark_bg(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = pathlib.Path(td) / "bad.html"
            p.write_text(
                """<!doctype html><html><head><title>Bad</title>
                <style>:root { --bg: #0d1117; }</style></head>
                <body><a href="#missing">Jump</a><button data-tab="nope">Tab</button>
                <img src="missing.png"></body></html>""",
                encoding="utf-8",
            )
            res = verify_html.verify_html(p)
            self.assertFalse(res["passed"])
            joined = "\n".join(res["errors"])
            self.assertIn("Broken same-page anchor: #missing", joined)
            self.assertIn("Broken data-tab target: nope", joined)
            self.assertIn("Missing local asset/link: missing.png", joined)
            self.assertIn("Dark page background", joined)


class TestWatchDelta(unittest.TestCase):
    def test_unchanged_returns_2_and_change_returns_0(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            state = pathlib.Path(td) / "state.json"
            f = pathlib.Path(td) / "val.txt"
            f.write_text("v1\n", encoding="utf-8")
            cmd = f'{sys.executable} -c "import pathlib; print(pathlib.Path(r\'{f}\').read_text())"'

            rc1, p1 = watch_delta.probe_delta(cmd, state, fire_on_init=False)
            self.assertEqual(rc1, 2)
            self.assertFalse(p1["changed"])

            rc2, p2 = watch_delta.probe_delta(cmd, state, fire_on_init=False)
            self.assertEqual(rc2, 2)
            self.assertFalse(p2["changed"])

            f.write_text("v2\n", encoding="utf-8")
            rc3, p3 = watch_delta.probe_delta(cmd, state, fire_on_init=False)
            self.assertEqual(rc3, 0)
            self.assertTrue(p3["changed"])


class TestArtifactContract(unittest.TestCase):
    def test_valid_and_anti_spin_delta(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = pathlib.Path(td)
            brief = d / "brief.json"
            brief.write_text(
                json.dumps(
                    {
                        "mission_id": "m-1",
                        "outcome": "Fix parser bug",
                        "work_dir": str(d),
                        "acceptance_checks": ["pytest"],
                    }
                ),
                encoding="utf-8",
            )
            self.assertEqual(check_artifact.validate_artifact("brief", brief), [])

            r1 = d / "r1.json"
            r2 = d / "r2.json"
            base_rec = {
                "mission_id": "m-1",
                "round": 1,
                "status": "partial",
                "deliverables": ["a.py"],
                "checks_executed": [{"command": "pytest", "exit_code": 0}],
                "state_fingerprint": "abc123",
            }
            r1.write_text(json.dumps(base_rec), encoding="utf-8")
            r2.write_text(json.dumps({**base_rec, "round": 2}), encoding="utf-8")
            self.assertEqual(check_artifact.validate_artifact("receipt", r1), [])
            spin_errs = check_artifact.check_progress_delta(r1, r2)
            self.assertTrue(any("Zero state delta" in e for e in spin_errs))

    def test_rejects_bad_completed_receipt_and_inconsistent_verdict(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = pathlib.Path(td)
            bad_rec = d / "bad_receipt.json"
            bad_rec.write_text(
                json.dumps(
                    {
                        "mission_id": "   ",
                        "round": -1,
                        "status": "completed",
                        "deliverables": ["a.py"],
                        "checks_executed": [],
                    }
                ),
                encoding="utf-8",
            )
            errs = "\n".join(check_artifact.validate_artifact("receipt", bad_rec))
            self.assertIn("mission_id", errs)
            self.assertIn("round", errs)
            self.assertIn("at least one executed check", errs)

            fail_rec = d / "fail_completed.json"
            fail_rec.write_text(
                json.dumps(
                    {
                        "mission_id": "m-1",
                        "round": True,
                        "status": "completed",
                        "deliverables": ["a.py"],
                        "checks_executed": [{"command": "pytest", "exit_code": 1}],
                    }
                ),
                encoding="utf-8",
            )
            errs2 = "\n".join(check_artifact.validate_artifact("receipt", fail_rec))
            self.assertIn("round", errs2)
            self.assertIn("failing checks", errs2)

            bad_verdict = d / "bad_verdict.json"
            bad_verdict.write_text(
                json.dumps(
                    {
                        "mission_id": "m-1",
                        "round": 1,
                        "status": "PASS",
                        "checks_run": ["pytest"],
                        "defects": [
                            {"severity": "high", "location": "a.py:1", "issue": "crash", "fix": "handle null"}
                        ],
                    }
                ),
                encoding="utf-8",
            )
            errs3 = "\n".join(check_artifact.validate_artifact("verdict", bad_verdict))
            self.assertIn("high-severity defects", errs3)

            wf_src = WORKFLOW.read_text(encoding="utf-8")
            self.assertIn('type: "array"', wf_src)
            self.assertIn('required: ["severity", "location", "issue", "fix"]', wf_src)


class TestVerifyPrScope(unittest.TestCase):
    def test_leaks_are_deduplicated_only_at_the_same_diff_location(self):
        with tempfile.TemporaryDirectory() as td:
            repo = pathlib.Path(td)
            def git(*args):
                subprocess.run(["git", "-C", td, "-c", "user.name=Test", "-c", "user.email=test@example.com",
                                *args], check=True, capture_output=True)
            git("init")
            git("commit", "--allow-empty", "-m", "baseline")
            secret = "AKIA" + "X" * 16
            line = f"key = '{secret}'"
            first, second = repo / "one.txt", repo / "two.txt"
            def check(n, **kwargs):
                result = verify_pr_scope.verify_pr_scope(repo, **kwargs)
                self.assertEqual(len(result["errors"]), n)
                self.assertTrue(all("AWS access key" in err and secret not in err for err in result["errors"]))
            first.write_text(line + " # staged\n")
            git("add", first.name)
            first.write_text(line + " # edited\n")
            check(1)
            first.unlink()  # Index-only leak.
            check(1)
            for path in (first, second):
                path.write_text(line + "\n")
            git("add", ".")
            check(2)
            git("commit", "-m", "two locations")
            check(2, base="HEAD~1")
            # A different new line number in the second hunk is a distinct location.
            first.write_text(line + "\nseparator\n" + line + "\n")
            git("add", first.name)
            first.write_text(line + "\nseparator\n\n" + line + "\n")
            check(2)

    def test_detects_secret_and_validates_clean_repo(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = pathlib.Path(td)
            subprocess.run(["git", "-C", str(repo), "init", "-b", "main"], check=True, capture_output=True)
            subprocess.run(["git", "-C", str(repo), "config", "user.email", "test@example.com"], check=True)
            subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True)
            (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
            subprocess.run(["git", "-C", str(repo), "commit", "-m", "init"], check=True, capture_output=True)

            (repo / "app.py").write_text("x = 2\n", encoding="utf-8")
            res_ok = verify_pr_scope.verify_pr_scope(repo)
            self.assertTrue(res_ok["passed"], res_ok["errors"])

            (repo / "app.py").write_text("key = 'AKIA1234567890ABCDEF'\n", encoding="utf-8")
            res_bad = verify_pr_scope.verify_pr_scope(repo)
            self.assertFalse(res_bad["passed"])
            self.assertTrue(any("AWS access key" in e for e in res_bad["errors"]))
            subprocess.run(["git", "-C", str(repo), "add", "app.py"], check=True)
            for content in (None, "x = 1\n"):
                if content:
                    (repo / "app.py").write_text(content, encoding="utf-8")
                staged = verify_pr_scope.verify_pr_scope(repo)
                self.assertEqual(staged["errors"], ["Potential leak (AWS access key) detected in added diff line."])
                self.assertFalse(staged["passed"])


class TestSpawnWorkerAndWorkflow(unittest.TestCase):
    def test_worker_accepts_only_a_fresh_mission_matched_receipt(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            brief, receipt = (pathlib.Path(td) / f"{name}.json" for name in ("brief", "receipt"))
            brief.write_text(json.dumps(dict(mission_id="new", outcome="Check build", work_dir=td,
                                             acceptance_checks=["test"])))
            valid = dict(mission_id="new", round=1, status="completed", deliverables=["result"],
                         brief_sha256=hashlib.sha256(brief.read_bytes()).hexdigest(),
                         checks_executed=[{"command": "test", "exit_code": 0}])
            wrong = {**valid, "mission_id": "old"}

            def run(child):
                out = StringIO()
                with mock.patch.object(spawn_worker, "build_command", return_value=[sys.executable, "-c", *child]), \
                     redirect_stdout(out):
                    rc = spawn_worker.main(["--brief", str(brief), "--harness", "copilot"])
                result = json.loads(out.getvalue())
                self.assertEqual(result["worker_exit_code"], 0)
                self.assertEqual(result["receipt_valid"], rc == 0)
                return rc, " ".join(result["receipt_errors"])

            write = "from pathlib import Path; import sys; Path(sys.argv[1]).write_text(sys.argv[2])"
            touch_only = "import os, sys; os.utime(sys.argv[1], None) if os.path.exists(sys.argv[1]) else None"
            for existing in (wrong, valid):
                receipt.write_text(json.dumps(existing))
                rc, errors = run(["pass"])
                self.assertEqual(rc, 1)
                self.assertIn("not found", errors.lower())
                self.assertTrue(any(pathlib.Path(td).glob("receipt.prev.*.json")))
            # Even a child attempting to touch the previous same-mission receipt fails because prior receipt was archived.
            receipt.write_text(json.dumps(valid))
            rc, errors = run([touch_only, str(receipt)])
            self.assertEqual(rc, 1)
            self.assertIn("not found", errors.lower())
            # Writing a wrong-mission receipt fails mission_id validation.
            rc, errors = run([write, str(receipt), json.dumps(wrong)])
            self.assertEqual(rc, 1)
            self.assertIn("mission_id", errors)
            # Writing a fresh valid receipt succeeds.
            self.assertEqual(run([write, str(receipt), json.dumps(valid)]), (0, ""))

    def test_documented_workflow_example_supplies_required_args(self) -> None:
        guide = (REPO_ROOT / "START-HERE.html").read_text(encoding="utf-8")
        example, = re.findall(r"<code>(copilot workflow run dual-plane-mission[^<]*)</code>", guide)
        self.assertIn("--args '@args.json'", unescape(example))
        payload_match, = re.findall(r'<code>(\{"goal":[^<]*\})</code>', guide)
        payload = json.loads(unescape(payload_match))
        self.assertTrue(payload["goal"])
        self.assertEqual(payload["workDir"], ".")

    def test_direct_checkout_worker_dry_run(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = pathlib.Path(td)
            brief = home / "brief.json"
            brief.write_text(json.dumps({"mission_id": "dry", "outcome": "Test launch", "work_dir": td,
                                         "acceptance_checks": ["run tests"]}))
            env = dict(os.environ, HOME=td, USERPROFILE=td, COPILOT_HOME=str(home / ".copilot"))
            output = subprocess.check_output([sys.executable, "-I", OPTIONAL / "bin/spawn_worker.py",
                                              "--brief", brief, "--harness", "copilot", "--dry-run"], env=env)
            cmd = json.loads(output)["command"]
            self.assertEqual(cmd[0], "copilot")
            self.assertEqual(cmd[cmd.index("--model") + 1], "gpt-6.2-astra")
            self.assertEqual(cmd[cmd.index("--reasoning-effort") + 1], "xhigh")

    def test_command_builders_cross_platform(self) -> None:
        cmd_cp = spawn_worker.build_command(
            "copilot", prompt="hi", model="gpt-5.3-codex", effort="xhigh", agent="deep-builder", session_id="u1"
        )
        self.assertEqual(cmd_cp[0], "copilot")
        self.assertIn("--yolo", cmd_cp)
        self.assertIn("--model", cmd_cp)

        # Sentinel "inherit" must never be emitted on CLI flags
        cmd_inh = spawn_worker.build_command(
            "copilot", prompt="hi", model="inherit", effort="inherit", agent="deep-builder", session_id="u1", context_tier="inherit"
        )
        self.assertNotIn("inherit", cmd_inh)
        self.assertNotIn("--model", cmd_inh)
        self.assertNotIn("--reasoning-effort", cmd_inh)
        self.assertNotIn("--context", cmd_inh)

        # Claude / Codex never receive Copilot model IDs from settings.json unless explicitly provided
        cmd_cl = spawn_worker.build_command(
            "claude", prompt="hi", model=None, effort="xhigh", agent="deep-builder", session_id="u1"
        )
        self.assertEqual(cmd_cl[0], "claude")
        self.assertNotIn("--model", cmd_cl)

        cmd_cx = spawn_worker.build_command(
            "codex", prompt="hi", model="gpt-5.3-codex", effort="xhigh", agent=None, session_id="u1"
        )
        self.assertEqual(cmd_cx[:2], ["codex", "exec"])
        self.assertIn("--model", cmd_cx)

    def test_workflow_stub_execution_convergence_and_routing(self) -> None:
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")
        wf = WORKFLOW
        with tempfile.TemporaryDirectory() as td:
            home = pathlib.Path(td)
            cp = home / ".copilot"
            cp.mkdir()
            # Deliberately separate Principal settings from the editorial routing.
            settings = json.loads((REPO_ROOT / "core/models.default.json").read_text())
            settings["subagents"]["agents"]["editorial-designer"]["model"] = "design-only"
            (cp / "settings.json").write_text(json.dumps(settings))
            evaluator = home / ".agent-os/core/verifiers/check_artifact.py"
            evaluator.parent.mkdir(parents=True)
            shutil.copyfile(VERIFIERS / evaluator.name, evaluator)
            shutil.copyfile(REPO_ROOT / "core/models.default.json", evaluator.parents[1] / "models.default.json")
            harness_mjs = home / "run_stub.mjs"
            loader_mjs = home / "sdk_stub.mjs"
            loader_mjs.write_text(
                """export function defineWorkflow(cfg) { return cfg; }
export async function joinSession({ workflows }) {
  globalThis.__CAPTURED_WORKFLOWS = workflows;
  return {};
}
""",
                encoding="utf-8",
            )
            expected = 'from "@github/copilot-sdk/extension";'
            wf_src = wf.read_text(encoding="utf-8")
            self.assertEqual(wf_src.count(expected), 1)
            wf_src = wf_src.replace(expected, f'from "{loader_mjs.as_uri()}";')
            wf_copy = home / "wf_under_test.mjs"
            wf_copy.write_text(wf_src, encoding="utf-8")
            harness_mjs.write_text(
                f"""import "{wf_copy.as_uri()}";
import {{ writeFileSync }} from "node:fs";
import {{ createHash }} from "node:crypto";
const wf = globalThis.__CAPTURED_WORKFLOWS[0];
const output = new URL("./parser.py", import.meta.url);
writeFileSync(output, "tested");
const calls = [];
const steps = [];
const journal = new Map();
let interrupted = false;
const ctx = {{
  runId: "test-mission",
  args: {{ goal: "Fix parser edge case", workDir: process.env.HOME, maxRounds: 5, ...JSON.parse(process.argv[2] || "{{}}") }},
  phase(name) {{
    if (name === "Present" && ctx.args.interrupt && !interrupted) {{
      interrupted = true;
      throw Error("test interruption");
    }}
  }},
  log() {{}},
  async pause() {{}},
  async step(key, fn) {{
    steps.push(key);
    if (!journal.has(key)) journal.set(key, JSON.stringify(await fn()));
    return JSON.parse(journal.get(key));
  }},
  async agent(prompt, opts) {{
    calls.push({{ prompt, opts }});
    if (opts.label === "scout:recon") return "Found parser.py:12";
    if (opts.label === "frame:brief") return {{summary: ctx.args.scope || "Fix null handling in parser.py",
      acceptance_checks: ["test"], required_files: ctx.args.advice ? [] : ["parser.py"]}};
    if (opts.label.startsWith("build:")) {{
      const content = opts.label === "build:r2" ? "repaired" : "tested";
      writeFileSync(output, content);
      return {{
      summary: "Edited parser.py", status: ctx.args.blocked ? "blocked" : "completed",
      state_fingerprint: "v1", deliverables: ["parser.py"],
      verified_facts: ["The oldest reader drops a field."], open_unknowns: ["Other readers were not checked."],
      file_hashes: ctx.args.advice ? [] : [{{ path: "parser.py", sha256: createHash("sha256").update(content).digest("hex") }}],
      checks_executed: [{{command: ctx.args.missing ? "other" : "test", exit_code: ctx.args.fail ? 1 : 0}}]
      }};
    }}
    if (opts.label.startsWith("draft:")) {{
      if (ctx.args.overwrite) writeFileSync(output, "changed by presenter");
      if (ctx.args.noReport) return null;
      if (ctx.args.reverse && opts.label === "draft:r1") return "Retire the old format.";
      return ctx.args.answer || "Keep both formats.";
    }}
    const snapshot = prompt.match(/reviewed_snapshot: ([0-9a-f]{{64}})/)?.[1];
    if (readerChanged) return {{status:"ESCALATE", summary:"Reader evidence changed", reviewed_snapshot:snapshot}};
    const revision = {{reviewed_snapshot: ctx.args.wrongReview ? "old" : snapshot, checks_run:["read-back"],
      state_fingerprint:ctx.args.oldRevision ? "v0" : "v1"}};
    if (ctx.args.reverse && prompt.includes('Draft: "Retire the old format."')) return {{
      ...revision, status:"REVISE", summary:"Wrong reader action",
      defects:[{{severity:"high",location:"answer",issue:"Old reader breaks",fix:"Keep both formats"}}]
    }};
    if (ctx.args.pass) return {{
      status: "PASS", summary: "check", checks_run: ["test"], state_fingerprint: ctx.args.stale ? "v0" : "v1",
      reviewed_snapshot: ctx.args.priorSnapshot || snapshot,
      defects: ctx.args.defect ? [{{severity:"high",location:"file",issue:"wrong",fix:"fix"}}] : []
    }};
    if (opts.label === "verify:r1") {{
      return {{
        ...revision, status: "REVISE",
        summary: "Missing empty-input test",
        defects: [{{ severity: "high", location: "parser.py:12", issue: "No empty test", fix: "Add test_empty" }}],
      }};
    }}
    if (opts.label === "verify:r2") {{
      return {{
        ...revision, status: "REVISE",
        summary: "Still missing test_empty",
        defects: [{{ severity: "high", location: "parser.py:12", issue: "Still missing", fix: "Add test_empty" }}],
      }};
    }}
    throw Error("Unexpected agent call: " + opts.label);
  }},
}};
let readerChanged = false;
const cache = new Map(), agent = ctx.agent;
ctx.agent = async (prompt, opts) => {{
  const key = JSON.stringify([prompt, opts]);
  if (!cache.has(key)) cache.set(key, await agent(prompt, opts));
  return cache.get(key);
}};
let result;
try {{
  result = await wf.run(ctx);
}} catch (error) {{
  if (!interrupted || error.message !== "test interruption") throw error;
  result = {{ status: "interrupted" }};
}}
readerChanged = !!ctx.args.resume;
if (ctx.args.replaceAfterRepair) writeFileSync(output, "superseded");
const resumed = ctx.args.resume || interrupted ? await wf.run(ctx) : null;
console.log(JSON.stringify({{ steps, calls, result, resumed }}));
""",
                encoding="utf-8",
            )
            env = dict(os.environ, HOME=td, USERPROFILE=td, COPILOT_HOME=str(cp), AGENT_OS_PYTHON=sys.executable)
            env.pop("AGENT_OS_PRINCIPAL_MODEL", None)
            proc = subprocess.run([node, str(harness_mjs)], env=env, capture_output=True, text=True, check=False)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            out = json.loads(proc.stdout)
            self.assertIn("resolve-routing-v3", out["steps"])
            # Bounded convergence caps maxRounds=5 at 2 passes and escalates when unresolved
            verify_calls = [c for c in out["calls"] if c["opts"]["label"].startswith("verify:")]
            self.assertEqual(len(verify_calls), 2)
            self.assertEqual(out["result"]["status"], "ESCALATE")
            self.assertTrue(out["result"]["unresolvedAfterMaxRounds"])
            # Dynamic routing reads the role settings without borrowing the designer's effort.
            build_call = [c for c in out["calls"] if c["opts"]["label"] == "build:r1"][0]
            scout_call = [c for c in out["calls"] if c["opts"]["label"] == "scout:recon"][0]
            self.assertEqual(build_call["opts"]["model"], "gpt-6.2-astra")
            self.assertEqual(scout_call["opts"]["model"], "gpt-6.2-sol")
            frame = next(c["opts"] for c in out["calls"] if c["opts"]["label"] == "frame:brief")
            self.assertEqual((frame["model"], frame["reasoningEffort"]), ("gpt-6.3-astra", "xhigh"))
            # Author-blind Pass 1 + targeted Pass 2 receiving Pass-1 defects
            self.assertNotIn("gpt-6.2-astra", verify_calls[0]["prompt"])
            self.assertNotIn("deep-builder", verify_calls[0]["prompt"])
            self.assertIn("Targeted Closure", verify_calls[1]["prompt"])
            self.assertIn("Add test_empty", verify_calls[1]["prompt"])

            def routing(**args):
                result = subprocess.check_output([node, harness_mjs, json.dumps(args)], env=env)
                return json.loads(result)["result"]["routing"]

            for flag in ("blocked", "missing", "fail", "stale", "defect", "clean"):
                payload = json.dumps({"pass": True, flag: True})
                run = json.loads(subprocess.check_output([node, harness_mjs, payload], env=env))["result"]
                self.assertEqual(run["status"], "PASS" if flag == "clean" else "ESCALATE", (flag, run))
            self.assertEqual(run["evidence"]["checked_files"], ["parser.py"])
            self.assertEqual(run["report"], "Keep both formats.")
            for advice in (True, False):
                payload = json.dumps({"pass": True, "resume": True, "advice": advice})
                attempt = json.loads(subprocess.check_output([node, harness_mjs, payload], env=env))
                self.assertEqual((attempt["result"]["status"], attempt["resumed"]["status"]), ("PASS", "ESCALATE"))
                labels = [c["opts"]["label"] for c in attempt["calls"]]
                self.assertEqual((labels.count("build:r1"), labels.count("verify:r1")), (1, 2))
                self.assertNotIn("Keep both formats.", attempt["resumed"]["report"])
            for changed in ("none", "resume", "replaceAfterRepair"):
                payload = json.dumps({"pass": True, "reverse": True, "interrupt": True, changed: True})
                attempt = json.loads(subprocess.check_output([node, harness_mjs, payload], env=env))
                self.assertEqual(attempt["result"]["status"], "interrupted")
                resumed = attempt["resumed"]
                self.assertEqual(resumed["status"], "PASS" if changed == "none" else "ESCALATE")
                labels = [c["opts"]["label"] for c in attempt["calls"]]
                self.assertEqual([labels.count(k) for k in ("build:r1", "verify:r1", "build:r2", "verify:r2")],
                                 [1, 1, 1, 2])
                if changed == "none":
                    self.assertEqual((resumed["rounds"], resumed["report"]), (2, "Keep both formats."))
            for flag in ("wrongReview", "oldRevision"):
                rejected = json.loads(subprocess.check_output([node, harness_mjs, json.dumps({flag: True})], env=env))
                self.assertEqual(rejected["result"]["status"], "ESCALATE")
                self.assertNotIn("build:r2", [c["opts"]["label"] for c in rejected["calls"]])
            for flag, phase in (("overwrite", "Verify"), ("noReport", "Build")):
                payload = json.dumps({"pass": True, flag: True})
                result = json.loads(subprocess.check_output([node, harness_mjs, payload], env=env))["result"]
                self.assertEqual((result["phase"], result["status"]), (phase, "ESCALATE"))
            previous = run["evidence"]["reviewed_snapshot"]
            for change in ({"answer": "Retire the old format."}, {"scope": "A different brief"}):
                payload = json.dumps({"pass": True, "priorSnapshot": previous, **change})
                stale = json.loads(subprocess.check_output([node, harness_mjs, payload], env=env))["result"]
                self.assertEqual((stale["phase"], stale["status"]), ("Verify", "ESCALATE"))
                self.assertNotIn("report", stale)
            for rounds in (1, 2):
                payload = json.dumps({"pass": True, "reverse": True, "maxRounds": rounds})
                replay = json.loads(subprocess.check_output([node, harness_mjs, payload], env=env))
                result = replay["result"]
                self.assertEqual(result["status"], "ESCALATE" if rounds == 1 else "PASS")
                self.assertNotIn("Retire the old format.", result["report"])
                last = replay["calls"][-1]
                self.assertEqual(last["opts"]["label"], f"verify:r{rounds}")
                self.assertIn("Other readers were not checked.", last["prompt"])
                if rounds == 2:
                    self.assertEqual(result["report"], "Keep both formats.")
                    self.assertIn(json.dumps(result["report"]), last["prompt"])
            changed = json.dumps({"pass": True, "scope": "Exercise the oldest reader"})
            other = json.loads(subprocess.check_output([node, harness_mjs, changed], env=env))["result"]
            for key in ("brief_sha256", "receipt_sha256"):
                self.assertNotEqual(run["evidence"][key], other["evidence"][key])
            (cp / "settings.json").unlink()
            fallback = routing()
            self.assertEqual([fallback[k] for k in ("builderModel", "builderEffort", "scoutModel", "scoutEffort")],
                             ["gpt-6.2-astra", "xhigh", "gpt-6.2-sol", "high"])
            preset = home / ".agent-os/core/models.default.json"
            preset.parent.mkdir(parents=True, exist_ok=True)
            preset.write_text('{"principalModel":"from-preset","effortLevel":"medium"}')
            self.assertEqual((routing()["principalModel"], routing()["principalEffort"]), ("from-preset", "medium"))
            env["AGENT_OS_PRINCIPAL_MODEL"] = "from-env"
            (cp / "settings.json").write_text('{"effortLevel":"high"}')
            self.assertEqual((routing()["principalModel"], routing()["principalEffort"]), ("from-env", "high"))
            override = routing(principalModel="from-args", principalEffort="low")
            self.assertEqual((override["principalModel"], override["principalEffort"]), ("from-args", "low"))

    def test_clean_child_env_strips_parent_session_vars(self) -> None:
        cleaned = spawn_worker.clean_child_env(
            {
                "PATH": "/usr/bin",
                "COPILOT_AGENT_SESSION_ID": "parent-456",
                "COPILOT_CUSTOM_INSTRUCTIONS_DIRS": "/tmp/a",
                "CLAUDECODE": "1",
                "HOME": "/home/user",
            }
        )
        self.assertIn("PATH", cleaned)
        self.assertIn("HOME", cleaned)
        self.assertNotIn("COPILOT_AGENT_SESSION_ID", cleaned)
        self.assertNotIn("COPILOT_CUSTOM_INSTRUCTIONS_DIRS", cleaned)
        self.assertNotIn("CLAUDECODE", cleaned)

    def test_workflow_js_syntax(self) -> None:
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")
        wf = WORKFLOW
        proc = subprocess.run([node, "--check", str(wf)], capture_output=True, text=True, check=False)
        self.assertEqual(proc.returncode, 0, proc.stderr)


class TestCockpitAndContinuationGate(unittest.TestCase):
    def test_cockpit_sessions_db_home_and_override(self) -> None:
        explicit = pathlib.Path("chosen.db")
        for home, flags, expected in (
            ("", [], pathlib.Path.home() / ".copilot/session-store.db"),
            ("~/alternate", [], pathlib.Path.home() / "alternate/session-store.db"),
            ("~/alternate", ["--sessions-db", str(explicit)], explicit),
        ):
            with mock.patch.dict(os.environ, {"COPILOT_HOME": home}), \
                 mock.patch.object(cockpit, "scan_workspace", return_value={}) as scan, redirect_stdout(StringIO()):
                self.assertEqual(cockpit.main(["--json", *flags]), 0)
                self.assertEqual(scan.call_args.kwargs["sessions_db"], expected)

    def test_cockpit_scans_and_renders_valid_html(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            proj = root / "demo-project"
            work = proj / ".work"
            work.mkdir(parents=True)
            (work / "brief.json").write_text(
                json.dumps({"mission_id": "demo-1", "outcome": "Ship API", "work_dir": str(proj), "acceptance_checks": ["pytest"]}),
                encoding="utf-8",
            )
            (work / "verdict.json").write_text(
                json.dumps({"mission_id": "demo-1", "round": 1, "status": "PASS", "checks_run": ["pytest"], "defects": []}),
                encoding="utf-8",
            )
            (proj / "SPINE.md").write_text("# Demo Spine\nLatest truth.\n", encoding="utf-8")
            (proj / "guide.html").write_text("<!doctype html><html><head><title>Guide</title></head><body>ok</body></html>", encoding="utf-8")

            data = cockpit.scan_workspace([root], sessions_db=None)
            self.assertEqual(len(data["missions"]), 1)
            self.assertEqual(len(data["spines"]), 1)
            self.assertEqual(len(data["deliverables"]), 1)

            out_html = root / "cockpit.html"
            out_html.write_text(cockpit.render_html_cockpit(data), encoding="utf-8")
            check = verify_html.verify_html(out_html)
            self.assertTrue(check["passed"], check["errors"])

    def test_continuation_gate_blocks_until_pass_and_halts_on_zero_delta(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            proj = pathlib.Path(td)
            work = proj / ".work"
            work.mkdir()
            flag = proj / "done.flag"
            gate = work / "mission-gate.json"
            check_cmd = f'{sys.executable} -c "import pathlib, sys; sys.exit(0 if pathlib.Path(r\'{flag}\').exists() else 1)"'
            gate.write_text(
                json.dumps({"enabled": True, "max_continues": 4, "continue_count": 0, "required_checks": [check_cmd]}),
                encoding="utf-8",
            )
            d1 = continuation_gate.evaluate_stop_gate(proj)
            self.assertIsNotNone(d1)
            self.assertEqual(d1["decision"], "block")

            d2 = continuation_gate.evaluate_stop_gate(proj)
            self.assertIsNone(d2)
            state2 = json.loads(gate.read_text(encoding="utf-8"))
            self.assertEqual(state2.get("halted_reason"), "zero_state_delta")

            gate.write_text(
                json.dumps({"enabled": True, "max_continues": 4, "continue_count": 0, "required_checks": [check_cmd]}),
                encoding="utf-8",
            )
            flag.write_text("ok", encoding="utf-8")
            d3 = continuation_gate.evaluate_stop_gate(proj)
            self.assertIsNone(d3)
            state3 = json.loads(gate.read_text(encoding="utf-8"))
            self.assertTrue(state3.get("completed"))

            gate.write_text(
                json.dumps({"enabled": True, "max_continues": 4, "continue_count": 0, "required_checks": ["exit 1"]}),
                encoding="utf-8",
            )
            (work / "NEED_HUMAN.md").write_text("Need API token", encoding="utf-8")
            self.assertIsNone(continuation_gate.evaluate_stop_gate(proj))


class TestPresetsAndInstructionSync(unittest.TestCase):
    def test_sparse_routing_fills_only_independent_controls_and_stays_custom(self):
        presets = set_models.discover_presets()
        _, balanced = set_models.load_preset("balanced", presets)
        agents = {"general-purpose": {"model": "gpt-6.2-astra", "effortLevel": "xhigh"},
                  "editorial-designer": {"effortLevel": "xhigh"}}
        with tempfile.TemporaryDirectory() as td:
            path = pathlib.Path(td) / "settings.json"
            path.write_text(json.dumps({"subagents": {"agents": agents, "maxDepth": 2},
                                        "toolSearch": False, "footer": {"showYolo": False}}))
            self.assertEqual(set_models.apply_preset(path, balanced), (True, []))
            self.assertEqual(json.loads(path.read_text()), {
                "subagents": {"agents": agents, "maxDepth": 2}, "toolSearch": False, "contextManagementTools": True,
                "footer": dict(showYolo=False, showModelEffort=True, showContextWindow=True, showSchedules=True)})
            self.assertEqual(set_models.apply_preset(path, balanced, adopt_legacy=True), (False, []))
            self.assertEqual(set_models.detect_status(path, presets)["active_preset"], "custom")

    def test_harness_defaults_fill_without_changing_explicit_controls_or_routing_identity(self):
        presets = set_models.discover_presets()
        _, balanced = set_models.load_preset("balanced", presets)
        footer = dict.fromkeys(("showModelEffort", "showContextWindow", "showYolo", "showSchedules"), True)
        with tempfile.TemporaryDirectory() as td:
            path = pathlib.Path(td) / "settings.json"
            for mode in ({}, {"sync_existing": True}, {"adopt_legacy": True}):
                old = (LEGACY / "default.json").read_bytes()
                if mode:
                    path.write_bytes(old)
                set_models.apply_preset(path, balanced, **mode)
                status = set_models.detect_status(path, presets)
                self.assertEqual(status["active_preset"], "balanced")
                self.assertEqual(status["harness_controls"], dict(toolSearch=True, contextManagementTools=True,
                                                                  footer=footer, maxDepth=1))
                data = json.loads(old) if mode else {}
                data.update(toolSearch=False, contextManagementTools=False, footer=dict.fromkeys(footer, False))
                data.setdefault("subagents", {})["maxDepth"] = 2
                path.write_text(json.dumps(data))
                set_models.apply_preset(path, balanced, **mode)
                self.assertEqual(set_models.detect_status(path, presets)["harness_controls"],
                                 dict(toolSearch=False, contextManagementTools=False,
                                      maxDepth=2, footer=dict.fromkeys(footer, False)))
                path.unlink()
            _, forward = set_models.load_preset("gemini-forward", presets)
            for key in ("toolSearch", "contextManagementTools"):
                forward.pop(key)
            forward["footer"] = {"showModelEffort": True}
            del forward["subagents"]["maxDepth"]
            path.write_text(json.dumps(forward))  # v2.3 is current routing, never a v2.2 adoption candidate.
            set_models.apply_preset(path, balanced, adopt_legacy=True)
            status = set_models.detect_status(path, presets)
            self.assertEqual(status["active_preset"], "gemini-forward")
            self.assertEqual(status["harness_controls"]["maxDepth"], 1)

            old = json.loads((LEGACY / "default.json").read_bytes())
            old.update(toolSearch=False, contextManagementTools=False)
            old["footer"].update(showYolo=False, showContextWindow=False, showSchedules=False)
            old["subagents"]["maxDepth"] = 2
            path.write_text(json.dumps(old))
            self.assertTrue(set_models.detect_status(path, presets)["is_legacy_default"])
            set_models.apply_preset(path, balanced, adopt_legacy=True)
            adopted = set_models.detect_status(path, presets)
            self.assertEqual(adopted["active_preset"], "balanced")
            self.assertEqual(adopted["harness_controls"], dict(toolSearch=False, contextManagementTools=False,
                                                              footer=old["footer"], maxDepth=2))

    def test_top_level_routing_and_bom_json_readers(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = pathlib.Path(td)
            preset = json.loads((REPO_ROOT / "core/models.default.json").read_text())
            preset["preset"] = "bom-test"
            preset["subagents"]["agents"]["deep-builder"]["model"] = "bom-builder"
            path = home / "models.default.json"
            path.write_text(json.dumps(preset), encoding="utf-8-sig")
            settings = home / "settings.json"
            presets = set_models.discover_presets([home])
            self.assertEqual(presets["bom-test"], path)
            self.assertEqual(set_models.load_preset(str(path), presets), ("bom-test", preset))
            with redirect_stdout(StringIO()) as listing:
                self.assertEqual(set_models.main(["--preset-dir", td, "--json", "list"]), 0)
            self.assertIn("bom-test", {p["preset"] for p in json.loads(listing.getvalue())})
            with mock.patch.object(spawn_worker, "CORE_DIR", home):
                self.assertEqual(spawn_worker.resolve_copilot_builder_defaults(copilot_home=home)[0], "bom-builder")
            settings.write_text(json.dumps({**preset, "effortLevel": "low", "contextTier": "default"}), encoding="utf-8-sig")
            # Check role reads from BOM settings, independently of the fallback recipe.
            self.assertEqual(spawn_worker.resolve_copilot_builder_defaults(copilot_home=home)[0], "bom-builder")
            set_models.apply_preset(settings, preset, sync_existing=False)
            filled = json.loads(settings.read_text(encoding="utf-8-sig"))
            self.assertEqual((filled["effortLevel"], filled["contextTier"]), ("low", "default"))
            st = set_models.detect_status(settings, presets)
            self.assertEqual(st["active_preset"], "custom")
            self.assertEqual(len(st["diffs_from_closest"]), 2)
            set_models.apply_preset(settings, preset, sync_existing=True)
            self.assertEqual(set_models.detect_status(settings, presets)["active_preset"], "bom-test")
            old = json.loads((LEGACY / "default.json").read_text())
            for field, value in (("effortLevel", "low"), ("contextTier", "default")):
                settings.write_text(json.dumps({**old, field: value}), encoding="utf-8-sig")
                st = set_models.detect_status(settings, presets)
                self.assertEqual(st["active_preset"], "custom")
                self.assertFalse(st["is_legacy_default"])

    def test_open_eof_fence_never_appends_instructions(self) -> None:
        snippet = REPO_ROOT / "core/copilot-instructions-snippet.md"
        with tempfile.TemporaryDirectory() as td:
            path = pathlib.Path(td) / "instructions.md"
            for fence in ("```", "~~~"):
                original = f"User notes\r\n{fence}md\r\nexample".encode()
                path.write_bytes(original)
                for _ in range(2):
                    action, reason = sync_instructions.sync_instructions(path, snippet)
                    self.assertEqual(action, "skipped")
                    self.assertIn("Unclosed Markdown fence", reason)
                    self.assertEqual(path.read_bytes(), original)
                path.write_bytes(original + f"\r\n{fence}\r\n".encode())
                self.assertEqual(sync_instructions.sync_instructions(path, snippet)[0], "updated")
                self.assertEqual(sync_instructions.sync_instructions(path, snippet)[0], "unchanged")

    def test_canonical_presets_and_input_only_alias(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = pathlib.Path(td)
            extra = home / ".agent-os/core"
            extra.mkdir(parents=True)
            shutil.copyfile(LEGACY / "split-eng.json", extra / "models.split-eng.json")
            mirror = json.loads((LEGACY / "default.json").read_text())
            mirror["preset"] = "stale-root"
            (extra.parent / "models.default.json").write_text(json.dumps(mirror))
            with mock.patch.object(pathlib.Path, "home", return_value=home):
                presets = set_models.discover_presets()
                self.assertEqual(set(presets), {"default", "balanced", "gemini-forward"})
                default = json.loads(presets["default"].read_text())
                del default["preset"]
                (extra / "models.default.json").write_text(json.dumps(default))
                local = set_models.discover_presets([extra])
                self.assertEqual(set_models.load_preset("default", local)[0], "balanced")
                self.assertEqual(local["balanced"], extra / "models.default.json")

            env = dict(os.environ, HOME=td, USERPROFILE=td, COPILOT_HOME=str(home / "env"))
            command = [sys.executable, BIN_DIR / "set_models.py", "--target-home", home / "target",
                       "--copilot-home", home / "redirect"]
            list_text = subprocess.check_output([*command, "list"], env=env, text=True)
            self.assertNotIn("split-eng", list_text)
            for label in ("balanced (default)", "gemini-forward", "editorial-designer:"):
                self.assertIn(label, list_text)
            for alias in ("split-eng", str(home / "missing/models.split-eng.json")):
                proc = subprocess.run([*command, "--json", "apply", alias], env=env, capture_output=True, text=True, check=True)
                self.assertEqual(json.loads(proc.stdout)["preset"], "balanced")
                self.assertIn("balanced", proc.stderr)
            self.assertFalse((home / "env").exists())
            self.assertFalse((home / "target").exists())
            for name in ("balanced", "gemini-forward"):
                subprocess.check_output([*command, "apply", name], env=env)
                status = json.loads(subprocess.check_output([*command, "--json", "status"], env=env))
                self.assertEqual(pathlib.Path(status["settings_path"]), home / "redirect/settings.json")
                self.assertEqual(status["active_preset"], name)
                self.assertFalse(status["is_legacy_default"])
                self.assertNotIn("split-eng", json.dumps(status))
                self.assertEqual(len(status["roles"]), 6)
                # All routing fields match the old release except the intentional changes.
                old = "split-eng" if name == "balanced" else "default"
                expected = json.loads((LEGACY / f"{old}.json").read_text())
                for role in ("general-purpose", "editorial-designer"):
                    expected["subagents"]["agents"][role].update(model="gemini-4-neon", effortLevel="high")
                for role in ("explore", "general-purpose", "task"):
                    del expected["subagents"]["agents"][role]
                actual = json.loads(presets[name].read_text())
                expected["subagents"]["maxDepth"] = 1
                expected["footer"].update(showYolo=True, showContextWindow=True, showSchedules=True)
                self.assertEqual(actual["subagents"], expected["subagents"])
                for key in ("toolSearch", "contextManagementTools"):
                    self.assertIs(actual[key], True)
                for key in ("effortLevel", "contextTier", "footer"):
                    self.assertEqual(actual[key], expected[key])
                for role, cfg in expected["subagents"]["agents"].items():
                    self.assertEqual(status["roles"][role], {k: cfg[k] for k in set_models.ROUTING_FIELDS})
            subprocess.check_output([*command[:4], "apply", "balanced"], env=env)
            self.assertTrue((home / "target/.copilot/settings.json").is_file())
            self.assertFalse((home / "env").exists())

    def test_legacy_is_exact_and_distinct_from_custom(self) -> None:
        presets = set_models.discover_presets([REPO_ROOT / "core"])
        with tempfile.TemporaryDirectory() as td:
            path = pathlib.Path(td) / "settings.json"
            for fixture, label in (("default", "gemini-forward"), ("split-eng", "split-eng")):
                old = json.loads((LEGACY / f"{fixture}.json").read_text())
                path.write_bytes(json.dumps(old).encode())
                self.assertFalse(set_models.apply_preset(path, json.loads(presets["balanced"].read_text()))[0])
                status = set_models.detect_status(path, presets)
                self.assertEqual(status["active_preset"], f"legacy (v2.2 {label})")
                self.assertTrue(status["is_legacy_default"])
                for section, key, edit in (("rubber-duck", "autoInvoke", False), ("task", "effortLevel", "low"),
                                           ("general-purpose", "contextTier", "inherit"), ("explore", "extra", True)):
                    data = json.loads(json.dumps(old))
                    data["subagents"]["agents"][section][key] = edit
                    path.write_text(json.dumps(data))
                    st = set_models.detect_status(path, presets)
                    self.assertEqual(st["active_preset"], "custom")
                    self.assertFalse(st["is_legacy_default"])
                old["subagents"]["maxConcurrency"] = 2
                path.write_text(json.dumps(old))
                self.assertFalse(set_models.detect_status(path, presets)["is_legacy_default"])

    def test_set_models_preserves_inherit_custom_and_skips_redundant_backups(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = pathlib.Path(td)
            cp = home / ".copilot"
            cp.mkdir()
            settings_path = cp / "settings.json"
            settings_path.write_text(
                json.dumps(
                    {
                        "subagents": {
                            "agents": {
                                "deep-builder": {"model": "inherit", "effortLevel": "high", "customFlag": True},
                                "rubber-duck": {"model": "gpt-6.2-astra", "autoInvoke": False},
                            }
                        }
                    }
                ),
                encoding="utf-8",
            )
            presets = set_models.discover_presets([REPO_ROOT / "core"])
            _, default_preset = set_models.load_preset("balanced", presets)

            # Ordinary install (--fill-missing) preserves explicit 'inherit', customFlag, and autoInvoke=False
            wrote1, _ = set_models.apply_preset(settings_path, default_preset, sync_existing=False)
            self.assertTrue(wrote1)
            d1 = json.loads(settings_path.read_text(encoding="utf-8"))
            self.assertEqual(d1["subagents"]["agents"]["deep-builder"]["model"], "inherit")
            self.assertTrue(d1["subagents"]["agents"]["deep-builder"]["customFlag"])
            self.assertFalse(d1["subagents"]["agents"]["rubber-duck"]["autoInvoke"])
            self.assertEqual(d1["subagents"]["agents"]["clean-verifier"]["model"], "gpt-6.2-astra")

            # Second identical fill-missing run writes NOTHING and creates zero extra backup files
            baks_before = list(cp.glob("settings.json.bak.*"))
            wrote2, _ = set_models.apply_preset(settings_path, default_preset, sync_existing=False)
            self.assertFalse(wrote2)
            self.assertEqual(len(list(cp.glob("settings.json.bak.*"))), len(baks_before))

            # Explicit apply updates routing without resetting unrelated role preferences.
            wrote3, _ = set_models.apply_preset(settings_path, default_preset, sync_existing=True)
            self.assertTrue(wrote3)
            d3 = json.loads(settings_path.read_text(encoding="utf-8"))
            self.assertEqual(d3["subagents"]["agents"]["deep-builder"]["model"], "gpt-6.2-astra")
            self.assertTrue(d3["subagents"]["agents"]["deep-builder"]["customFlag"])
            self.assertFalse(d3["subagents"]["agents"]["rubber-duck"]["autoInvoke"])

            st = set_models.detect_status(settings_path, presets)
            self.assertEqual(st["active_preset"], "balanced")

            # Manual /subagents edit flips status cleanly to custom
            d3["subagents"]["agents"]["deep-builder"]["model"] = "gemini-4-neon"
            settings_path.write_text(json.dumps(d3, indent=2) + "\n", encoding="utf-8")
            st2 = set_models.detect_status(settings_path, presets)
            self.assertEqual(st2["active_preset"], "custom")
            self.assertTrue(any("deep-builder.model" in x for x in st2["diffs_from_closest"]))

    def test_sync_instructions_migrations_and_safety_boundaries(self) -> None:
        snippet = REPO_ROOT / "core" / "copilot-instructions-snippet.md"
        with tempfile.TemporaryDirectory() as td:
            d = pathlib.Path(td)
            # 1. Exact v2.1 legacy body + trailing user section -> migrates ONLY legacy lines, preserves trailing section
            legacy_v21 = (
                "# Dual-Plane Orchestration & Autonomous Continuation\n\n"
                "- **Role separation:** In interactive sessions (`#1` Principal), protect context clarity for framing, leverage discovery, synthesis, plain-language communication, and final acceptance.\n"
                "- **Scout before framing:** For unfamiliar repos, cross-team dependencies, or open-ended work, dispatch read-only `source-scout` first so plans rest on verified code, docs, prior work, and available tools/MCPs.\n"
                "- **Delegate heavy execution (`#2`):** Offload multi-file implementation, debugging, build/test loops, and heavy log/query sweeps to `deep-builder` (`task` subagent). Keep writes single-threaded per repository or deliverable.\n"
                "- **Verify raw artifacts (`#0` + `#3`):** Run deterministic verifiers (`~/.agent-os/core/verifiers/verify_html.py`, `verify_pr_scope.py`, project tests) first. For consequential PRs, reports, or designs, invoke zero-history `clean-verifier` against the actual diff or rendered artifact rather than grading a summary.\n"
                "- **Escalation tiers:** Default to native subagents (`task`); use the `dual-plane-mission` Dynamic Workflow for multi-stage resumable build-verify pipelines; use `~/.agent-os/core/bin/spawn_worker.py` with `.work/{brief,receipt,verdict}.json` only when separate worktrees or detached runs are required.\n"
                "- **Do not stop early; do not spin:** Once a multi-step plan is authorized, execute continuously through every ready milestone without pausing for \"Continue\" nudges. Stop only when a genuine human decision, missing access, or zero-delta blocker occurs. For external waiting (CI, PRs, remote jobs), prefer zero-token `watch_delta.py` over blind recurring scheduled prompts.\n"
            )
            f1 = d / "ci1.md"
            f1.write_text("# My Prefs\n\n" + legacy_v21 + "\n## My Private Rules\nKeep me!\n", encoding="utf-8")
            act1, _ = sync_instructions.sync_instructions(f1, snippet)
            self.assertEqual(act1, "migrated")
            out1 = f1.read_text(encoding="utf-8")
            self.assertIn(sync_instructions.START_MARKER, out1)
            self.assertIn("## My Private Rules\nKeep me!", out1)
            # Re-run is idempotent
            act1b, _ = sync_instructions.sync_instructions(f1, snippet)
            self.assertEqual(act1b, "unchanged")

            # 2. Hand-edited legacy section -> left BYTE-FOR-BYTE untouched!
            f2 = d / "ci2.md"
            hand_edited = "# Dual-Plane Orchestration & Autonomous Continuation\n\n- My custom hand-edited rule.\n"
            f2.write_text(hand_edited, encoding="utf-8")
            act2, _ = sync_instructions.sync_instructions(f2, snippet)
            self.assertEqual(act2, "skipped")
            self.assertEqual(f2.read_text(encoding="utf-8"), hand_edited)

            # 3. Unmatched/duplicate markers -> left BYTE-FOR-BYTE untouched!
            f3 = d / "ci3.md"
            broken_markers = f"# Notes\n{sync_instructions.START_MARKER}\nno end\n"
            f3.write_text(broken_markers, encoding="utf-8")
            act3, _ = sync_instructions.sync_instructions(f3, snippet)
            self.assertEqual(act3, "skipped")
            self.assertEqual(f3.read_text(encoding="utf-8"), broken_markers)

            # 4. Markers inside fenced code block are ignored -> appends real managed block safely
            f4 = d / "ci4.md"
            f4.write_text(f"# Docs\n```md\n{sync_instructions.START_MARKER}\nexample\n```\n", encoding="utf-8")
            act4, _ = sync_instructions.sync_instructions(f4, snippet)
            self.assertEqual(act4, "updated")
            self.assertEqual(f4.read_text(encoding="utf-8").count(sync_instructions.END_MARKER), 1)

            # A v2.2.1 marker pair is authoritative; keep surrounding CRLF and missing final newline.
            f5 = d / "managed.md"
            f5.write_bytes(f"prefs\r\n{sync_instructions.START_MARKER}\r\nold\r\n{sync_instructions.END_MARKER}\r\ntail".encode())
            self.assertEqual(sync_instructions.sync_instructions(f5, snippet)[0], "updated")
            actual = f5.read_bytes()
            self.assertTrue(actual.startswith(b"prefs\r\n") and actual.endswith(b"\r\ntail"))
            self.assertNotIn(b"\n", actual.replace(b"\r\n", b""))
            self.assertEqual(sync_instructions.sync_instructions(f5, snippet)[0], "unchanged")
            prefix = b"\xef\xbb\xbfpreferences\n\n"
            suffix = b"next\nlast\r\n"
            previous = f"{sync_instructions.START_MARKER}\r\nold\r\n{sync_instructions.END_MARKER}\r\n".encode()
            f5.write_bytes(prefix + previous + suffix)
            self.assertEqual(sync_instructions.sync_instructions(f5, snippet)[0], "updated")
            self.assertTrue(f5.read_bytes().startswith(prefix) and f5.read_bytes().endswith(suffix))


class TestCleanInstall(unittest.TestCase):
    def test_documented_install_and_update_stop_before_stale_installer(self):
        guide = (REPO_ROOT / "START-HERE.html").read_text(encoding="utf-8")
        shells = [("i-linux", [bash_for_tests(), "-c"],
                   'git() { "$TEST_PY" "$GIT_STUB" "$@"; }; python3() { "$TEST_PY" "$@"; }')]
        if os.name == "nt":
            shells.extend(("i-win", [host, "-NoProfile", "-Command"],
                           'function git { & $env:TEST_PY $env:GIT_STUB @args }; function python { & $env:TEST_PY @args }')
                          for host in filter(None, [shutil.which("powershell"), shutil.which("pwsh")]))
        with tempfile.TemporaryDirectory() as td:
            home = pathlib.Path(td) / "test home"
            checkout = home / "dual-plane-agent-os"
            checkout.mkdir(parents=True)
            (checkout / "install.py").write_text("import sys\nassert sys.argv[1:] == ['--adopt-legacy']\nprint('INSTALLED')\n")
            stub = home / "git_stub.py"
            stub.write_text("""import os, sys
from pathlib import Path
args = sys.argv[1:]
repo = Path(__file__).parent / 'dual-plane-agent-os'
if args[0] == 'clone':
    assert args[1].endswith('/dual-plane-agent-os.git') and Path(args[2]) == repo
    action = 'clone'
else:
    assert args[0] == '-C' and Path(args[1]) == repo
    action = args[2]
    assert args[2:] in (['status', '--porcelain', '--untracked-files=all'], ['pull', '--ff-only'])
print('CALLED:' + action, file=sys.stderr)
if action == 'status' and os.environ['SCENARIO'] == 'dirty':
    print('?? local file')
sys.exit(1 if action == os.environ['SCENARIO'] else 0)
""")
            env = dict(os.environ, HOME=str(home), USERPROFILE=str(home), GIT_STUB=stub.as_posix(),
                       TEST_PY=pathlib.Path(sys.executable).as_posix(), GIT_ALLOW_PROTOCOL="")
            for panel, cmd, setup in shells:
                body = guide.split(f'id="{panel}">', 1)[1].split("</div>", 1)[0]
                fresh, update = map(unescape, re.findall(r"<pre><code>(.*?)</code></pre>", body, re.S))
                for block, scenario, calls, success in (
                    (fresh, "ok", ["clone"], True), (fresh, "clone", ["clone"], False),
                    (update, "dirty", ["status"], False), (update, "status", ["status"], False),
                    (update, "pull", ["status", "pull"], False), (update, "ok", ["status", "pull"], True),
                ):
                    with self.subTest(shell=cmd[0], scenario=scenario, calls=calls):
                        proc = subprocess.run([*cmd, setup + "\n" + block], cwd=home, env={**env, "SCENARIO": scenario},
                                              text=True, capture_output=True)
                        self.assertEqual(re.findall(r"^CALLED:(\w+)", proc.stderr, re.M), calls, proc.stderr)
                        self.assertEqual(proc.stdout.splitlines(), ["INSTALLED"] if success else [], proc.stderr)
                        self.assertEqual(proc.returncode == 0, success, proc.stderr)

    def test_editorial_contract_and_clean_handoff(self):
        core = REPO_ROOT / "core"
        # Never put private vocabulary in the portable test. Pack names are known
        # locally; a release caller can also supply site-specific terms.
        packs = REPO_ROOT / "packs"
        private_terms = {p.name.casefold() for p in [*packs.iterdir(), *packs.glob("*/skills/*")] if p.is_dir()}
        private_terms.update(os.environ.get("AGENT_OS_PRIVATE_TERMS", "").casefold().split())
        for path in [core / "AGENTS.md", core / "copilot-instructions-snippet.md",
                     *core.glob("agents/*.md"), *core.glob("skills/*/*.md")]:
            text = path.read_text(encoding="utf-8").casefold()
            self.assertFalse(any(term in text for term in private_terms), path)
        for path in ("AGENTS.md", "agents/editorial-designer.agent.md"):
            text = (core / path).read_text(encoding="utf-8").lower()
            for term in ("clean-context", "reader", "intended action", "required facts",
                         "authorized commitments", "reader-action filter", "never invent commitments"):
                self.assertIn(term, text, path)
        agent = (core / "agents/editorial-designer.agent.md").read_text(encoding="utf-8")
        for term in ("rejected draft", "Omit the debugging transcript", "2–4 line pings"):
            self.assertIn(term, agent)
        review = (core / "skills/human-grade-engineering/editorial-review.md").read_text(encoding="utf-8")
        for term in ("Reader-action filter", "No invented commitments", "PR description or logs",
                     "ownership questions to the owner", "AI draft -> human sent + why"):
            self.assertIn(term, review)
        for text in (agent, review):
            for term in ("~/.agent-os/voice.md", "on demand", "never require or auto-create"):
                self.assertIn(term, text)
        self.assertIn("State each point once", review)
        self.assertIn("State each fact once", agent)
        for text in (review, agent):
            self.assertIn("Match taste", text)
        fact_pass = review.split("**Fact pass:**", 1)[1].split("**Editorial pass:**", 1)[0]
        for text in (fact_pass, agent):
            self.assertIn("official product/architecture names", text)
            self.assertIn("cross-check every prose number against its table", text)

    def test_contract_retains_escalation_and_surface_claim_is_qualified(self):
        snippet = (REPO_ROOT / "core/copilot-instructions-snippet.md").read_text(encoding="utf-8")
        self.assertIn("~/.agent-os/core/AGENTS.md", snippet)
        self.assertNotIn("Pass 2", snippet)
        for path in ("core/AGENTS.md",):
            contract = (REPO_ROOT / path).read_text(encoding="utf-8")
            self.assertEqual(contract.count("Pass 2"), 1)
            for wording in ("Pass 1 audits material defects; Pass 2 is final closure of named defects and new High "
                            "regressions only; escalate unresolved disagreements to the human.",
                            "Checkpoint verified Principal milestones in `SPINE.md`; reserve `.work/receipt.json` strictly for `#2` builder receipts.",
                            "5-second handoff",
                            "chief -i 'Read <abs-path>", "session_artifacts", "one question, one stop condition"):
                self.assertIn(wording, contract, path)
        scout = (REPO_ROOT / "core/agents/source-scout.agent.md").read_text(encoding="utf-8")
        self.assertIn("counterexample", scout)
        for path in ("README.md", "START-HERE.html"):
            doc = (REPO_ROOT / path).read_text(encoding="utf-8")
            self.assertIn("defers unused MCP tool schemas on responses-surface models (substantially lowering "
                          "Turn-0 tool-definition tokens), while chat-surface models cleanly fall back without losing tools", doc)
            self.assertNotIn("80%", doc)

    def test_clear_requires_a_fresh_session_instruction(self):
        for name in ("README.md", "START-HERE.html", "core/AGENTS.md"):
            with self.subTest(name=name):
                doc = (REPO_ROOT / name).read_text(encoding="utf-8").replace("`", "")
                doc = re.sub(r"</?code>", "", doc)
                mentions = re.findall(r"/clear[^.;]*", doc)
                self.assertTrue(mentions)
                for mention in mentions:
                    self.assertIn("ask the fresh session to read the handoff path", mention)
                if name in ("README.md", "START-HERE.html"):
                    self.assertIn("main-agent totals for tool starts and dispatch attempts", doc)

    def native_install(self, home, *flags, redirect=None, models=None, shell=None):
        # Never use the caller's profile, settings or shell startup files.
        cp = redirect or home / ".copilot"
        env = dict(os.environ, HOME=str(home), USERPROFILE=str(home), COPILOT_HOME=str(cp),
                   AGENT_OS_PYTHON=sys.executable)
        if os.name == "nt":
            shell = shell or shutil.which("pwsh") or shutil.which("powershell")
            ps_flags = {"--with-optional": "-WithOptional", "--prune-optional": "-PruneOptional",
                        "--sync-models": "-SyncModels", "--no-hooks": "-NoHooks", "--prune-hooks": "-PruneHooks"}
            cmd = [shell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", REPO_ROOT / "install.ps1",
                   "-TargetHome", home, "-PythonExe", sys.executable, "-SkipProfile", *(ps_flags[f] for f in flags)]
        else:
            cmd = ["bash", REPO_ROOT / "install.sh", "--target-home", home, "--skip-profile", *flags]
        if models is not None:
            cmd.extend(["-Models" if os.name == "nt" else "--models", models])
        result = subprocess.run(cmd, cwd=home, env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result.stdout

    @staticmethod
    def addons(home, cp):
        core = home / ".agent-os/core"
        return {
            cp / "extensions/dual-plane-mission/extension.mjs": OPTIONAL / "workflows/dual-plane-mission/extension.mjs",
            **{core / name: OPTIONAL / name for name in (
                "bin/cockpit.py", "bin/spawn_worker.py", "hooks/continuation_gate.py", "hooks/hooks.example.json")},
        }

    def test_hook_registration_round_trip_and_exact_ownership(self):
        with tempfile.TemporaryDirectory() as td:
            home = pathlib.Path(td) / "operator's home"
            cp = home / "redirected copilot"
            home.mkdir()
            path = cp / "hooks/agent-os.json"
            self.native_install(home, "--no-hooks", redirect=cp)
            self.assertFalse(path.exists())
            self.assertTrue((home / ".agent-os/core/hooks/guardrails.py").is_file())
            self.native_install(home, redirect=cp)
            self.assertFalse((home / ".copilot").exists())
            original = path.read_bytes()
            manifest = json.loads(original)
            self.assertEqual(set(manifest), {"version", "hooks"})
            self.assertEqual(manifest["version"], 1)
            events = {"preCompact": ("pre-compact", None), "userPromptSubmitted": ("user-prompt", None),
                      "preToolUse": ("pre-tool", "manage_schedule|sql"), "postToolUse": ("post-tool", "edit|apply_patch|task|sql")}
            self.assertEqual(set(manifest["hooks"]), set(events))
            for name, (action, matcher) in events.items():
                entry, = manifest["hooks"][name]
                self.assertEqual((entry["type"], entry["timeoutSec"], entry.get("matcher")), ("command", 5, matcher))
                self.assertEqual(shlex.split(entry["bash"]), [pathlib.Path(sys.executable).absolute().as_posix(), "-B",
                                 (home / ".agent-os/core/hooks/guardrails.py").resolve().as_posix(), action])
            tool, = manifest["hooks"]["preToolUse"]
            env = dict(os.environ, HOME=str(home), USERPROFILE=str(home), COPILOT_HOME=str(cp))
            payload = json.dumps(dict(toolName="manage_schedule", toolArgs='{"action":"create","interval":"5m"}'))
            commands = [[bash_for_tests(), "-c", tool["bash"]]]
            if os.name == "nt":
                commands += [[shell, "-NoProfile", "-Command", tool["powershell"]]
                             for shell in filter(None, [shutil.which("powershell"), shutil.which("pwsh")])]
            for cmd in commands:
                proc = subprocess.run(cmd, input=payload, env=env, text=True, capture_output=True)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertEqual(json.loads(proc.stdout)["permissionDecision"], "ask", cmd[0])

            self.assertIn("--prune-hooks", self.native_install(home, "--no-hooks", redirect=cp))
            self.assertEqual(original, path.read_bytes())
            manifest["hooks"]["preToolUse"][0]["timeoutSec"] = 4  # Still points at guardrails.py; no longer ours.
            edited = json.dumps(manifest).encode()
            path.write_bytes(edited)
            for flags in ([], ["--prune-hooks"]):
                self.native_install(home, *flags, redirect=cp)
                self.assertEqual(edited, path.read_bytes())
            path.write_bytes(original)
            self.native_install(home, "--prune-hooks", redirect=cp)
            self.assertFalse(path.exists())
            path.write_bytes(original)  # Identical user-authored file, but no install receipt.
            self.native_install(home, "--prune-hooks", redirect=cp)
            self.assertEqual(path.read_bytes(), original)

    def test_preinstall_classification_gates_legacy_adoption(self) -> None:
        sparse = {"subagents": {"agents": {
            "general-purpose": {"model": "gpt-6.2-astra", "effortLevel": "xhigh"},
            "editorial-designer": {"effortLevel": "xhigh"},
        }}}
        legacy = json.loads((LEGACY / "split-eng.json").read_text())
        legacy_with_inherit = copy.deepcopy(legacy)
        legacy_with_inherit["subagents"]["agents"]["deep-builder"]["model"] = "inherit"
        for label, initial, should_adopt in (
            ("sparse-custom", sparse, False),
            ("legacy-untouched", legacy, True),
            ("legacy-with-inherit", legacy_with_inherit, False),
        ):
            with self.subTest(case=label), tempfile.TemporaryDirectory() as td:
                home = pathlib.Path(td)
                cp = home / ".copilot"
                cp.mkdir()
                settings = cp / "settings.json"
                settings.write_text(json.dumps(initial))
                read = [sys.executable, BIN_DIR / "set_models.py", "--target-home", home, "--json", "status"]
                before = json.loads(subprocess.check_output(read))
                self.assertEqual(before["is_legacy_default"], should_adopt)
                cmd = [sys.executable, REPO_ROOT / "install.py", "--target-home", td, "--adopt-legacy", "--skip-tests"]
                subprocess.run(cmd, check=True, capture_output=True)
                after = json.loads(subprocess.check_output(read))
                self.assertEqual(after["active_preset"], "balanced" if should_adopt else "custom")
                if label == "sparse-custom":
                    self.assertEqual(json.loads(settings.read_text())["subagents"]["agents"], sparse["subagents"]["agents"])
                    self.assertEqual(after["harness_controls"], dict(toolSearch=True, contextManagementTools=True, maxDepth=1,
                                     footer=dict.fromkeys(("showModelEffort", "showContextWindow", "showYolo", "showSchedules"), True)))
                elif label == "legacy-with-inherit":
                    self.assertEqual(json.loads(settings.read_text())["subagents"]["agents"]["deep-builder"]["model"], "inherit")
        for filename in ("README.md", "START-HERE.html"):
            doc = (REPO_ROOT / filename).read_text(encoding="utf-8")
            self.assertIn("python install.py --adopt-legacy", doc)

    def test_incomplete_payload_fails_before_any_target_mutation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td).resolve()
            script = root / "scripts/install_payload.py"
            script.parent.mkdir()
            shutil.copyfile(REPO_ROOT / "scripts" / script.name, script)
            home = root / "dest"
            app = home / ".agent-os"
            cp = home / "redirect"
            cockpit_path = app / "core/bin/cockpit.py"
            cockpit_path.parent.mkdir(parents=True)
            cockpit_path.write_bytes(b"old optional")
            shutil.copyfile(LEGACY / "default.json", app / "models.default.json")

            def tree():
                return {p.relative_to(home): p.read_bytes() if p.is_file() else None for p in home.rglob("*")}

            before = tree()
            def reject(flags, missing):
                proc = subprocess.run([sys.executable, script, "--target-home", home, "--copilot-home", cp, *flags],
                                      text=True, capture_output=True)
                self.assertNotEqual(proc.returncode, 0)
                self.assertNotIn("[ok]", proc.stdout)
                for src in missing:
                    self.assertIn(str(src), proc.stderr)
                self.assertEqual(tree(), before)

            all_core = [root / p.relative_to(REPO_ROOT) for p in (REPO_ROOT / "core").rglob("*")
                        if p.is_file() and "__pycache__" not in p.parts]
            reject(["--prune-optional"], all_core)
            shutil.copytree(REPO_ROOT / "core", root / "core")
            reject(["--with-optional"], [root / p.relative_to(REPO_ROOT) for p in self.addons(home, cp).values()])
            reject([], [root / "optional/bin/cockpit.py"])  # ordinary refresh of an installed add-on

    @unittest.skipUnless(os.name == "nt", "Windows installer hosts")
    def test_apostrophe_in_installed_profile_on_both_powershell_hosts(self):
        for shell in filter(None, [shutil.which("powershell"), shutil.which("pwsh")]):
            with self.subTest(shell=shell), tempfile.TemporaryDirectory() as td:
                home = pathlib.Path(td) / "O'Brien"
                home.mkdir()
                env = dict(os.environ, HOME=str(home), USERPROFILE=str(home), COPILOT_HOME=str(home / ".copilot"),
                           INSTALL=str(REPO_ROOT / "install.ps1"), AGENT_OS_PYTHON=sys.executable)
                # Windows known folders can ignore USERPROFILE. Redirect only the secondary profile root too.
                script = r"""
$ErrorActionPreference = 'Stop'
$PROFILE = "$env:USERPROFILE\test-profile.ps1"
function Join-Path($Path, $ChildPath) {
  if ($Path -eq [Environment]::GetFolderPath('MyDocuments')) { $Path = "$env:USERPROFILE\Documents" }
  & (Get-Command Join-Path -CommandType Cmdlet) -Path $Path -ChildPath $ChildPath
}
& $env:INSTALL -TargetHome $env:USERPROFILE | Out-Null
. $PROFILE
(Get-Command eng -CommandType Function).Name
"""
                proc = subprocess.run([shell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script],
                                      env=env, text=True, capture_output=True)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertIn("O''Brien", (home / "test-profile.ps1").read_text(encoding="utf-8-sig"))
                self.assertEqual(proc.stdout.strip(), "eng")

    @unittest.skipUnless(os.name == "nt", "Windows installer hosts")
    def test_tilde_copilot_home_on_both_powershell_hosts(self) -> None:
        for shell in filter(None, [shutil.which("powershell"), shutil.which("pwsh")]):
            with self.subTest(shell=shell), tempfile.TemporaryDirectory() as td:
                home = pathlib.Path(td)
                self.native_install(home, redirect="~/alt", shell=shell)
                alt = home / "alt"
                for rel in ("agents/deep-builder.agent.md", "skills/human-grade-engineering/SKILL.md",
                            "copilot-instructions.md", "settings.json"):
                    self.assertTrue((alt / rel).is_file(), rel)
                self.assertFalse((home / "~").exists() or (home / ".copilot").exists())

    def test_retired_preset_can_be_installer_input(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = pathlib.Path(td)
            mirror = home / ".agent-os/models.default.json"
            mirror.parent.mkdir()
            shutil.copyfile(LEGACY / "default.json", mirror)
            self.native_install(home, "--sync-models", models="~/.agent-os/models.default.json")
            self.assertFalse(mirror.exists())
            st = set_models.detect_status(home / ".copilot/settings.json", set_models.discover_presets())
            self.assertEqual(st["active_preset"], "legacy (v2.2 gemini-forward)")

    def test_core_install_with_redirect_opt_in_and_prune(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = pathlib.Path(td)
            cp = home / "redirected copilot"
            (home / ".claude").mkdir()
            self.native_install(home, redirect=cp)
            core = home / ".agent-os/core"
            addons = self.addons(home, cp)
            self.assertFalse(any(f.exists() for f in addons))
            self.assertFalse((core.parent / "models.default.json").exists())
            self.assertFalse((home / ".copilot").exists())
            for dest in (cp, home / ".claude"):
                self.assertEqual(len(list((dest / "agents").glob("*.agent.md"))), 4)
            for target in ("settings.json", "copilot-instructions.md", "skills/human-grade-engineering/SKILL.md"):
                self.assertTrue((cp / target).is_file(), target)
            self.assertTrue((cp / "copilot-instructions.md").read_text(encoding="utf-8").startswith(sync_instructions.START_MARKER))
            self.assertEqual(set_models.detect_status(cp / "settings.json", set_models.discover_presets([core]))["active_preset"], "balanced")
            for pattern in ("verifiers/*.py", "contracts/*.json", "launchers/*", "bin/*.py", "hooks/*.py", "models.*.json",
                            "AGENTS.md", "copilot-instructions-snippet.md"):
                for src in (REPO_ROOT / "core").glob(pattern):
                    self.assertEqual((core / src.relative_to(REPO_ROOT / "core")).read_bytes(), src.read_bytes())

            self.native_install(home, "--with-optional", redirect=cp)
            for target, src in addons.items():
                self.assertEqual(target.read_bytes(), src.read_bytes())
            # Confirm the installed worker can import its verifier without the checkout on sys.path.
            proc = subprocess.run([sys.executable, "-I", core / "bin/spawn_worker.py", "--help"], capture_output=True)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            output = self.native_install(home, "--with-optional", "--prune-optional", redirect=cp)
            for path in addons:
                self.assertFalse(path.exists())
                self.assertIn(f"[pruned] {path}", output)
            self.assertFalse((cp / "extensions/dual-plane-mission").exists())
            self.assertTrue((core / "bin/set_models.py").is_file())

    def test_v221_upgrade_then_explicit_adoption(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = pathlib.Path(td)
            core, cp = home / ".agent-os/core", home / ".copilot"
            addons = self.addons(home, cp)
            existing = [cp / "extensions/dual-plane-mission/extension.mjs", core / "bin/cockpit.py",
                        core / "hooks/continuation_gate.py"]
            for target in existing:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(b"old optional")
            mirror, retired = core.parent / "models.default.json", core / "models.split-eng.json"
            shutil.copyfile(LEGACY / "default.json", mirror)
            shutil.copyfile(LEGACY / "split-eng.json", retired)
            for name in ("AGENTS.md", "copilot-instructions-snippet.md"):
                (core.parent / name).write_bytes(b"old installed instructions")
            settings = cp / "settings.json"
            recipe = json.loads(mirror.read_text())
            data = {k: recipe[k] for k in ("effortLevel", "contextTier", "footer", "subagents")}
            data.update(experimental=True, showReasoning=True, theme="light")
            original = json.dumps(data).encode()
            settings.write_bytes(original)
            instructions = cp / "copilot-instructions.md"
            instructions.write_bytes(b"user prefix\n" + (LEGACY / "instructions.md").read_bytes() + b"\nuser suffix\n")
            self.native_install(home)
            for name in ("AGENTS.md", "copilot-instructions-snippet.md"):
                self.assertEqual((core.parent / name).read_bytes(), (REPO_ROOT / "core" / name).read_bytes())
            self.assertFalse(mirror.exists() or retired.exists())
            self.assertEqual(settings.read_bytes(), original)
            self.assertEqual(list(cp.glob("settings.json.bak.*")), [])
            for target, src in addons.items():
                if target in existing:
                    self.assertEqual(target.read_bytes(), src.read_bytes())
                else:
                    self.assertFalse(target.exists(), target)
            new = instructions.read_text(encoding="utf-8")
            self.assertTrue(new.startswith("user prefix\n") and new.endswith("\nuser suffix\n"))
            self.assertIn(sync_instructions.START_MARKER, new)
            self.assertIn((REPO_ROOT / "core/copilot-instructions-snippet.md").read_text(encoding="utf-8").strip(), new)

            cmd = [sys.executable, core / "bin/set_models.py", "--copilot-home", cp, "--json"]
            status = json.loads(subprocess.check_output([*cmd, "status"]))
            self.assertEqual(status["active_preset"], "legacy (v2.2 gemini-forward)")
            self.assertTrue(status["is_legacy_default"])
            subprocess.check_output([*cmd, "apply", "balanced"])
            status = json.loads(subprocess.check_output([*cmd, "status"]))
            self.assertEqual(status["active_preset"], "balanced")
            self.assertFalse(status["is_legacy_default"])
            self.assertEqual(json.loads(settings.read_text())["theme"], "light")

            # A single added byte makes a recipe user-owned; keep but never discover it.
            for path, src in ((mirror, "default.json"), (retired, "split-eng.json")):
                path.write_bytes((LEGACY / src).read_bytes() + b" ")
            extra = existing[0].parent / "user-file"
            extra.touch()
            self.native_install(home, "--prune-optional")
            self.assertTrue(extra.exists())
            self.assertTrue(mirror.read_bytes().endswith(b" ") and retired.read_bytes().endswith(b" "))
            self.assertEqual({r["preset"] for r in json.loads(subprocess.check_output([*cmd, "list"]))},
                             {"balanced", "gemini-forward"})

    def test_python_installer_dry_run_and_target_home(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = pathlib.Path(td) / "isolated"
            cmd = [sys.executable, REPO_ROOT / "install.py", "--target-home", home, "--skip-tests"]
            dry = subprocess.check_output([*cmd, "--dry-run", "--with-optional"], text=True)
            self.assertIn("WithOptional" if os.name == "nt" else "--with-optional", dry)
            for flag, ps_flag in (("--no-hooks", "-NoHooks"), ("--prune-hooks", "-PruneHooks")):
                dry = subprocess.check_output([*cmd, "--dry-run", flag], text=True)
                self.assertIn(ps_flag if os.name == "nt" else flag, dry)
            self.assertFalse(home.exists())
            env = dict(os.environ, COPILOT_HOME=str(pathlib.Path(td) / "unused"))
            subprocess.run(cmd, env=env, check=True, capture_output=True)
            self.assertTrue((home / ".copilot/settings.json").is_file())
            self.assertFalse(any(p.exists() for p in self.addons(home, home / ".copilot")))
            self.assertFalse((home / ".agent-os/packs").exists())
            self.assertFalse((pathlib.Path(td) / "unused").exists())

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux VM pack")
    def test_vm_pack_dependency_and_guard_before_tmux(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = pathlib.Path(td)
            app = home / ".agent-os"
            self.native_install(home, "--pack", "vm-ops")
            worker = app / "core/bin/spawn_worker.py"
            for path in self.addons(home, home / ".copilot"):
                self.assertEqual(path.is_file(), path == worker, path)
            self.native_install(home, "--prune-optional")
            script = app / "packs/vm-ops/run_background.sh"
            subprocess.run(["bash", "-n", script], check=True)
            tmux = home / "tmux"
            tmux.write_text('#!/bin/sh\ntouch "$HOME/tmux-ran"\n')
            tmux.chmod(0o755)
            env = dict(os.environ, HOME=td, AGENT_OS_HOME=str(app), PATH=os.pathsep.join([td, os.environ["PATH"]]))
            proc = subprocess.run(["bash", script, "--tmux", "--brief", "absent"], env=env, capture_output=True, text=True)
            self.assertEqual(proc.returncode, 1)
            self.assertIn("Re-run install.sh --with-optional --pack vm-ops", proc.stderr)
            self.assertFalse((home / "tmux-ran").exists())

    def test_bash_fallbacks_and_optional_hint(self) -> None:
        bash = bash_for_tests()
        with tempfile.TemporaryDirectory() as td:
            home = pathlib.Path(td)
            env = dict(os.environ, AGENT_OS_PYTHON=pathlib.Path(sys.executable).as_posix())
            env.pop("AGENT_OS_BUILDER_MODEL", None)
            script = """set -eu
export HOME="$PWD" COPILOT_HOME="$PWD/redirect"
bash "$1" --skip-profile
test -f "$COPILOT_HOME/settings.json"
test ! -e "$HOME/.copilot"
source "$HOME/.agent-os/core/launchers/launchers.sh"
agent-os-doctor --roots "$PWD" --json
bash "$1" --skip-profile --prune-hooks
test ! -e "$COPILOT_HOME/hooks/agent-os.json"
bash "$1" --skip-profile --no-hooks
test ! -e "$COPILOT_HOME/hooks/agent-os.json"
export COPILOT_HOME="$PWD/empty"
_agent_os_run_cli() { echo "$*"; }
eng; agent-os-preset list; cockpit"""
            proc = subprocess.run([bash, "-c", script, "_", (REPO_ROOT / "install.sh").as_posix()],
                                  env=env, cwd=home, capture_output=True, text=True)
            self.assertEqual(proc.returncode, 1)
            self.assertIn("--model gpt-6.2-astra --reasoning-effort xhigh --context long_context", proc.stdout, proc.stderr)
            self.assertIn("balanced (default)", proc.stdout)
            self.assertIn('"preCompact": true', proc.stdout)
            self.assertIn("Cockpit is optional.", proc.stderr)

    def test_native_bash_rejects_bad_pack_before_writes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            # Simulate a non-Linux host even on Linux CI.
            uname = root / "uname"
            uname.write_bytes(b"#!/bin/sh\necho Darwin\n")
            uname.chmod(0o755)
            for pack, message in (("vm-ops", "requires Linux"), ("unknown", "expects none or vm-ops")):
                cmd = 'export PATH="$PWD:$PATH" HOME="$PWD/dest" COPILOT_HOME="$PWD/redirect"; bash "$1" --pack "$2"'
                proc = subprocess.run([bash_for_tests(), "-c", cmd, "_", (REPO_ROOT / "install.sh").as_posix(), pack],
                                      cwd=root, text=True, capture_output=True)
                self.assertEqual(proc.returncode, 2, proc.stderr)
                self.assertIn(message, proc.stderr)
                self.assertEqual(list(root.iterdir()), [uname])

    def test_eng_sets_child_role_and_restores_parent(self):
        scripts = [([bash_for_tests(), "-c"], """
source "$LAUNCHERS/launchers.sh"
_agent_os_run_cli() { "$AGENT_OS_PYTHON" "$ROLE_PROBE"; }
unset AGENT_OS_ROLE; eng; chief
export AGENT_OS_ROLE=parent; eng; chief
""")]
        if os.name == "nt":
            scripts.extend(([shell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command"], r"""
. "$env:LAUNCHERS/launchers.ps1"
function _agent_os_run_cli { & $env:AGENT_OS_PYTHON $env:ROLE_PROBE }
Remove-Item Env:\AGENT_OS_ROLE -ErrorAction SilentlyContinue; eng; chief
$env:AGENT_OS_ROLE='parent'; eng; chief
""") for shell in filter(None, [shutil.which("powershell"), shutil.which("pwsh")]))
        with tempfile.TemporaryDirectory() as td:
            probe = pathlib.Path(td) / "role.py"
            probe.write_text("import os\nprint(os.environ.get('AGENT_OS_ROLE', 'unset'))\n")
            env = dict(os.environ, ROLE_PROBE=probe.as_posix(), LAUNCHERS=(REPO_ROOT / "core/launchers").as_posix(),
                       AGENT_OS_PYTHON=pathlib.Path(sys.executable).as_posix())
            for cmd, script in scripts:
                proc = subprocess.run([*cmd, script], env=env, text=True, capture_output=True)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertEqual(proc.stdout.splitlines(), ["builder", "unset", "builder", "parent"], cmd[0])

    @unittest.skipUnless(os.name == "nt", "Windows PowerShell hosts")
    def test_core_upgrade_preserves_existing_host_wrapper_calls(self):
        script = """
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
. "$env:LAUNCHERS/launchers.ps1"
function host_chief { _agent_os_chief_args -UserArgs $args }
host_chief --model custom -i 'one prompt'
$cfg = _agent_os_read_role -Role 'deep-builder'
if ($cfg.model) { throw 'Expected host model selection.' }
'builder: ' + $cfg.effort + ' ' + $cfg.context
"""
        with tempfile.TemporaryDirectory() as td:
            env = dict(os.environ, COPILOT_HOME=td, LAUNCHERS=str(REPO_ROOT / "core/launchers"),
                       AGENT_OS_PRINCIPAL_MODEL="default-model", AGENT_OS_BUILDER_MODEL="inherit")
            (pathlib.Path(td) / "settings.json").write_text(json.dumps({
                "effortLevel": "inherit", "contextTier": "inherit",
                "subagents": {"agents": {"deep-builder": {"effortLevel": "low", "contextTier": "default"}}}}))
            for host in filter(None, (shutil.which("powershell"), shutil.which("pwsh"))):
                with self.subTest(shell=host):
                    out = subprocess.check_output([host, "-NoProfile", "-Command", script], cwd=td, env=env, text=True)
                    self.assertEqual(out.splitlines(), ["--yolo", "--model", "custom", "-i",
                                                        "one prompt", "builder: low default"])

    @unittest.skipUnless(os.name == "nt", "Windows PowerShell hosts")
    def test_strict_mode_sparse_principal_and_role_settings(self):
        script = """
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
. "$env:LAUNCHERS/launchers.ps1"
function _agent_os_run_cli { param([string[]]$CliArgs) $CliArgs }
chief; eng
"""
        with tempfile.TemporaryDirectory() as td:
            env = dict(os.environ, COPILOT_HOME=td, LAUNCHERS=str(REPO_ROOT / "core/launchers"),
                       AGENT_OS_PRINCIPAL_MODEL="principal", AGENT_OS_BUILDER_MODEL="builder")
            for key, keep in (("contextTier", ["--reasoning-effort", "xhigh"]), ("effortLevel", ["--context", "long_context"])):
                sparse = {key: "inherit"}
                (pathlib.Path(td) / "settings.json").write_text(json.dumps(
                    {**sparse, "subagents": {"agents": {"deep-builder": sparse}}}))
                for host in filter(None, (shutil.which("powershell"), shutil.which("pwsh"))):
                    with self.subTest(key=key, host=host):
                        proc = subprocess.run([host, "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script],
                                              cwd=td, env=env, text=True, capture_output=True, check=True)
                        self.assertEqual(proc.stdout.splitlines(), ["--model", "principal", *keep, "--yolo",
                                                                    "--model", "builder", *keep, "--yolo"])

    def test_bash_python_probe_and_launchers_write_no_bytecode(self):
        script = """
set -eu
unset AGENT_OS_PYTHON PYTHONDONTWRITEBYTECODE AGENT_OS_BUILDER_MODEL
python3() { "$TEST_PY" "$@"; }
source "$1"
_agent_os_run_cli() { printf '%s\\n' "$@"; }
"$2"
"""
        with tempfile.TemporaryDirectory() as td:
            home = pathlib.Path(td)
            (home / "settings.json").write_text(json.dumps({"effortLevel": "low", "subagents": {
                "agents": {"deep-builder": {"effortLevel": "low"}}}}))
            for launcher in ("chief", "eng"):
                with self.subTest(launcher=launcher):
                    cache = home / launcher
                    env = dict(os.environ, COPILOT_HOME=home.as_posix(), TEST_PY=pathlib.Path(sys.executable).as_posix(),
                               PYTHONPYCACHEPREFIX=str(cache))
                    proc = subprocess.run([bash_for_tests(), "-c", script, "_",
                                           (REPO_ROOT / "core/launchers/launchers.sh").as_posix(), launcher],
                                          cwd=td, env=env, check=True, text=True, capture_output=True)
                    self.assertIn("low", proc.stdout.splitlines())  # The settings reader actually ran.
                    self.assertEqual(len(list(cache.rglob("*.pyc"))), 0)

    def test_builder_explicit_routing_wins_without_swallowing_prompt_arguments(self):
        shells = [([bash_for_tests(), "-c"], """
source "$LAUNCHERS/launchers.sh"
_agent_os_run_cli() { printf '%s\\n' "$@"; }
""")]
        if os.name == "nt":
            shells.extend(([host, "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command"], """
. "$env:LAUNCHERS/launchers.ps1"
function _agent_os_run_cli { param([string[]]$CliArgs) $CliArgs }
""") for host in filter(None, [shutil.which("powershell"), shutil.which("pwsh")]))
        with tempfile.TemporaryDirectory() as td:
            home = pathlib.Path(td)
            env = dict(os.environ, COPILOT_HOME=home.as_posix(), LAUNCHERS=(REPO_ROOT / "core/launchers").as_posix(),
                       AGENT_OS_BUILDER_MODEL="parent-choice", AGENT_OS_PYTHON=pathlib.Path(sys.executable).as_posix())
            role = {"model": "preset-choice", "effortLevel": "high", "contextTier": "default"}
            settings = home / "settings.json"
            settings.write_text(json.dumps({"subagents": {"agents": {"deep-builder": role}}}))
            for cmd, script in shells:
                with self.subTest(shell=cmd[0]):
                    script += """eng --model next --reasoning-effort=low --context default -i 'one argument'
eng '--' '--model'
"""
                    args = subprocess.check_output([*cmd, script], cwd=td, env=env, text=True)
                    self.assertEqual(args.splitlines(), [
                        "--yolo", "--model", "next", "--reasoning-effort=low", "--context", "default", "-i", "one argument",
                        "--model", "parent-choice", "--reasoning-effort", "high", "--context", "default", "--yolo", "--", "--model"])

    @unittest.skipUnless(os.name == "nt", "Windows native argument handling")
    def test_native_executable_receives_literal_prompts_and_quoted_delimiter(self):
        with tempfile.TemporaryDirectory() as td:
            probe = pathlib.Path(td) / "argv.py"
            probe.write_text("import json,sys; print(json.dumps(sys.argv[1:]))\n")
            # Use a native executable, not a function that accepts an unmodified array.
            env = dict(os.environ, COPILOT_HOME=td, LAUNCHERS=str(REPO_ROOT / "core/launchers"),
                       AGENT_OS_CLI=sys.executable, AGENT_OS_PYTHON=sys.executable, PROBE=str(probe))
            script = r"""
. "$env:LAUNCHERS/launchers.ps1"
$values = @($env:PROBE, '-i', 'Which "exact" package?', '', 'folder name\', '\" ', '--', '--model', 'literal')
_agent_os_run_cli -CliArgs $values
"""
            for host in filter(None, (shutil.which("powershell"), shutil.which("pwsh"))):
                with self.subTest(shell=host):
                    out = subprocess.check_output([host, "-NoProfile", "-Command", script], env=env, text=True)
                    self.assertEqual(json.loads(out), ["-i", 'Which "exact" package?', "", "folder name\\",
                                                       '\\" ', "--", "--model", "literal"])

    def test_chief_argv_and_preset_status_follow_top_level_routing(self):
        shells = [([bash_for_tests(), "-c"], """
source "$LAUNCHERS/launchers.sh"
_agent_os_run_cli() { printf '%s\\n' "$@"; }
chief -i 'one argument'
""")]
        if os.name == "nt":
            shells.extend(([host, "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command"], """
. "$env:LAUNCHERS/launchers.ps1"
function _agent_os_run_cli { param([string[]]$CliArgs) $CliArgs }
chief -i 'one argument'
""") for host in filter(None, [shutil.which("powershell"), shutil.which("pwsh")]))
        with tempfile.TemporaryDirectory() as td:
            home = pathlib.Path(td)
            env = dict(os.environ, COPILOT_HOME=home.as_posix(), LAUNCHERS=(REPO_ROOT / "core/launchers").as_posix(),
                       AGENT_OS_PRINCIPAL_MODEL="principal", AGENT_OS_PYTHON=pathlib.Path(sys.executable).as_posix())
            for effort, context in (("low", "default"), ("inherit", "inherit"), ("inherit", "default"),
                                    ("low", "inherit"), (None, None)):
                data = {"subagents": {"agents": {"deep-builder": {"effortLevel": "medium", "contextTier": "inherit"}}}}
                if effort is not None:
                    data.update(effortLevel=effort, contextTier=context)
                (home / "settings.json").write_text(json.dumps(data), encoding="utf-8-sig")
                effort, context = effort or "xhigh", context or "long_context"
                expected = ["--model", "principal"]
                if effort != "inherit":
                    expected += ["--reasoning-effort", effort]
                if context != "inherit":
                    expected += ["--context", context]
                for cmd, script in shells:
                    with self.subTest(host=cmd[0], effort=effort, context=context):
                        proc = subprocess.run([*cmd, script], env=env, text=True, capture_output=True, check=True)
                        self.assertEqual(proc.stdout.splitlines(), expected + ["--yolo", "-i", "one argument"])
                status = set_models.detect_status(home / "settings.json", {})
                self.assertEqual((status["principal_effort"], status["principal_context"]), (effort, context))
                text = subprocess.check_output([sys.executable, "-B", BIN_DIR / "set_models.py", "status"], env=env, text=True)
                self.assertIn(f"#1 chief    : principal ({effort}, {context})".replace("inherit", "no launcher override"), text)

    def test_shell_launchers_and_tmux_preserve_argument_boundaries(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            app = root / "runtime with spaces"
            worker = app / "core/bin/spawn_worker.py"
            worker.parent.mkdir(parents=True)
            worker.touch()
            preflight = app / "packs/vm-ops/vm_preflight.sh"
            preflight.parent.mkdir(parents=True)
            preflight.write_bytes(b"exit 0\n")
            for name in ("cli with spaces", "tmux"):
                stub = root / name
                stub.write_bytes(b'#!/bin/sh\nprintf "<%s>\\n" "$@"\n')
                stub.chmod(0o755)
            (root / "settings.json").write_text(json.dumps({"subagents": {"agents": {
                "deep-builder": {"model": "bom-model", "effortLevel": "low"}}}}), encoding="utf-8-sig")
            script = """set -eu
export PATH="$PWD:$PATH" AGENT_OS_CLI="$PWD/cli with spaces" COPILOT_HOME="$PWD"
source "$1/core/launchers/launchers.sh"
eng "one argument"
AGENT_OS_CLI='bash tmux' _agent_os_run_cli "wrapper argument"
AGENT_OS_HOME='runtime with spaces' bash "$1/packs/vm-ops/run_background.sh" --tmux --brief 'my brief.json' --model 'my model'
"""
            env = dict(os.environ, AGENT_OS_PYTHON=pathlib.Path(sys.executable).as_posix())
            env.pop("AGENT_OS_BUILDER_MODEL", None)
            proc = subprocess.run([bash_for_tests(), "-c", script, "_", REPO_ROOT.as_posix()], env=env,
                                  cwd=root, text=True, capture_output=True)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            lines = proc.stdout.splitlines()
            self.assertEqual(lines[:10], ["<--model>", "<bom-model>", "<--reasoning-effort>", "<low>",
                                          "<--context>", "<long_context>", "<--yolo>", "<one argument>",
                                          "<-->", "<wrapper argument>"])
            self.assertEqual(lines[10:13], ["<new-session>", "<-d>", "<-s>"])
            self.assertRegex(lines[13], r"^<agent-os-\d{6}>$")
            self.assertEqual(lines[14:-1], ["<-->", "<python3>", "<runtime with spaces/core/bin/spawn_worker.py>",
                                            "<--brief>", "<my brief.json>", "<--model>", "<my model>"])

    @unittest.skipUnless(os.name == "nt", "Windows launcher hosts")
    def test_release_gate_install_switch_edit_reinstall_and_stub_cli_capture(self) -> None:
        pwsh = shutil.which("pwsh") or shutil.which("powershell")
        if not pwsh:
            self.skipTest("PowerShell not installed")
        with tempfile.TemporaryDirectory() as td:
            home = pathlib.Path(td)
            # 1. Fresh install into isolated home
            proc = subprocess.run(
                [
                    pwsh, "-NoProfile", "-ExecutionPolicy", "Bypass",
                    "-File", str(REPO_ROOT / "install.ps1"),
                    "-TargetHome", td, "-PythonExe", sys.executable, "-SkipProfile",
                ],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertEqual(len(list((home / ".copilot" / "agents").glob("*.agent.md"))), 4)
            self.assertTrue((home / ".agent-os" / "core" / "models.gemini-forward.json").exists())
            self.assertTrue((home / ".agent-os" / "core" / "bin" / "set_models.py").exists())
            self.assertTrue((home / ".agent-os" / "core" / "bin" / "sync_instructions.py").exists())

            # 2. Capture real argv from chief & eng using a stub CLI in isolated env
            stub_py = home / "stub_cli.py"
            stub_py.write_text("import json, sys; print(json.dumps(sys.argv[1:]))\n", encoding="utf-8")
            stub_cmd = home / "stub_cli.cmd"
            stub_cmd.write_text(f'@"{sys.executable}" "{stub_py}" %*\r\n', encoding="utf-8")

            lp = home / ".agent-os" / "core" / "launchers" / "launchers.ps1"
            run_env = dict(os.environ)
            run_env["USERPROFILE"] = td
            run_env["COPILOT_HOME"] = str(home / ".copilot")
            run_env["AGENT_OS_CLI"] = str(stub_cmd)
            run_env["AGENT_OS_PYTHON"] = sys.executable
            run_env.pop("AGENT_OS_PRINCIPAL_MODEL", None)
            run_env.pop("AGENT_OS_BUILDER_MODEL", None)

            def capture(shell_exe: str, ps_snippet: str) -> str:
                r = subprocess.run(
                    [shell_exe, "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", f". '{lp}'; {ps_snippet}"],
                    env=run_env, capture_output=True, text=True, check=False,
                )
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                return r.stdout.strip()

            for shell in filter(None, [shutil.which("pwsh"), shutil.which("powershell")]):
                with self.subTest(shell=shell):
                    lines = capture(shell, "chief; eng; cockpit; \"cockpit exit: $LASTEXITCODE\"; agent-os-preset list").splitlines()
                    self.assertEqual(json.loads(lines[0])[:6], ["--model", "gpt-6.3-astra", "--reasoning-effort", "xhigh", "--context", "long_context"])
                    self.assertEqual(json.loads(lines[1])[:6], ["--model", "gpt-6.2-astra", "--reasoning-effort", "xhigh", "--context", "long_context"])
                    self.assertIn("Cockpit is optional.", lines[2])
                    self.assertEqual(lines[3], "cockpit exit: 1")
                    self.assertIn("balanced (default)", "\n".join(lines[4:]))
                    report = json.loads(capture(shell, "agent-os-doctor --json --roots $env:USERPROFILE"))
                    self.assertEqual(report["settings"]["findings"], [])
                    self.assertEqual(report["sessions"], [])

            switch_out = capture(pwsh, "agent-os-preset gemini-forward")
            self.assertIn("gemini-forward", switch_out)
            self.assertEqual(json.loads(capture(pwsh, "eng"))[:4], ["--model", "gemini-4-neon", "--reasoning-effort", "high"])

            # 4. Simulate manual /subagents edit (deep-builder = inherit) -> eng NEVER passes '--model inherit'
            settings_path = home / ".copilot" / "settings.json"
            s = json.loads(settings_path.read_text(encoding="utf-8"))
            s["subagents"]["agents"]["deep-builder"]["model"] = "inherit"
            settings_path.write_text(json.dumps(s, indent=2) + "\n", encoding="utf-8")

            eng_inh = json.loads(capture(pwsh, "eng"))
            self.assertNotIn("--model", eng_inh)
            self.assertNotIn("inherit", eng_inh)
            status_out = capture(pwsh, "agent-os-preset")
            self.assertIn("custom", status_out)

            # 5. Reinstall -> preserves manual 'inherit' edit and creates zero extra backups
            baks_before = len(list((home / ".copilot").glob("settings.json.bak.*")))
            proc2 = subprocess.run(
                [
                    pwsh, "-NoProfile", "-ExecutionPolicy", "Bypass",
                    "-File", str(REPO_ROOT / "install.ps1"),
                    "-TargetHome", td, "-PythonExe", sys.executable, "-SkipProfile",
                ],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(proc2.returncode, 0, proc2.stdout + proc2.stderr)
            s_after = json.loads(settings_path.read_text(encoding="utf-8"))
            self.assertEqual(s_after["subagents"]["agents"]["deep-builder"]["model"], "inherit")
            self.assertEqual(len(list((home / ".copilot").glob("settings.json.bak.*"))), baks_before)


if __name__ == "__main__":
    unittest.main()
