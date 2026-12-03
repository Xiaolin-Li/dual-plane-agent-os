#!/usr/bin/env python3
"""Automated Plane-0 test suite for Dual-Plane Agent OS (stdlib only)."""

from __future__ import annotations

from contextlib import contextmanager, redirect_stdout
import copy
from html import unescape
from io import StringIO
import json
import os
import pathlib
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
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
    unittest.addModuleCleanup(env.stop)


def bash_for_tests():
    if os.name == "nt":
        shell = pathlib.Path(shutil.which("git")).resolve().parents[1] / "bin/bash.exe"
        if not shell.is_file():
            raise unittest.SkipTest("Git Bash not installed")
        return str(shell)
    return "bash"


class TestVerifyHtml(unittest.TestCase):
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
    def test_worker_accepts_only_a_fresh_mission_matched_receipt(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            brief, receipt = (pathlib.Path(td) / f"{name}.json" for name in ("brief", "receipt"))
            brief.write_text(json.dumps(dict(mission_id="new", outcome="Check build", work_dir=td,
                                             acceptance_checks=["test"])))
            valid = dict(mission_id="new", round=1, status="completed", deliverables=["result"],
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
  args: {{ goal: "Fix parser edge case", workDir: "/tmp/proj", maxRounds: 5, ...JSON.parse(process.argv[2] || "{{}}") }},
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
            env = dict(os.environ, HOME=td, USERPROFILE=td, COPILOT_HOME=str(cp))
            env.pop("AGENT_OS_PRINCIPAL_MODEL", None)
            proc = subprocess.run([node, str(harness_mjs)], env=env, capture_output=True, text=True, check=False)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            out = json.loads(proc.stdout)
            self.assertIn("resolve-routing-v1", out["steps"])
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
            self.assertEqual((frame["model"], frame["reasoningEffort"]), ("gemini-4-neon", "xhigh"))
            # Author-blind Pass 1 + targeted Pass 2 receiving Pass-1 defects
            self.assertNotIn("gpt-6.2-astra", verify_calls[0]["prompt"])
            self.assertNotIn("deep-builder", verify_calls[0]["prompt"])
            self.assertIn("Targeted Closure", verify_calls[1]["prompt"])
            self.assertIn("Add test_empty", verify_calls[1]["prompt"])

            def routing(**args):
                result = subprocess.check_output([node, harness_mjs, json.dumps(args)], env=env)
                return json.loads(result)["result"]["routing"]

            (cp / "settings.json").unlink()
            fallback = routing()
            self.assertEqual([fallback[k] for k in ("builderModel", "builderEffort", "scoutModel", "scoutEffort")],
                             ["gpt-6.2-astra", "xhigh", "gpt-6.2-sol", "high"])
            preset = home / ".agent-os/core/models.default.json"
            preset.parent.mkdir(parents=True)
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
            for label in ("balanced (default)", "gemini-forward", "general-purpose:", "editorial-designer:"):
                self.assertIn(label, list_text)
            for alias in ("split-eng", str(home / "missing/models.split-eng.json")):
                proc = subprocess.run([*command, "--json", "apply", alias], env=env, capture_output=True, text=True, check=True)
                self.assertEqual(json.loads(proc.stdout)["preset"], "balanced")
                self.assertEqual(proc.stderr.strip(), "Note: 'split-eng' was promoted to the default 'balanced' preset "
                                 "(general-purpose and editorial-designer now use gemini-4-neon high).")
            self.assertFalse((home / "env").exists())
            self.assertFalse((home / "target").exists())
            for name in ("balanced", "gemini-forward"):
                subprocess.check_output([*command, "apply", name], env=env)
                status = json.loads(subprocess.check_output([*command, "--json", "status"], env=env))
                self.assertEqual(pathlib.Path(status["settings_path"]), home / "redirect/settings.json")
                self.assertEqual(status["active_preset"], name)
                self.assertFalse(status["is_legacy_default"])
                self.assertNotIn("split-eng", json.dumps(status))
                self.assertEqual(len(status["roles"]), 9)
                # All routing fields match the old release except the intentional changes.
                old = "split-eng" if name == "balanced" else "default"
                expected = json.loads((LEGACY / f"{old}.json").read_text())
                for role in ("general-purpose", "editorial-designer"):
                    expected["subagents"]["agents"][role].update(model="gemini-4-neon", effortLevel="high")
                actual = json.loads(presets[name].read_text())
                self.assertEqual(actual["subagents"], expected["subagents"])
                for key in ("effortLevel", "contextTier", "footer", "principalModel"):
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
    def native_install(self, home, *flags, redirect=None, models=None, shell=None):
        # Never use the caller's profile, settings or shell startup files.
        cp = redirect or home / ".copilot"
        env = dict(os.environ, HOME=str(home), USERPROFILE=str(home), COPILOT_HOME=str(cp),
                   AGENT_OS_PYTHON=sys.executable)
        if os.name == "nt":
            shell = shell or shutil.which("pwsh") or shutil.which("powershell")
            ps_flags = {"--with-optional": "-WithOptional", "--prune-optional": "-PruneOptional",
                        "--sync-models": "-SyncModels"}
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
                    self.assertEqual(json.loads(settings.read_text()), initial)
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
            for pattern in ("verifiers/*.py", "contracts/*.json", "launchers/*", "bin/*.py", "models.*.json",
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
export COPILOT_HOME="$PWD/empty"
_agent_os_run_cli() { echo "$*"; }
eng; agent-os-preset list; cockpit"""
            proc = subprocess.run([bash, "-c", script, "_", (REPO_ROOT / "install.sh").as_posix()],
                                  env=env, cwd=home, capture_output=True, text=True)
            self.assertEqual(proc.returncode, 1)
            self.assertIn("--model gpt-6.2-astra --reasoning-effort xhigh --context long_context", proc.stdout, proc.stderr)
            self.assertIn("balanced (default)", proc.stdout)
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
                    self.assertEqual(json.loads(lines[0])[:6], ["--model", "gemini-4-neon", "--reasoning-effort", "xhigh", "--context", "long_context"])
                    self.assertEqual(json.loads(lines[1])[:6], ["--model", "gpt-6.2-astra", "--reasoning-effort", "xhigh", "--context", "long_context"])
                    self.assertIn("Cockpit is optional.", lines[2])
                    self.assertEqual(lines[3], "cockpit exit: 1")
                    self.assertIn("balanced (default)", "\n".join(lines[4:]))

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
