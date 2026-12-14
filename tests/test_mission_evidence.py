"""Contract and consumer tests for the directory-level evidence gate."""

from contextlib import redirect_stdout
import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "optional/bin"))
sys.path.insert(0, str(ROOT / "core/verifiers"))
import check_artifact
import cockpit
import spawn_worker
import verify_pr_scope


class TestMissionEvidence(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.work = self.root / ".work"
        self.work.mkdir()
        self.brief = dict(mission_id="first", outcome="Build and test", work_dir=str(self.root),
                          acceptance_checks=["build", "test"])
        self.receipt = dict(mission_id="first", round=1, status="completed", deliverables=["first.txt"],
                            checks_executed=[{"command": cmd, "exit_code": 0} for cmd in ("build", "test")])
        self.verdict = dict(mission_id="first", round=1, status="PASS", checks_run=["inspect output"], defects=[])

    def write(self, kind, obj):
        raw = json.dumps(obj).encode("utf-8")
        (self.work / f"{kind}.json").write_bytes(raw)
        return hashlib.sha256(raw).hexdigest()

    def status(self, state, accepted=False):
        result = check_artifact.evaluate_evidence(self.work)
        self.assertEqual((result["state"], result["accepted"]), (state, accepted), result)
        if not accepted:
            self.assertTrue(result["reasons"], result)
        return result

    def test_completion_and_review_are_separate(self):
        self.write("brief", self.brief)
        self.write("receipt", self.receipt)
        self.assertIsNone(self.status("completed", True)["verdict"])
        self.write("brief", {**self.brief, "review_required": True})
        self.assertIsNone(self.status("review_pending")["verdict"])
        self.write("verdict", self.verdict)
        self.assertEqual(self.status("verified", True)["verdict"], "PASS")
        for status in ("REVISE", "ESCALATE"):
            self.write("verdict", {**self.verdict, "status": status})
            self.assertEqual(self.status("failed")["verdict"], status)
        self.write("verdict", {**self.verdict, "checks_run": []})
        self.assertIsNone(self.status("incomplete")["verdict"])
        self.assertTrue(check_artifact.validate_artifact("verdict", self.work / "verdict.json"))

    def test_published_fields_are_closed_and_adapter_summary_is_typed(self):
        schemas = json.loads((ROOT / "core/contracts/artifact-schemas.json").read_bytes())["$defs"]
        for kind, data, typo in (("brief", self.brief, "reviewRequired"),
                                 ("receipt", self.receipt, "briefSha256"), ("verdict", self.verdict, "receiptSha256")):
            path = self.work / f"{kind}.json"
            self.assertEqual(check_artifact.KNOWN_FIELDS[kind], set(schemas[kind]["properties"]))
            self.write(kind, {**data, "summary": "Adapter summary"})
            self.assertEqual(check_artifact.validate_artifact(kind, path), [])
            for overrides, field in (({"summary": []}, "summary"), ({typo: True}, typo)):
                self.write(kind, {**data, **overrides})
                self.assertIn(field, str(check_artifact.validate_artifact(kind, path)))
        self.write("brief", {**self.brief, "reviewRequired": True})
        self.assertIn("reviewRequired", str(self.status("malformed")["reasons"]))
        for kind, data, overrides in (("brief", self.brief, {"max_rounds": 6}),
                                      ("brief", self.brief, {"model": []}),
                                      ("receipt", self.receipt, {"verified_facts": [True]}),
                                      ("verdict", self.verdict, {"residual_risks": None})):
            self.write(kind, {**data, **overrides})
            self.assertTrue(check_artifact.validate_artifact(kind, self.work / f"{kind}.json"))
        for extra in ({"exitCode": 0}, {"summary": {}}):
            self.write("receipt", {**self.receipt, "checks_executed": [{"command": "build", "exit_code": 0, **extra}]})
            self.assertTrue(check_artifact.validate_artifact("receipt", self.work / "receipt.json"))

    def test_pass_requires_no_open_high_or_medium_defects(self):
        self.write("brief", self.brief)
        self.write("receipt", self.receipt)
        for severity in ("high", "medium", "low"):
            defect = dict(severity=severity, location="file:1", issue="Mismatch", fix="Adjust")
            self.write("verdict", {**self.verdict, "defects": [defect]})
            if severity == "low":
                self.status("verified", True)
            else:
                self.assertIn(f"{severity}-severity", str(self.status("failed")["reasons"]))

    def test_receipt_requires_every_exact_command_and_only_integer_zero(self):
        self.write("brief", self.brief)
        for command, code, state in (
            ("test", False, "malformed"), ("test", "0", "malformed"), ("test", 0.0, "malformed"),
            ("test", 1, "failed"), (" test", 0, "incomplete"), ("build", 0, "incomplete"),
        ):
            with self.subTest(command=command, code=repr(code)):
                self.write("receipt", {**self.receipt, "checks_executed": [
                    self.receipt["checks_executed"][0], {"command": command, "exit_code": code}]})
                result = self.status(state)
                self.assertIsNone(result["builder_status"])
                self.assertEqual(result["deliverables"], [])
        self.receipt["checks_executed"].append({"command": "extra", "exit_code": 1})
        self.write("receipt", self.receipt)
        self.assertIn("extra", str(self.status("failed")["reasons"]))

    def test_missing_and_malformed_do_not_join_or_fall_back(self):
        self.write("verdict", self.verdict)
        self.assertIsNone(self.status("missing")["mission_id"])
        self.write("brief", self.brief)
        self.assertIsNone(self.status("missing")["verdict"])
        for raw in (b"{", b"[]", b"\xff", json.dumps({**self.receipt, "status": {}}).encode()):
            (self.work / "receipt.json").write_bytes(raw)
            self.assertEqual(self.status("malformed")["deliverables"], [])
        raw = json.dumps(self.receipt).replace('"exit_code": 0', '"exit_code": 1, "exit_code": 0')
        (self.work / "receipt.json").write_text(raw, encoding="utf-8")
        self.assertIn("Duplicate", str(self.status("malformed")["reasons"]))
        self.write("receipt", self.receipt)
        self.write("verdict", {**self.verdict, "defects": [{"severity": []}]})
        self.assertIsNone(self.status("malformed")["verdict"])
        self.write("brief", {**self.brief, "review_required": "false"})
        self.assertIsNone(self.status("malformed")["builder_status"])

    def test_blocked_and_partial_are_valid_handoffs_not_completion(self):
        self.write("brief", self.brief)
        self.write("verdict", self.verdict)
        for status in ("blocked", "partial"):
            self.write("receipt", {**self.receipt, "status": status, "checks_executed": []})
            self.assertEqual(check_artifact.validate_artifact("receipt", self.work / "receipt.json"), [])
            result = self.status(status)
            self.assertEqual(result["builder_status"], status)
            self.assertIsNone(result["verdict"])

    def test_declared_round_and_fingerprint_must_follow_the_handoff(self):
        self.write("brief", {**self.brief, "round": 2, "state_fingerprint": "rev-b"})
        for overrides in ({}, {"round": 2}, {"round": 2, "state_fingerprint": "rev-a"}):
            self.write("receipt", {**self.receipt, **overrides})
            self.assertEqual(self.status("stale")["deliverables"], [])
        self.write("receipt", {**self.receipt, "round": 2, "state_fingerprint": "rev-b"})
        for overrides in ({"state_fingerprint": "rev-b"}, {"round": 2}, {"round": 2, "state_fingerprint": "rev-a"},
                          {"round": 2, "state_fingerprint": "rev-b", "mission_id": "other"}):
            self.write("verdict", {**self.verdict, **overrides})
            result = self.status("stale")
            self.assertIsNone(result["verdict"])
            self.assertEqual(result["builder_status"], "completed")
        self.write("verdict", {**self.verdict, "round": 2, "state_fingerprint": "rev-b"})
        self.status("verified", True)

    def test_content_binding_detects_replacement_even_with_same_keys_and_round(self):
        brief_hash = self.write("brief", self.brief)
        receipt = {**self.receipt, "brief_sha256": brief_hash.upper()}
        receipt_hash = self.write("receipt", receipt)
        self.write("verdict", {**self.verdict, "receipt_sha256": receipt_hash})
        result = self.status("verified", True)
        self.assertEqual((result["brief_sha256"], result["receipt_sha256"], result["limitations"], result["binding"]),
                         (brief_hash, receipt_hash, [], "content_bound"))
        self.write("receipt", {**receipt, "deliverables": ["replacement"]})
        self.assertIsNone(self.status("stale")["verdict"])
        self.write("brief", {**self.brief, "outcome": "Changed scope"})
        self.assertEqual(self.status("stale")["deliverables"], [])
        self.write("receipt", {**receipt, "brief_sha256": "bad digest"})
        self.status("malformed")

    def test_successive_cockpit_reads_never_carry_over_an_old_task_or_round(self):
        def scan():
            with mock.patch.object(Path, "home", return_value=self.root):
                row, = cockpit.scan_workspace([self.root])["missions"]
            return row
        self.write("brief", self.brief)
        self.write("receipt", self.receipt)
        self.write("verdict", self.verdict)
        self.assertEqual(scan()["verdict"], "PASS")
        self.write("brief", {**self.brief, "mission_id": "second", "outcome": "Other task"})
        row = scan()
        self.assertEqual((row["mission_id"], row["state"], row["builder_status"], row["deliverables"], row["verdict"]),
                         ("second", "stale", "pending", [], "unverified"))
        self.write("receipt", {**self.receipt, "mission_id": "second", "deliverables": ["second.txt"], "round": 2})
        self.write("verdict", {**self.verdict, "mission_id": "second"})
        row = scan()
        self.assertEqual((row["round"], row["deliverables"], row["state"], row["verdict"]),
                         (2, ["second.txt"], "stale", "unverified"))
        (self.work / "brief.json").write_bytes(b"null")
        self.assertEqual((scan()["state"], scan()["deliverables"]), ("malformed", []))

    def test_cockpit_discloses_both_legacy_and_partial_bindings(self):
        brief_hash = self.write("brief", self.brief)
        for receipt_bound, review_bound, expected, warning in (
            (False, False, "declared_only", "Legacy: declared fields only"),
            (True, False, "partially_bound", "Partial binding"),
            (False, True, "partially_bound", "Partial binding"),
            (True, True, "content_bound", None),
        ):
            receipt = {**self.receipt, **({"brief_sha256": brief_hash} if receipt_bound else {})}
            receipt_hash = self.write("receipt", receipt)
            self.write("verdict", {**self.verdict, **({"receipt_sha256": receipt_hash} if review_bound else {})})
            self.assertEqual(self.status("verified", True)["binding"], expected)
            with mock.patch.object(Path, "home", return_value=self.root):
                rendered = cockpit.render_html_cockpit(cockpit.scan_workspace([self.root]))
            if warning:
                self.assertIn(warning, rendered)
                self.assertNotIn("pill-ok'>PASS", rendered)
            else:
                self.assertNotIn("pill-ok'>PASS", rendered)
                self.assertIn("Records only", rendered)

    def test_review_follows_the_actual_files_even_when_all_record_bytes_stay_fixed(self):
        report = self.root / "first.txt"
        report.write_bytes(b"tested version")
        brief_hash = self.write("brief", {**self.brief, "required_files": [report.name], "review_required": True})
        receipt = {**self.receipt, "brief_sha256": brief_hash}
        self.write("receipt", receipt)
        self.status("incomplete")
        receipt["file_hashes"] = [{"path": report.name, "sha256": hashlib.sha256(report.read_bytes()).hexdigest()}]
        receipt_hash = self.write("receipt", receipt)
        self.write("verdict", self.verdict)
        self.status("incomplete")
        self.write("verdict", {**self.verdict, "receipt_sha256": receipt_hash})

        def render():
            with mock.patch.object(Path, "home", return_value=self.root):
                return cockpit.render_html_cockpit(cockpit.scan_workspace([self.root]))

        self.assertEqual(self.status("verified", True)["checked_files"], [report.name])
        self.assertIn("pill-ok'>PASS", render())
        report.write_bytes(b"edited version")
        self.assertIn(report.name, str(self.status("stale")["reasons"]))
        self.assertNotIn("pill-ok'>PASS", render())
        report.unlink()
        self.assertIsNone(self.status("missing")["builder_status"])
        self.assertIn("Required file missing", render())

    def test_file_proof_cannot_redirect_the_scan_or_omit_an_output(self):
        for bad in (None, ["../other"], [r"..\other"], ["C:other"], ["/abs"], ["one", "one"], [{}]):
            self.write("brief", {**self.brief, "required_files": bad})
            self.status("malformed")
        path = self.root / "first.txt"
        path.write_bytes(b"payload")
        stamp = dict(path=path.name, sha256=hashlib.sha256(path.read_bytes()).hexdigest())
        brief_hash = self.write("brief", {**self.brief, "required_files": [path.name, "second.txt"]})
        self.write("receipt", {**self.receipt, "brief_sha256": brief_hash, "file_hashes": [stamp]})
        self.status("incomplete")
        for malformed in ([stamp, stamp], [{**stamp, "sha256": "short"}], [{"file": "typo"}]):
            self.write("receipt", {**self.receipt, "brief_sha256": brief_hash, "file_hashes": malformed})
            self.status("malformed")
        elsewhere = self.root / "project"
        elsewhere.mkdir()
        (elsewhere / path.name).write_bytes(path.read_bytes())
        brief_hash = self.write("brief", {**self.brief, "work_dir": str(elsewhere), "required_files": [path.name]})
        self.write("receipt", {**self.receipt, "brief_sha256": brief_hash, "file_hashes": [stamp]})
        self.status("stale")
        args = [sys.executable, "-B", check_artifact.__file__, "status", self.work, "--json", "--root", elsewhere]
        self.assertEqual(json.loads(subprocess.check_output(args))["checked_files"], [path.name])

    def test_pr_gate_checks_the_current_brief_even_for_a_named_external_receipt(self):
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        path = self.root / "named.json"
        def pr(state, passed):
            result = verify_pr_scope.verify_pr_scope(self.root, receipt_path=path)
            self.assertEqual((result["evidence_state"], result["passed"]), (state, passed), result)
            return result
        path.write_text(json.dumps(self.receipt), encoding="utf-8")
        self.assertIn("cannot be proven", " ".join(pr("receipt_only", True)["warnings"]))
        self.write("brief", {**self.brief, "review_required": True})
        pr("review_pending", False)
        self.write("verdict", self.verdict)
        pr("verified", True)
        for overrides, state in (({"checks_executed": self.receipt["checks_executed"][:1]}, "incomplete"),
                                 ({"checks_executed": self.receipt["checks_executed"] +
                                   [{"command": "lint", "exit_code": 1}]}, "failed"),
                                 ({"mission_id": "other"}, "stale"), ({"status": "blocked"}, "blocked")):
            path.write_text(json.dumps({**self.receipt, **overrides}), encoding="utf-8")
            pr(state, False)
        self.write("brief", [])
        pr("malformed", False)
        self.assertTrue(verify_pr_scope.verify_pr_scope(self.root)["passed"])

    def test_pr_checks_the_committed_blob_not_the_checkout(self):
        def git(*args):
            subprocess.run(["git", "-C", str(self.root), "-c", "user.name=Test", "-c",
                            "user.email=test@example.org", "-c", "core.autocrlf=false", *args],
                           check=True, capture_output=True)

        git("init", "-q")
        git("commit", "--allow-empty", "-m", "base")
        output = self.root / "first.txt"
        tested = b"tested\r\nbytes\0"
        approved = self.write("brief", {**self.brief, "required_files": [output.name], "review_required": True})
        self.write("verdict", {**self.verdict, "receipt_sha256": self.write("receipt", {
            **self.receipt, "brief_sha256": approved,
            "file_hashes": [{"path": output.name, "sha256": hashlib.sha256(tested).hexdigest()}],
        })})
        for committed, local, passed in ((b"incorrect", tested, False), (tested, b"incorrect", True)):
            output.write_bytes(committed)
            git("add", output.name)
            git("commit", "-m", "candidate")
            output.write_bytes(local)
            path = self.work / "receipt.json"
            self.assertEqual(verify_pr_scope.verify_pr_scope(self.root, receipt_path=path)["passed"], not passed)
            result = verify_pr_scope.verify_pr_scope(self.root, receipt_path=path, base="HEAD^")
            self.assertEqual((result["passed"], result["evidence_state"]),
                             (passed, "verified" if passed else "stale"), result)

    def test_selecting_an_archive_cannot_bypass_the_current_receipt(self):
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        self.write("brief", self.brief)
        self.write("receipt", self.receipt)
        archive = self.work / "receipt.prev.json"
        archive.write_bytes((self.work / "receipt.json").read_bytes())
        self.assertTrue(verify_pr_scope.verify_pr_scope(self.root, receipt_path=archive)["passed"])
        self.write("receipt", {**self.receipt, "round": 2, "status": "blocked"})
        result = verify_pr_scope.verify_pr_scope(self.root, receipt_path=archive)
        self.assertEqual((result["evidence_state"], result["passed"]), ("stale", False))

    def test_pr_targets_the_resolved_repo_not_the_external_artifact_directory(self):
        # The evidence is in self.root/.work; the PR is in a *different* worktree.
        subject = self.root / "subject"
        nested = subject / "src"
        nested.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(subject)], check=True)
        receipt_path = self.work / "receipt.json"
        def verify(state, passed, binding="none"):
            result = verify_pr_scope.verify_pr_scope(nested, receipt_path=receipt_path)
            self.assertEqual((result["evidence_state"], result["passed"], result["evidence_binding"]),
                             (state, passed, binding), result)
        self.write("receipt", self.receipt)
        verify("missing", False)  # No target proof for an external receipt alone.
        for target in (str(self.root), ".", str(nested), str(nested / "..")):
            brief_hash = self.write("brief", {**self.brief, "work_dir": target})
            receipt_hash = self.write("receipt", {**self.receipt, "brief_sha256": brief_hash})
            self.write("verdict", {**self.verdict, "receipt_sha256": receipt_hash})
            if target == str(nested / ".."):
                verify("verified", True, "content_bound")
            else:
                verify("stale", False)
        self.write("verdict", self.verdict)
        verify("incomplete", False)  # Do not accept an ambiguous external legacy review.
        self.write("receipt", self.receipt)
        verify("incomplete", False)
        # An internal legacy brief may use '.' relative to the project, not the process CWD.
        self.work.rename(subject / ".work")
        self.work = subject / ".work"
        receipt_path = self.work / "receipt.json"
        self.write("brief", {**self.brief, "work_dir": "."})
        verify("verified", True, "declared_only")
        # Identical local/foreign brief bytes containing '.' do not bind the same directory.
        foreign = self.root / "foreign"
        foreign.mkdir()
        receipt_path = foreign / "receipt.json"
        brief_hash = hashlib.sha256((self.work / "brief.json").read_bytes()).hexdigest()
        receipt_path.write_bytes(json.dumps({**self.receipt, "brief_sha256": brief_hash}).encode())
        (self.work / "receipt.json").unlink()
        verify("stale", False)
        # A receipt-only nested worktree is not legacy evidence for its containing repo.
        for path in self.work.glob("*.json"):
            path.unlink()
        inner = subject / "inner"
        subprocess.run(["git", "init", "-q", str(inner)], check=True)
        receipt_path = inner / "receipt.json"
        receipt_path.write_bytes(json.dumps(self.receipt).encode())
        verify("missing", False)

    def test_worker_accepts_builder_completion_not_a_blocked_or_superseded_handoff(self):
        brief_path = self.work / "brief.json"
        for change, receipt, state, valid, rc in (
            (False, self.receipt, "review_pending", True, 0),
            (False, {**self.receipt, "status": "blocked"}, "blocked", True, 1),
            (False, {**self.receipt, "checks_executed": self.receipt["checks_executed"][:1]}, "incomplete", False, 1),
            (True, self.receipt, "stale", False, 1),
        ):
            brief_hash = self.write("brief", {**self.brief, "review_required": True})
            def child(*args, **kwargs):
                if change:
                    self.write("brief", {**self.brief, "outcome": "Replacement"})
                self.write("receipt", {**receipt, "brief_sha256": brief_hash})
                return subprocess.CompletedProcess(args, 0)
            out = io.StringIO()
            with mock.patch.object(spawn_worker.subprocess, "run", side_effect=child), redirect_stdout(out):
                self.assertEqual(spawn_worker.main(["--brief", str(brief_path), "--harness", "codex"]), rc)
            result = json.loads(out.getvalue())
            self.assertEqual((result["evidence_state"], result["receipt_valid"], result["receipt_accepted"]),
                             (state, valid, rc == 0))

    def test_worker_distinguishes_legacy_review_from_content_bound_review(self):
        approved = self.write("brief", {**self.brief, "review_required": True})
        for linked, binding in ((False, "partially_bound"), (True, "content_bound")):
            def child(cmd, **kwargs):
                digest = self.write("receipt", {**self.receipt, "brief_sha256": approved})
                self.write("verdict", {**self.verdict, **({"receipt_sha256": digest} if linked else {})})
                return subprocess.CompletedProcess(cmd, 0)
            out = io.StringIO()
            with mock.patch.object(spawn_worker.subprocess, "run", side_effect=child), redirect_stdout(out):
                rc = spawn_worker.main(["--brief", str(self.work / "brief.json"), "--harness", "codex"])
            result = json.loads(out.getvalue())
            self.assertEqual((rc, result["evidence_state"], result["evidence_binding"]), (0, "verified", binding))

    def test_worker_passes_the_prelaunch_byte_digest_and_requires_its_echo(self):
        path = self.work / "brief.json"
        path.write_bytes(json.dumps({**self.brief, "work_dir": "."}, indent=2).replace("\n", "\r\n").encode())
        approved = hashlib.sha256(path.read_bytes()).hexdigest()
        for status, link, expected in (("blocked", None, "incomplete"), ("completed", None, "incomplete"),
                                       ("completed", "0" * 64, "stale"), ("completed", approved, "completed")):
            def child(cmd, **kwargs):
                self.assertEqual(Path(kwargs["cwd"]), self.root.resolve(strict=True))
                self.assertIn(f'"brief_sha256": "{approved}"', cmd[2])
                self.write("receipt", {**self.receipt, "status": status, **({"brief_sha256": link} if link else {})})
                return subprocess.CompletedProcess(cmd, 0)
            out = io.StringIO()
            with mock.patch.object(spawn_worker.subprocess, "run", side_effect=child), redirect_stdout(out):
                rc = spawn_worker.main(["--brief", str(path), "--harness", "claude"])
            result = json.loads(out.getvalue())
            self.assertEqual((result["evidence_state"], result["receipt_accepted"], rc),
                             (expected, expected == "completed", int(expected != "completed")))
            if link is None:
                self.assertIn("brief_sha256", str(result["receipt_errors"]))

    def test_status_cli_json_exit_codes_and_no_command_execution(self):
        def cli(state, rc):
            proc = subprocess.run([sys.executable, "-B", check_artifact.__file__, "status", self.work, "--json"],
                                  capture_output=True, text=True)
            self.assertEqual((proc.returncode, proc.stderr), (rc, ""))
            self.assertEqual(json.loads(proc.stdout)["state"], state)
        cli("missing", 1)
        marker = self.root / "should-not-exist"
        cmd = f'"{sys.executable}" -c "from pathlib import Path; Path(r\'{marker}\').touch()"'
        self.write("brief", {**self.brief, "acceptance_checks": [cmd]})
        self.write("receipt", {**self.receipt, "checks_executed": [{"command": cmd, "exit_code": 0}]})
        cli("completed", 0)
        self.assertFalse(marker.exists())
