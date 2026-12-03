#!/usr/bin/env python3
"""Automated Plane-0 test suite for Dual-Plane Agent OS (stdlib only)."""

from __future__ import annotations

import json
import os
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
import set_models  # noqa: E402
import spawn_worker  # noqa: E402
import sync_instructions  # noqa: E402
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
        wf = REPO_ROOT / "core" / "workflows" / "dual-plane-mission" / "extension.mjs"
        with tempfile.TemporaryDirectory() as td:
            home = pathlib.Path(td)
            cp = home / ".copilot"
            cp.mkdir()
            # Configure split-eng in settings.json and verify workflow reads it via resolve-routing-v1
            (cp / "settings.json").write_text(
                (REPO_ROOT / "core" / "models.split-eng.json").read_text(encoding="utf-8"),
                encoding="utf-8",
            )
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
            wf_src = wf.read_text(encoding="utf-8").replace(
                '"@github/copilot-sdk/extension"', f'"{loader_mjs.as_uri()}"'
            )
            wf_copy = home / "wf_under_test.mjs"
            wf_copy.write_text(wf_src, encoding="utf-8")
            harness_mjs.write_text(
                f"""import "{wf_copy.as_uri()}";
const wf = globalThis.__CAPTURED_WORKFLOWS[0];
const calls = [];
const steps = [];
const ctx = {{
  args: {{ goal: "Fix parser edge case", workDir: "/tmp/proj", maxRounds: 5 }},
  phase() {{}},
  log() {{}},
  async pause() {{}},
  async step(key, fn) {{ steps.push(key); return await fn(); }},
  async agent(prompt, opts) {{
    calls.push({{ prompt, opts }});
    if (opts.label === "scout:recon") return "Found parser.py:12";
    if (opts.label === "frame:brief") return "Fix null handling in parser.py";
    if (opts.label.startsWith("build:")) return "Edited parser.py; tests ok";
    if (opts.label === "verify:r1") {{
      return {{
        status: "REVISE",
        summary: "Missing empty-input test",
        defects: [{{ severity: "high", location: "parser.py:12", issue: "No empty test", fix: "Add test_empty" }}],
      }};
    }}
    if (opts.label === "verify:r2") {{
      return {{
        status: "REVISE",
        summary: "Still missing test_empty",
        defects: [{{ severity: "high", location: "parser.py:12", issue: "Still missing", fix: "Add test_empty" }}],
      }};
    }}
    return "Final summary";
  }},
}};
const result = await wf.run(ctx);
console.log(JSON.stringify({{ steps, calls, result }}));
""",
                encoding="utf-8",
            )
            env = dict(os.environ)
            env["COPILOT_HOME"] = str(cp)
            proc = subprocess.run([node, str(harness_mjs)], env=env, capture_output=True, text=True, check=False)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            out = json.loads(proc.stdout)
            self.assertIn("resolve-routing-v1", out["steps"])
            # Bounded convergence caps maxRounds=5 at 2 passes and escalates when unresolved
            verify_calls = [c for c in out["calls"] if c["opts"]["label"].startswith("verify:")]
            self.assertEqual(len(verify_calls), 2)
            self.assertEqual(out["result"]["status"], "ESCALATE")
            self.assertTrue(out["result"]["unresolvedAfterMaxRounds"])
            # Dynamic routing read split-eng from settings.json
            build_call = [c for c in out["calls"] if c["opts"]["label"] == "build:r1"][0]
            scout_call = [c for c in out["calls"] if c["opts"]["label"] == "scout:recon"][0]
            self.assertEqual(build_call["opts"]["model"], "gpt-6.2-astra")
            self.assertEqual(scout_call["opts"]["model"], "gpt-6.2-sol")
            # Author-blind Pass 1 + targeted Pass 2 receiving Pass-1 defects
            self.assertNotIn("gpt-6.2-astra", verify_calls[0]["prompt"])
            self.assertNotIn("deep-builder", verify_calls[0]["prompt"])
            self.assertIn("Targeted Closure", verify_calls[1]["prompt"])
            self.assertIn("Add test_empty", verify_calls[1]["prompt"])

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


class TestPresetsAndInstructionSync(unittest.TestCase):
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
            _, default_preset = set_models.load_preset("gemini-forward", presets)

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

            # Explicit preset switch (`agent-os-preset split-eng`) updates routing fields & preserves customFlag + autoInvoke=False
            _, split_preset = set_models.load_preset("split-eng", presets)
            wrote3, _ = set_models.apply_preset(settings_path, split_preset, sync_existing=True)
            self.assertTrue(wrote3)
            d3 = json.loads(settings_path.read_text(encoding="utf-8"))
            self.assertEqual(d3["subagents"]["agents"]["deep-builder"]["model"], "gpt-6.2-astra")
            self.assertTrue(d3["subagents"]["agents"]["deep-builder"]["customFlag"])
            self.assertFalse(d3["subagents"]["agents"]["rubber-duck"]["autoInvoke"])

            st = set_models.detect_status(settings_path, presets)
            self.assertEqual(st["active_preset"], "split-eng")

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


class TestCleanInstall(unittest.TestCase):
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
            self.assertTrue((home / ".agent-os" / "core" / "models.split-eng.json").exists())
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

            def capture(shell_exe: str, ps_snippet: str) -> str:
                r = subprocess.run(
                    [shell_exe, "-NoProfile", "-Command", f". '{lp}'; {ps_snippet}"],
                    env=run_env, capture_output=True, text=True, check=False,
                )
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                return r.stdout.strip()

            # Check default gemini-forward argv on chief & eng
            chief_argv = json.loads(capture(pwsh, "chief"))
            self.assertEqual(chief_argv[:6], ["--model", "gemini-4-neon", "--reasoning-effort", "xhigh", "--context", "long_context"])
            eng_argv1 = json.loads(capture(pwsh, "eng"))
            self.assertEqual(eng_argv1[:4], ["--model", "gemini-4-neon", "--reasoning-effort", "high"])

            # 3. Switch via agent-os-preset split-eng -> eng follows settings.json automatically!
            switch_out = capture(pwsh, "agent-os-preset split-eng")
            self.assertIn("split-eng", switch_out)
            eng_argv2 = json.loads(capture(pwsh, "eng"))
            self.assertEqual(eng_argv2[:6], ["--model", "gpt-6.2-astra", "--reasoning-effort", "xhigh", "--context", "long_context"])

            # Also verify Windows PowerShell 5.1 if installed!
            ps5 = shutil.which("powershell")
            if ps5:
                eng_ps5 = json.loads(capture(ps5, "eng"))
                self.assertEqual(eng_ps5[:4], ["--model", "gpt-6.2-astra", "--reasoning-effort", "xhigh"])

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
