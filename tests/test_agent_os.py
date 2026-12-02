#!/usr/bin/env python3
"""Automated Plane-0 test suite for Dual-Plane Agent OS (stdlib only)."""

from __future__ import annotations

import json
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
VERIFIERS = REPO_ROOT / "core" / "verifiers"
BIN_DIR = REPO_ROOT / "core" / "bin"
HOOKS_DIR = REPO_ROOT / "core" / "hooks"
sys.path.insert(0, str(VERIFIERS))
sys.path.insert(0, str(BIN_DIR))
sys.path.insert(0, str(HOOKS_DIR))

import check_artifact  # noqa: E402
import cockpit  # noqa: E402
import continuation_gate  # noqa: E402
import spawn_worker  # noqa: E402
import verify_html  # noqa: E402
import verify_pr_scope  # noqa: E402
import watch_delta  # noqa: E402


class TestVerifyHtml(unittest.TestCase):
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
            self.assertIn("Broken internal anchor: #missing", joined)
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

            wf_src = (REPO_ROOT / "core" / "workflows" / "dual-plane-mission" / "extension.mjs").read_text(
                encoding="utf-8"
            )
            self.assertIn('type: "array"', wf_src)
            self.assertIn('required: ["severity", "location", "issue", "fix"]', wf_src)


class TestVerifyPrScope(unittest.TestCase):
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


class TestSpawnWorkerAndWorkflow(unittest.TestCase):
    def test_command_builders_cross_platform(self) -> None:
        cmd_cp = spawn_worker.build_command(
            "copilot", prompt="hi", model="gpt-5.3-codex", effort="xhigh", agent="deep-builder", session_id="u1"
        )
        self.assertEqual(cmd_cp[0], "copilot")
        self.assertIn("--yolo", cmd_cp)
        self.assertIn("--model", cmd_cp)

        cmd_cl = spawn_worker.build_command(
            "claude", prompt="hi", model="claude-opus-5", effort="xhigh", agent=None, session_id="u1"
        )
        self.assertEqual(cmd_cl[0], "claude")

        cmd_cx = spawn_worker.build_command(
            "codex", prompt="hi", model="gpt-5.3-codex", effort="xhigh", agent=None, session_id="u1"
        )
        self.assertEqual(cmd_cx[:2], ["codex", "exec"])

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
        wf = REPO_ROOT / "core" / "workflows" / "dual-plane-mission" / "extension.mjs"
        proc = subprocess.run([node, "--check", str(wf)], capture_output=True, text=True, check=False)
        self.assertEqual(proc.returncode, 0, proc.stderr)


class TestCockpitAndContinuationGate(unittest.TestCase):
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


class TestCleanInstall(unittest.TestCase):
    def test_isolated_windows_install_and_inherit_upgrade(self) -> None:
        pwsh = shutil.which("pwsh") or shutil.which("powershell")
        if not pwsh:
            self.skipTest("PowerShell not installed")
        with tempfile.TemporaryDirectory() as td:
            home = pathlib.Path(td)
            # Pre-seed an older v2.0.0 settings.json with "inherit" to verify automatic upgrade
            copilot_dir = home / ".copilot"
            copilot_dir.mkdir(parents=True)
            (copilot_dir / "settings.json").write_text(
                json.dumps({"subagents": {"agents": {"deep-builder": {"model": "inherit", "effortLevel": "xhigh"}}}}),
                encoding="utf-8",
            )
            proc = subprocess.run(
                [pwsh, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(REPO_ROOT / "install.ps1"), "-TargetHome", td, "-SkipProfile"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertEqual(len(list((home / ".copilot" / "agents").glob("*.agent.md"))), 4)
            self.assertTrue((home / ".copilot" / "extensions" / "dual-plane-mission" / "extension.mjs").exists())
            self.assertTrue((home / ".agent-os" / "core" / "bin" / "cockpit.py").exists())
            self.assertTrue((home / ".agent-os" / "core" / "launchers" / "launchers.ps1").exists())
            settings = json.loads((home / ".copilot" / "settings.json").read_text(encoding="utf-8"))
            self.assertEqual(settings["effortLevel"], "xhigh")
            self.assertEqual(settings["contextTier"], "long_context")
            self.assertEqual(settings["subagents"]["agents"]["deep-builder"]["model"], "gemini-4-neon")
            self.assertEqual(settings["subagents"]["agents"]["deep-builder"]["contextTier"], "long_context")
            self.assertEqual(settings["subagents"]["agents"]["editorial-designer"]["model"], "gemini-4-neon")
            self.assertEqual(settings["subagents"]["agents"]["source-scout"]["model"], "gemini-4-neon")
            self.assertEqual(settings["subagents"]["agents"]["clean-verifier"]["model"], "gpt-6.2-astra")
            self.assertTrue(settings["subagents"]["agents"]["rubber-duck"]["autoInvoke"])

            # Verify launchers.ps1 loads cleanly and exposes chief, eng, cockpit, wt-new
            lp = home / ".agent-os" / "core" / "launchers" / "launchers.ps1"
            chk = subprocess.run(
                [pwsh, "-NoProfile", "-Command", f". '{lp}'; @('chief','eng','cockpit','wt-new') | ForEach-Object {{ Get-Command $_ -ErrorAction Stop | Out-Null }}; Write-Output OK"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(chk.returncode, 0, chk.stdout + chk.stderr)
            self.assertIn("OK", chk.stdout)


if __name__ == "__main__":
    unittest.main()
