#!/usr/bin/env python3
"""Clean-Laptop Acid Test for portable Hold / Prove / Return primitives (zero external domain-pack dependencies)."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[1]
BIN = REPO / "core" / "bin"
if str(BIN) not in sys.path:
    sys.path.insert(0, str(BIN))

import dream  # noqa: E402
import probe  # noqa: E402
import witness  # noqa: E402


class TestCleanLaptopAcid(unittest.TestCase):
    def test_interrupted_repo_outcome_external_mutation_and_fresh_resume(self) -> None:
        """Real temp git repo: compatibility change -> side question -> close -> external file edit -> fresh resume."""
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td) / "demo-service"
            repo.mkdir()
            subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
            subprocess.run(["git", "config", "user.email", "dev@example.com"], cwd=repo, check=True)
            subprocess.run(["git", "config", "user.name", "Dev"], cwd=repo, check=True)

            schema_file = repo / "schema.json"
            compat_file = repo / "compat_reader.py"
            schema_file.write_text('{"version": 2, "fields": ["id", "title", "legacy_tag"]}\n', encoding="utf-8")
            compat_file.write_text("def read_v1(doc): return doc.get('legacy_tag') is not None\n", encoding="utf-8")
            subprocess.run(["git", "add", "."], cwd=repo, check=True)
            subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=repo, check=True)

            # 1. Hold original objective + tracked input fingerprints before interruption.
            fps = witness.snapshot_inputs(["schema.json", "compat_reader.py"], base_dir=repo)
            case = {
                "version": 1,
                "outcome": "Deliver backward-compatible schema v2 reader with local regression and live smoke check",
                "target": "demo-service@v2",
                "boundary": ["Do not drop legacy_tag", "No production deploy"],
                "checks": [
                    {
                        "id": "compat-unit",
                        "probe": "local-compat-test",
                        "admissible_modes": ["local_observation"],
                        "claim_scope": "compat_reader",
                        "input_fingerprints": fps,
                    },
                    {
                        "id": "staging-smoke",
                        "probe": "live-staging-smoke",
                        "admissible_modes": ["live_observation"],
                        "claim_scope": "staging_runtime",
                        "max_age_hours": 2,
                    },
                ],
            }
            case["origin"] = {"ref": "user-request-1", "digest": witness.origin_digest(case)}
            case_path = repo / ".outcome.json"
            case_path.write_text(json.dumps(case, indent=2), encoding="utf-8")

            t0 = witness.instant("2026-12-22T08:00:00Z")
            obs_local = [{
                "check_id": "compat-unit",
                "probe": "local-compat-test",
                "target": "demo-service@v2",
                "mode": "local_observation",
                "claim_scope": "compat_reader",
                "result": "met",
                "source": "pytest:test_compat.py",
                "finding": "v1 and v2 readers pass on schema.json",
                "observed_at": "2026-12-22T07:55:00Z",
            }]

            # 2. Mid-task interruption: compat-unit passed, staging-smoke still open.
            # Trying to satisfy staging-smoke with a synthetic regression MUST fail.
            fake_live = {
                "check_id": "staging-smoke",
                "probe": "live-staging-smoke",
                "target": "demo-service@v2",
                "mode": "synthetic_regression",
                "claim_scope": "staging_runtime",
                "result": "met",
                "source": "mock_fixture.py",
                "finding": "mocked smoke ok",
                "observed_at": "2026-12-22T07:58:00Z",
                "valid_until": "2026-12-22T10:00:00Z",
            }
            r_mid = witness.evaluate_return(case, observations=[*obs_local, fake_live], now=t0, base_dir=repo)
            self.assertFalse(r_mid["verified"])
            self.assertEqual(r_mid["return"]["survived"], ["compat-unit"])
            self.assertEqual(r_mid["return"]["recheck"], ["staging-smoke"])

            # 3. Session closes. Someone modifies schema.json externally outside the agent!
            schema_file.write_text('{"version": 2, "fields": ["id", "title"]}\n', encoding="utf-8")

            # 4. Fresh session resumes from disk ONLY (zero prior conversation context).
            loaded_case = json.loads(case_path.read_text(encoding="utf-8"))
            r_resumed = witness.evaluate_return(loaded_case, observations=obs_local, now=t0, base_dir=repo)
            self.assertFalse(r_resumed["verified"])
            self.assertEqual(r_resumed["return"]["survived"], [])
            self.assertEqual(r_resumed["return"]["recheck"], ["compat-unit"])
            self.assertEqual(r_resumed["return"]["remaining"], ["staging-smoke"])
            self.assertTrue(r_resumed["return"]["attention"]["needed"])
            self.assertIn("conclusion_reversed", r_resumed["return"]["attention"]["triggers"])

            # 5. Silent narrowing (dropping staging-smoke check) is caught by origin_drift!
            narrowed = {**loaded_case, "checks": [loaded_case["checks"][0]]}
            r_narrow = witness.evaluate_return(narrowed, observations=obs_local, now=t0, base_dir=repo)
            self.assertTrue(r_narrow["origin_drift"])
            self.assertIn("authority_boundary", r_narrow["return"]["attention"]["triggers"])

            # 6. Dream packet baseline vs identical vs first & second edit to same dirty file.
            pkt1 = dream.build_packet(repos=[repo], witnesses=[case_path])
            pkt2 = dream.build_packet(repos=[repo], witnesses=[case_path], previous_packet=pkt1)
            self.assertFalse(pkt1["has_delta"])
            self.assertFalse(pkt2["has_delta"])
            compat_file.write_text("def read_v1(doc): return True\n", encoding="utf-8")
            pkt3 = dream.build_packet(repos=[repo], witnesses=[case_path], previous_packet=pkt2)
            self.assertTrue(pkt3["has_delta"])
            compat_file.write_text("def read_v1(doc): return bool(doc)\n", encoding="utf-8")
            pkt4 = dream.build_packet(repos=[repo], witnesses=[case_path], previous_packet=pkt3)
            self.assertTrue(pkt4["has_delta"])

            # 7. Ablation referee: per-case negative control regression -> prune; 0.05s -> 45s (900x) -> inconclusive.
            base_arm = Path(td) / "base.json"
            cand_arm = Path(td) / "cand.json"
            base_arm.write_text(json.dumps([
                {"case_id": "acid-1", "accepted": False, "negative_control_passed": True, "elapsed_sec": 2},
                {"case_id": "acid-2", "accepted": False, "negative_control_passed": False, "elapsed_sec": 2},
            ]), encoding="utf-8")
            cand_arm.write_text(json.dumps([
                {"case_id": "acid-1", "accepted": True, "negative_control_passed": False, "elapsed_sec": 2},
                {"case_id": "acid-2", "accepted": True, "negative_control_passed": True, "elapsed_sec": 2},
            ]), encoding="utf-8")
            self.assertEqual(probe.compare_ablation(base_arm, cand_arm)["verdict"], "prune")

            fast_b = Path(td) / "fast_b.json"
            slow_c = Path(td) / "slow_c.json"
            fast_b.write_text(json.dumps([{"case_id": "x", "accepted": False, "elapsed_sec": 0.05}]), encoding="utf-8")
            slow_c.write_text(json.dumps([{"case_id": "x", "accepted": True, "elapsed_sec": 45.0}]), encoding="utf-8")
            self.assertEqual(probe.compare_ablation(fast_b, slow_c)["verdict"], "inconclusive")


if __name__ == "__main__":
    unittest.main()
