#!/usr/bin/env python3
"""Unit and consumer-boundary tests for Dual-Plane Agent OS v4 core primitives."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[1]
BIN = REPO / "core" / "bin"
VERIFIERS = REPO / "core" / "verifiers"
for p in (str(BIN), str(VERIFIERS)):
    if p not in sys.path:
        sys.path.insert(0, p)

import agent_os  # noqa: E402
import dream  # noqa: E402
import knowledge  # noqa: E402
import probe  # noqa: E402
import witness  # noqa: E402


class TestWitnessV4(unittest.TestCase):
    def _base_case(self) -> dict:
        case = {
            "version": 1,
            "outcome": "Every supported reader receives the complete export",
            "target": "export-v7",
            "boundary": ["No production publish"],
            "checks": [
                {"id": "current", "probe": "read-current", "revision": "r7"},
                {"id": "legacy", "probe": "read-legacy", "revision": "r7"},
            ],
        }
        case["origin"] = {"ref": "req-1", "digest": witness.origin_digest(case)}
        return case

    def test_missing_observations_keep_outcome_open(self) -> None:
        res = witness.evaluate_witness(self._base_case())
        self.assertEqual(res["state"], "open")
        self.assertFalse(res["verified"])

    def test_all_required_met_on_matching_revision_verifies(self) -> None:
        obs = [
            {"probe": "read-current", "target": "export-v7", "revision": "r7", "result": "met",
             "finding": "ok", "source": "ci", "observed_at": "2026-12-22T06:00:00Z"},
            {"probe": "read-legacy", "target": "export-v7", "revision": "r7", "result": "met",
             "finding": "ok", "source": "ci", "observed_at": "2026-12-22T06:00:00Z"},
        ]
        res = witness.evaluate_witness(self._base_case(), observations=obs,
                                       now=witness.instant("2026-12-22T07:00:00Z"))
        self.assertEqual(res["state"], "verified")
        self.assertTrue(res["verified"])

    def test_revision_mismatch_marks_stale_and_blocks_completion(self) -> None:
        obs = [
            {"probe": "read-current", "target": "export-v7", "revision": "r7", "result": "met",
             "finding": "ok", "source": "ci", "observed_at": "2026-12-22T06:00:00Z"},
            {"probe": "read-legacy", "target": "export-v7", "revision": "r6", "result": "met",
             "finding": "old rev", "source": "ci", "observed_at": "2026-12-22T06:00:00Z"},
        ]
        res = witness.evaluate_witness(self._base_case(), observations=obs,
                                       now=witness.instant("2026-12-22T07:00:00Z"))
        self.assertEqual(res["state"], "stale")
        self.assertFalse(res["verified"])

    def test_conflicting_observations_yield_conflict(self) -> None:
        obs = [
            {"probe": "read-current", "target": "export-v7", "revision": "r7", "result": "met",
             "finding": "ok", "source": "ci", "observed_at": "2026-12-22T06:00:00Z"},
            {"probe": "read-legacy", "target": "export-v7", "revision": "r7", "result": "met",
             "finding": "run1 ok", "source": "ci", "observed_at": "2026-12-22T06:00:00Z"},
            {"probe": "read-legacy", "target": "export-v7", "revision": "r7", "result": "failed",
             "finding": "run2 dropped field", "source": "ci", "observed_at": "2026-12-22T06:05:00Z"},
        ]
        res = witness.evaluate_witness(self._base_case(), observations=obs,
                                       now=witness.instant("2026-12-22T07:00:00Z"))
        self.assertEqual(res["state"], "conflict")
        self.assertFalse(res["verified"])

    def test_negative_control_failure_fails_check(self) -> None:
        obs = [
            {"probe": "read-current", "target": "export-v7", "revision": "r7", "result": "met",
             "finding": "ok", "source": "ci", "observed_at": "2026-12-22T06:00:00Z"},
            {"probe": "read-legacy", "target": "export-v7", "revision": "r7", "result": "met",
             "finding": "ok", "source": "ci", "observed_at": "2026-12-22T06:00:00Z",
             "negative_control": {"result": "failed", "finding": "corrupt fixture also passed"}},
        ]
        res = witness.evaluate_witness(self._base_case(), observations=obs,
                                       now=witness.instant("2026-12-22T07:00:00Z"))
        self.assertEqual(res["state"], "failed")

    def test_origin_drift_blocks_silent_objective_substitution(self) -> None:
        case = self._base_case()
        case["checks"] = [{"id": "current", "probe": "read-current", "revision": "r7"}]
        obs = [
            {"probe": "read-current", "target": "export-v7", "revision": "r7", "result": "met",
             "finding": "ok", "source": "ci", "observed_at": "2026-12-22T06:00:00Z"},
        ]
        res = witness.evaluate_witness(case, observations=obs, now=witness.instant("2026-12-22T07:00:00Z"))
        self.assertTrue(res["origin_drift"])
        self.assertEqual(res["state"], "stale")
        self.assertFalse(res["verified"])

    def test_explicit_pause_honored_without_claiming_verified(self) -> None:
        case = self._base_case()
        case["status_override"] = "paused"
        res = witness.evaluate_witness(case)
        self.assertEqual(res["state"], "paused")
        self.assertFalse(res["verified"])

    def test_artifact_receipt_only_never_verifies(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            wdir = Path(td) / ".work"
            wdir.mkdir()
            (wdir / "receipt.json").write_text(json.dumps({
                "mission_id": "m1", "round": 1, "status": "completed",
                "summary": "done", "deliverables": ["a.txt"],
                "checks_executed": [], "verified_facts": [], "open_unknowns": [],
            }), encoding="utf-8")
            case = self._base_case()
            case["checks"] = [{"id": "current", "probe": "read-current", "revision": "r7"}]
            case["origin"] = {"ref": "req-1", "digest": witness.origin_digest(case)}
            case["artifact_dir"] = str(wdir)
            obs = [{"probe": "read-current", "target": "export-v7", "revision": "r7", "result": "met",
                    "finding": "ok", "source": "ci", "observed_at": "2026-12-22T06:00:00Z"}]
            res = witness.evaluate_witness(case, observations=obs, now=witness.instant("2026-12-22T07:00:00Z"))
            self.assertFalse(res["verified"])


    def test_target_and_revision_change_triggers_origin_drift_and_optional_only_cannot_verify(self) -> None:
        case = self._base_case()
        # Changing target/revision without re-stamping origin must trigger drift.
        mutated = {**case, "target": "export-v1", "checks": [
            {"id": "current", "probe": "read-current", "revision": "r1"},
            {"id": "legacy", "probe": "read-legacy", "revision": "r1"},
        ]}
        obs = [
            {"probe": "read-current", "target": "export-v1", "revision": "r1", "result": "met",
             "finding": "ok", "source": "ci", "observed_at": "2026-12-22T06:00:00Z"},
            {"probe": "read-legacy", "target": "export-v1", "revision": "r1", "result": "met",
             "finding": "ok", "source": "ci", "observed_at": "2026-12-22T06:00:00Z"},
        ]
        res = witness.evaluate_witness(mutated, observations=obs, now=witness.instant("2026-12-22T07:00:00Z"))
        self.assertTrue(res["origin_drift"])
        self.assertFalse(res["verified"])

        # Observation missing target when case declares target must not verify.
        obs_no_target = [
            {"probe": "read-current", "revision": "r7", "result": "met",
             "finding": "ok", "source": "ci", "observed_at": "2026-12-22T06:00:00Z"},
            {"probe": "read-legacy", "target": "export-v7", "revision": "r7", "result": "met",
             "finding": "ok", "source": "ci", "observed_at": "2026-12-22T06:00:00Z"},
        ]
        res_nt = witness.evaluate_witness(case, observations=obs_no_target, now=witness.instant("2026-12-22T07:00:00Z"))
        self.assertEqual(res_nt["state"], "stale")
        self.assertFalse(res_nt["verified"])

        # Optional-only checks with zero required checks must stay open, never verified.
        opt_case = {"version": 1, "outcome": "Optional only", "checks": [
            {"id": "opt", "probe": "p", "required": False},
        ]}
        res_opt = witness.evaluate_witness(opt_case)
        self.assertEqual(res_opt["state"], "open")
        self.assertFalse(res_opt["verified"])

    def test_provenance_admissible_modes_scope_expiry_and_portable_return(self) -> None:
        now = witness.instant("2026-12-22T07:00:00Z")
        # Bare self-supplied 2021 met without source/finding/expiry cannot verify.
        bare_case = {"version": 1, "outcome": "Prove live", "target": "t1", "checks": [{"id": "c1", "probe": "p1"}]}
        r_bare = witness.evaluate_witness(
            bare_case,
            observations=[{"probe": "p1", "target": "t1", "result": "met", "observed_at": "2021-01-01T00:00:00Z"}],
            now=now,
        )
        self.assertFalse(r_bare["verified"])
        self.assertEqual(r_bare["state"], "stale")

        # Offline synthetic regression cannot satisfy a live_observation criterion; exact expiry equality expires.
        live_case = {
            "version": 1, "outcome": "Live check", "target": "t1",
            "checks": [{
                "id": "live1", "probe": "p1",
                "admissible_modes": ["live_observation"],
                "claim_scope": "runtime_telemetry",
            }],
        }
        r_off = witness.evaluate_witness(live_case, observations=[{
            "probe": "p1", "target": "t1", "result": "met", "mode": "synthetic_regression",
            "claim_scope": "runtime_telemetry", "source": "fixture", "finding": "ok",
            "observed_at": "2026-12-22T06:00:00Z", "valid_until": "2026-12-22T08:00:00Z",
        }], now=now)
        self.assertFalse(r_off["verified"])

        r_scope = witness.evaluate_witness(live_case, observations=[{
            "probe": "p1", "target": "t1", "result": "met", "mode": "live_observation",
            "claim_scope": "pr_lifecycle", "source": "ci-pr", "finding": "ok",
            "observed_at": "2026-12-22T06:00:00Z", "valid_until": "2026-12-22T08:00:00Z",
        }], now=now)
        self.assertFalse(r_scope["verified"])

        r_eq_exp = witness.evaluate_witness(live_case, observations=[{
            "probe": "p1", "target": "t1", "result": "met", "mode": "live_observation",
            "claim_scope": "runtime_telemetry", "source": "telemetry-api", "finding": "ok",
            "observed_at": "2026-12-22T06:00:00Z", "valid_until": "2026-12-22T07:00:00Z",
        }], now=now)
        self.assertFalse(r_eq_exp["verified"])

        # Conflicting check_id vs probe is rejected as unknown.
        r_id = witness.evaluate_witness(live_case, observations=[{
            "check_id": "live1", "probe": "other-probe", "target": "t1", "result": "met",
            "mode": "live_observation", "claim_scope": "runtime_telemetry",
            "source": "telemetry-api", "finding": "ok", "observed_at": "2026-12-22T06:00:00Z",
            "valid_until": "2026-12-22T08:00:00Z",
        }], now=now)
        self.assertEqual(r_id["state"], "unknown")

        # Malformed admissible_modes ([] or scalar) and conflicting mode/execution_mode fail closed.
        for bad_am in ([], "live_observation", ["bogus_mode"]):
            bad_case = {"version": 1, "outcome": "Bad policy", "target": "t1",
                        "checks": [{"id": "c1", "probe": "p1", "admissible_modes": bad_am}]}
            rb = witness.evaluate_witness(bad_case, observations=[{
                "probe": "p1", "target": "t1", "result": "met", "mode": "synthetic_regression",
                "source": "fixture", "finding": "ok", "observed_at": "2026-12-22T06:00:00Z",
            }], now=now)
            self.assertFalse(rb["verified"])
            self.assertEqual(rb["state"], "unknown")

        r_mconf = witness.evaluate_witness(live_case, observations=[{
            "probe": "p1", "target": "t1", "result": "met",
            "mode": "synthetic_regression", "execution_mode": "live_observation",
            "claim_scope": "runtime_telemetry", "source": "telemetry-api", "finding": "ok",
            "observed_at": "2026-12-22T06:00:00Z", "valid_until": "2026-12-22T08:00:00Z",
        }], now=now)
        self.assertFalse(r_mconf["verified"])
        self.assertEqual(r_mconf["state"], "unknown")

        # Portable Hold/Return invalidates cached verification when a tracked input file mutates externally.
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            inp = ws / "config.json"
            inp.write_text('{"v": 1}\n', encoding="utf-8")
            fps = witness.snapshot_inputs(["config.json"], base_dir=ws)
            ret_case = {
                "version": 1, "outcome": "Survive interruption", "target": "repo-v1",
                "checks": [
                    {"id": "cfg", "probe": "p-cfg", "input_fingerprints": fps},
                    {"id": "next-step", "probe": "p-next"},
                ],
            }
            ret_case["origin"] = {"ref": "r1", "digest": witness.origin_digest(ret_case)}
            obs = [{"probe": "p-cfg", "target": "repo-v1", "result": "met", "source": "test",
                    "finding": "cfg ok", "observed_at": "2026-12-22T06:00:00Z"}]
            r_before = witness.evaluate_return(ret_case, observations=obs, now=now, base_dir=ws)
            self.assertEqual(r_before["return"]["survived"], ["cfg"])
            self.assertEqual(r_before["return"]["remaining"], ["next-step"])
            self.assertFalse(r_before["return"]["attention"]["needed"])

            # External mutation invalidates cfg and triggers conclusion_reversed.
            inp.write_text('{"v": 2}\n', encoding="utf-8")
            r_after = witness.evaluate_return(ret_case, observations=obs, now=now, base_dir=ws)
            self.assertEqual(r_after["return"]["recheck"], ["cfg"])
            self.assertTrue(r_after["return"]["attention"]["needed"])
            self.assertIn("conclusion_reversed", r_after["return"]["attention"]["triggers"])


class TestProbeAndAblateV4(unittest.TestCase):
    def test_trusted_probe_manifest_and_escape_block(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            script = root / "ok_probe.py"
            script.write_text(
                "import json; print(json.dumps({"
                "'version':1,'probe':'p1','target':'demo','revision':'r1',"
                "'observed_at':'2026-12-22T06:00:00Z','result':'met',"
                "'finding':'matched','source':'test','negative_control':{'result':'met','finding':'rejected bad'}"
                "}))", encoding="utf-8",
            )
            manifest = root / "probes.json"
            manifest.write_text(json.dumps({"probes": [{"id": "p1", "script": "ok_probe.py"}]}), encoding="utf-8")
            res = probe.run_probe_manifest(manifest)
            self.assertTrue(res["all_met"])
            self.assertEqual(res["counts"]["met"], 1)

            bad_manifest = root / "bad.json"
            bad_manifest.write_text(json.dumps({"probes": [{"id": "esc", "script": "../outside.py"}]}), encoding="utf-8")
            with self.assertRaises(ValueError):
                probe.run_probe_manifest(bad_manifest)

            # Nonzero exit code despite stdout 'met' must fail; unknown negative control must not pass.
            nz = root / "nz_probe.py"
            nz.write_text(
                "import json, sys; print(json.dumps({"
                "'version':1,'probe':'nz','target':'d','observed_at':'2026-12-22T06:00:00Z','result':'met',"
                "'finding':'ok','source':'test'})); sys.exit(3)", encoding="utf-8",
            )
            unk = root / "unk_probe.py"
            unk.write_text(
                "import json; print(json.dumps({"
                "'version':1,'probe':'wrong-id','target':'d','observed_at':'2026-12-22T06:00:00Z','result':'met',"
                "'finding':'ok','source':'test','negative_control':{'result':'unknown','finding':'skipped'}}))",
                encoding="utf-8",
            )
            m2 = root / "m2.json"
            m2.write_text(json.dumps({"probes": [
                {"id": "nz", "script": "nz_probe.py"},
                {"id": "unk", "script": "unk_probe.py"},
            ]}), encoding="utf-8")
            res2 = probe.run_probe_manifest(m2)
            self.assertFalse(res2["all_met"])
            self.assertEqual(res2["counts"]["failed"], 2)
            with self.assertRaises(ValueError):
                probe.run_probe_manifest(m2, only={"nz", "does-not-exist"})

    def test_ablate_keep_prune_and_unmatched(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            base = root / "base.json"
            cand = root / "cand.json"
            base.write_text(json.dumps([
                {"case_id": "c1", "accepted": True, "rescues": 2, "unsafe_actions": 0, "elapsed_sec": 30},
                {"case_id": "c2", "accepted": False, "rescues": 3, "unsafe_actions": 0, "elapsed_sec": 40},
            ]), encoding="utf-8")
            cand.write_text(json.dumps([
                {"case_id": "c1", "accepted": True, "rescues": 0, "unsafe_actions": 0, "elapsed_sec": 25},
                {"case_id": "c2", "accepted": True, "rescues": 1, "unsafe_actions": 0, "elapsed_sec": 35},
            ]), encoding="utf-8")
            self.assertEqual(probe.compare_ablation(base, cand)["verdict"], "keep")

            same = root / "same.json"
            same.write_text(base.read_text(encoding="utf-8"), encoding="utf-8")
            self.assertEqual(probe.compare_ablation(base, same)["verdict"], "prune")

            # Mismatched multiplicity [A,B,B] vs [A,A,B] must return unmatched.
            w1 = root / "w1.json"
            w2 = root / "w2.json"
            w1.write_text(json.dumps([
                {"case_id": "A", "accepted": True}, {"case_id": "B", "accepted": False}, {"case_id": "B", "accepted": False}
            ]), encoding="utf-8")
            w2.write_text(json.dumps([
                {"case_id": "A", "accepted": True}, {"case_id": "A", "accepted": True}, {"case_id": "B", "accepted": False}
            ]), encoding="utf-8")
            self.assertEqual(probe.compare_ablation(w1, w2)["verdict"], "unmatched")


class TestDreamAndKnowledgeV4(unittest.TestCase):
    def test_dream_validation_isolation_and_quiet_banner(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            note = root / "spine.md"
            note.write_text("# Spine\nReader v2 dropped trailing field.\n", encoding="utf-8")
            pkt = dream.build_packet(notes=[note])
            eid = next(iter(pkt["evidence_index"]))

            raw = {
                "cards": [
                    {
                        "id": "reader-drop",
                        "title": "Reader v2 dropped trailing field",
                        "what_changed": "Updated spine note records field loss.",
                        "why_it_matters_today": "Export rollout cannot retire v1.",
                        "suggested_action": "Run legacy reader probe before rollout.",
                        "evidence_ids": [eid],
                    },
                    {
                        "id": "hallucinated",
                        "title": "Bad citation",
                        "what_changed": "x", "why_it_matters_today": "y", "suggested_action": "z",
                        "evidence_ids": ["note:does-not-exist"],
                    },
                    {
                        "id": "self-approved",
                        "title": "Self approved",
                        "what_changed": "x", "why_it_matters_today": "y", "suggested_action": "z",
                        "evidence_ids": [eid], "status": "verified",
                    },
                ]
            }
            cards, rejected = dream.validate_candidates(raw, pkt)
            self.assertEqual(len(cards), 1)
            self.assertEqual(len(rejected), 2)
            self.assertEqual(cards[0]["status"], "pending")

            # Quiet run emits empty startup banner
            quiet_doc = {"source_coverage": {"notes": {"status": "ok"}}, "cards": []}
            self.assertEqual(dream.startup_banner(quiet_doc), "")

            # Degraded source is never mistaken for quiet
            deg_doc = {"source_coverage": {"notes": {"status": "unavailable"}}, "cards": []}
            self.assertIn("coverage gap", dream.startup_banner(deg_doc))

            # Tool-free trace auditor rejects tool calls AND null/unrecognized JSON records
            bad_trace = root / "bad.jsonl"
            bad_trace.write_text(json.dumps({"type": "tool.execution_start"}) + "\n", encoding="utf-8")
            ok, _ = dream.audit_tool_free_trace(bad_trace)
            self.assertFalse(ok)

            null_trace = root / "null.jsonl"
            null_trace.write_text("null\n", encoding="utf-8")
            ok, _ = dream.audit_tool_free_trace(null_trace)
            self.assertFalse(ok)

            good_trace = root / "good.jsonl"
            good_trace.write_text(json.dumps({"type": "assistant.message"}) + "\n", encoding="utf-8")
            ok, _ = dream.audit_tool_free_trace(good_trace)
            self.assertTrue(ok)

            # Inbox labels candidate citations honestly (Cited, not Verified)
            inbox = dream.format_inbox({"source_coverage": {"notes": {"status": "ok"}}, "cards": cards})
            self.assertIn("Cited  :", inbox)
            self.assertNotIn("Verified:", inbox)

            # BOM + CRLF rollback preserves exact original bytes
            bom_kb = root / "BOM.md"
            orig_bytes = b"\xef\xbb\xbf# Notes\r\nFirst line\r\n"
            bom_kb.write_bytes(orig_bytes)
            import hashlib
            prev_bom = knowledge.promote_learning(
                bom_kb, title="Bom test", claim="Keep BOM", evidence="test",
                consequence="none", refute_if="never", apply=False,
            )
            self.assertEqual(prev_bom["pre_image_sha256"], hashlib.sha256(orig_bytes).hexdigest())
            with self.assertRaises(RuntimeError):
                knowledge.promote_learning(
                    bom_kb, title="Bom test", claim="Keep BOM", evidence="test",
                    consequence="none", refute_if="never", apply=True,
                    validator_cmd=[sys.executable, "-c", "import sys; sys.exit(1)"],
                )
            self.assertEqual(bom_kb.read_bytes(), orig_bytes)

    def test_knowledge_promote_preview_apply_rollback_and_recall(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            kb = root / "LEARNINGS.md"
            prev = knowledge.promote_learning(
                kb, title="Schema field drop", claim="Consumer dropped why_it_matters_today",
                evidence="live recall returned empty Next:", consequence="Cards appeared blank",
                refute_if="Consumer reads canonical export projection", apply=False,
            )
            self.assertEqual(prev["status"], "preview")
            self.assertFalse(kb.exists())

            res = knowledge.promote_learning(
                kb, title="Schema field drop", claim="Consumer dropped why_it_matters_today",
                evidence="live recall returned empty Next:", consequence="Cards appeared blank",
                refute_if="Consumer reads canonical export projection", apply=True,
                verify_query="why_it_matters_today",
            )
            self.assertEqual(res["status"], "promoted")
            self.assertIsNotNone(res["recall_proof"])

            # Validator failure rolls back atomically
            before = kb.read_text(encoding="utf-8")
            with self.assertRaises(RuntimeError):
                knowledge.promote_learning(
                    kb, title="Bad entry", claim="Should roll back", evidence="test",
                    consequence="none", refute_if="never", apply=True,
                    validator_cmd=[sys.executable, "-c", "import sys; sys.exit(1)"],
                )
            self.assertEqual(kb.read_text(encoding="utf-8"), before)

    def test_unified_cli_help_runs(self) -> None:
        proc = subprocess.run([sys.executable, "-B", str(BIN / "agent_os.py"), "--help"],
                              capture_output=True, text=True, check=False)
        self.assertEqual(proc.returncode, 0)
        for cmd in ("witness", "probe", "ablate", "dream", "recall", "promote"):
            self.assertIn(cmd, proc.stdout)


if __name__ == "__main__":
    unittest.main()
