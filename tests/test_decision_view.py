import copy
from datetime import datetime, timezone
from itertools import permutations
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "core/bin"))
import decision_view
import set_models


class TestDecisionView(unittest.TestCase):
    def setUp(self):
        self.doc = copy.deepcopy(decision_view.EXAMPLE)
        self.now = datetime(2026, 1, 15, tzinfo=timezone.utc)
        self.checks = self.doc["checks"]

    def states(self):
        view = decision_view.project(self.doc, self.now)
        return {row["id"]: row["state"] for row in view["checks"]}, view["next"]

    def test_only_the_first_unmet_conditions_are_actionable(self):
        self.checks.reverse()
        states, actions = self.states()
        self.assertEqual(states, dict(write="met", read="open", restore="open", retire="waiting"))
        self.assertCountEqual(actions, [self.checks[1]["next"], self.checks[2]["next"]])

    def test_ask_only_when_ready_and_keep_independent_actions_with_the_agent(self):
        writer, reader, restore, retire = self.checks
        reader["owner_question"] = "Which reader, <A> or B?"
        retire["on_choice"] = {"read": "A"}
        question = [{"id": "read", "question": reader["owner_question"]}]
        view = decision_view.project(self.doc, self.now)
        self.assertEqual((view["questions"], view["next"]), (question, [restore["next"]]))
        page = decision_view.render(self.doc, view)
        self.assertIn("&lt;A&gt; or B?", page)
        self.assertNotIn(reader["next"], page)
        proof = dict(writer["evidence"], revision="A")
        reader["evidence"] = [proof, dict(proof, result="failed")]
        view = decision_view.project(self.doc, self.now)
        self.assertEqual(view["questions"], [])
        self.assertIn(reader["next"], view["next"])
        reader["evidence"] = dict(proof, target="old")
        self.assertEqual(decision_view.project(self.doc, self.now)["questions"], [])
        reader.pop("evidence")
        writer["evidence"]["result"] = "failed"
        self.assertEqual(decision_view.project(self.doc, self.now)["questions"], [])
        reader["owner_question"] = " "
        with self.assertRaisesRegex(ValueError, "owner_question"):
            decision_view.project(self.doc, self.now)

    def test_only_an_owner_decision_remains_until_recorded(self):
        self.checks[3]["owner_question"] = "End support or extend?"
        for item in self.checks[1:3]:
            item["evidence"] = dict(self.checks[0]["evidence"])
        self.doc["recommend_when"] = {"read": "met", "restore": "met"}
        self.doc.update(recommendation="Decide when to retire.", why="The technical checks passed.")
        view = decision_view.project(self.doc, self.now)
        self.assertEqual(view["next"], [])
        self.assertEqual([q["id"] for q in view["questions"]], ["retire"])
        self.assertNotIn("All listed conditions are met", decision_view.render(self.doc, view))
        self.checks[3]["evidence"] = dict(self.checks[0]["evidence"], revision="extend")
        self.assertEqual(decision_view.project(self.doc, self.now)["questions"], [])

    def test_only_the_selected_action_can_proceed_and_old_advice_is_withdrawn(self):
        choice = {"id": "term", "label": "Support", "owner_question": "End or extend?",
                  "next": "Reconcile the owner's instructions"}
        end = {"id": "end", "label": "Sunset", "needs": ["term"], "next": "Disable the writer"}
        extend = {"id": "extend", "label": "Overlap", "needs": ["term"], "next": "Renew support",
                  "on_choice": {"term": "keep"}}
        self.doc.update(checks=[choice, end, extend, self.checks[2]], recommend_when={"term": "met"},
                        recommend_for={"term": "end"}, recommendation="End support.")
        with self.assertRaisesRegex(ValueError, "on_choice"):
            decision_view.project(self.doc, self.now)
        end["on_choice"] = {"term": "end"}
        proof = self.checks[0]["evidence"]
        choice["evidence"] = dict(proof)
        with self.assertRaisesRegex(ValueError, "actual choice"):
            decision_view.project(self.doc, self.now)
        for answer, selected, other in (("end", end, extend), ("keep", extend, end)):
            choice["evidence"] = dict(proof, revision=answer)
            view = decision_view.project(self.doc, self.now)
            self.assertCountEqual(view["next"], [selected["next"], self.checks[2]["next"]])
            self.assertEqual(bool(view["recommendation"]), answer == "end")
            self.assertNotIn(other["next"], decision_view.render(self.doc, view))
        for ambiguous in ([dict(proof, revision=k) for k in ("keep", "end")], dict(proof, revision="unknown")):
            choice["evidence"] = ambiguous
            self.doc["recommend_for"] = {"term": "unknown"}
            view = decision_view.project(self.doc, self.now)
            self.assertCountEqual(view["next"], [choice["next"], self.checks[2]["next"]])
            self.assertIsNone(view["recommendation"])
            page = decision_view.render(self.doc, view)
            for branch in (end, extend):
                self.assertNotIn(branch["next"], page)

    def test_refresh_invalidates_dependents_without_blocking_a_parallel_branch(self):
        for item in self.checks[1:]:
            item["evidence"] = self.checks[0]["evidence"].copy()
        self.assertEqual(self.states()[1], [])
        self.checks[0]["evidence"]["observed_at"] = "2026-01-13T10:30:00+02:00"
        self.assertEqual(self.states()[0], dict(write="met", read="stale", restore="met", retire="waiting"))
        self.checks[0]["evidence"]["valid_until"] = "2026-01-15T00:00:00Z"
        self.assertEqual(self.states()[0], dict(write="stale", read="waiting", restore="met", retire="waiting"))

    def test_failed_check_is_not_missing_and_evidence_cannot_cross_targets(self):
        proof = self.checks[0]["evidence"]
        proof["result"] = "failed"
        self.assertEqual(self.states()[0]["write"], "failed")
        proof.update(result="met", target="old")
        self.assertEqual(self.states()[0]["write"], "stale")
        page = decision_view.render(self.doc, decision_view.project(self.doc, self.now))
        self.assertIn("Recommendation withheld", page)
        self.assertNotIn(self.doc["recommendation"], page)
        proof["observed_at"] = "2026-01-20T00:00:00Z"
        with self.assertRaises(ValueError):
            self.states()

    def test_invalid_dependencies_and_unattributed_success_are_rejected(self):
        for change in ({"needs": ["retire"]}, {"needs": ["missing"]}, {"id": "read"},
                       {"evidence": {"result": "met"}}, {"state": "met"}):
            doc = copy.deepcopy(self.doc)
            doc["checks"][0].update(change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                decision_view.project(doc, self.now)

    def test_a_waiting_branch_keeps_its_observed_failure_visible(self):
        self.checks[1]["evidence"] = dict(self.checks[0].pop("evidence"), result="failed")
        view = decision_view.project(self.doc, self.now)
        child = next(r for r in view["checks"] if r["id"] == "read")
        self.assertEqual((child["state"], child["observed_result"]), ("waiting", "failed"))
        self.assertNotIn(self.checks[1]["next"], view["next"])
        self.assertIn('Recorded observation: <b class="failed">Failed', decision_view.render(self.doc, view))

    def test_revision_change_not_observation_order_controls_pinned_dependencies(self):
        source = self.checks[0]["evidence"]
        source["revision"] = "writer:A"
        self.checks[1]["evidence"] = dict(source, inputs={"write": "writer:A"})
        source["observed_at"] = "2026-01-12T09:00:00Z"
        self.assertEqual(self.states()[0]["read"], "met")
        source.update(revision="writer:B", observed_at="2026-01-09T09:00:00Z")
        self.assertEqual(self.states()[0]["read"], "stale")
        self.checks[1]["evidence"].pop("inputs")
        self.assertEqual(self.states()[0]["read"], "stale")
        self.checks[1]["evidence"]["inputs"] = {"write": "writer:B", "other": "x"}
        with self.assertRaisesRegex(ValueError, "direct prerequisites"):
            self.states()

    def test_disagreement_survives_order_and_majority_and_blocks_only_its_branch(self):
        self.doc.update(recommend_when={"retire": "met"}, recommendation="Remove the writer.",
                        why="Every reader passed.")
        self.checks[3]["needs"] = ["read"]
        proof = dict(self.checks[0]["evidence"], revision="file-A")
        self.checks[3]["evidence"] = dict(proof, inputs={"read": "file-A"})
        observations = [dict(proof, source="CI", finding="Every field matched."),
                        dict(proof, source="Replay", finding="All fields present."),
                        dict(proof, source="Reader", finding="Lost & <missing>.", result="failed")]
        for order in permutations(observations):
            self.checks[1]["evidence"] = list(order)
            view = decision_view.project(self.doc, self.now)
            self.assertEqual({r["id"]: r["state"] for r in view["checks"]},
                             dict(write="met", read="conflict", retire="waiting", restore="open"))
            self.assertIsNone(view["recommendation"])
            self.assertCountEqual(view["next"], [self.checks[i]["next"] for i in (1, 2)])
            page = decision_view.render(self.doc, view)
            self.assertNotIn("Remove the writer.", page)
            self.assertNotIn("Every reader passed.", page)
            top = page.split("</header>")[0]
            self.assertIn("Lost &amp; &lt;missing&gt;.", top)
            self.assertIn("Every field matched.", top)
        self.doc.update(recommend_when={"write": "met"}, recommendation="Keep testing the reader.")
        self.assertEqual(decision_view.project(self.doc, self.now)["recommendation"], self.doc["recommendation"])

    def test_filter_mismatched_inputs_expiry_and_target_before_comparing(self):
        writer = self.checks[0]["evidence"]
        writer["revision"] = "export-X"
        matched = dict(writer, inputs={"write": "export-X"}, finding="Recovered X")
        wrong = dict(matched, result="failed", inputs={"write": "export-Y"})
        self.checks[1]["evidence"] = [wrong]
        self.assertEqual(self.states()[0]["read"], "stale")
        self.checks[1]["evidence"].extend([matched, dict(matched, result="failed", target="other"),
                                           dict(matched, result="failed", valid_until="2026-01-14T00:00:00Z")])
        self.assertEqual(self.states()[0]["read"], "met")
        writer["revision"] = "export-Y"
        self.assertEqual(self.states()[0]["read"], "failed")

    def test_mixed_revisions_require_a_selection_even_when_both_pass(self):
        writer = self.checks[0]
        latest = dict(writer["evidence"], revision="A")
        earlier = dict(latest, revision="B", observed_at="2026-01-09T00:00:00Z")
        self.checks[1]["evidence"] = dict(latest, inputs={"write": "A"})
        for proofs in ([latest, earlier], [earlier, latest]):
            writer.pop("revision", None)
            writer["evidence"] = proofs
            self.assertEqual(self.states()[0], dict(write="stale", read="waiting", retire="waiting", restore="open"))
            writer["revision"] = "B"
            self.assertEqual(self.states()[0]["read"], "stale")
            writer["revision"] = "A"
            self.assertEqual(self.states()[0]["read"], "met")
        for invalid in ([], [latest, None], [dict(latest, result="conflict")]):
            writer["evidence"] = invalid
            with self.assertRaises(ValueError):
                self.states()

    def test_time_cannot_choose_between_revisions_or_retarget_advice(self):
        writer, reader = self.checks[:2]
        a = dict(writer["evidence"], revision="A")
        b = dict(a, revision="B")
        writer["evidence"] = [a, dict(b, result="failed", valid_until="2026-01-14T00:00:00Z")]
        self.assertEqual(self.states()[0]["write"], "stale")
        writer.update(revision="B", evidence=[a, b])
        reader.update(revision="B", evidence=[dict(a, result="failed", inputs={"write": "A"}),
                                              dict(b, inputs={"write": "B"})])
        self.doc.update(recommendation="Send package A.", why="A passed.", recommend_when={"read": "met"})
        for bindings in (None, {"write": "A", "read": "A"}, {"read": "B"}):
            if bindings is not None:
                self.doc["recommend_for"] = bindings
            view = decision_view.project(self.doc, self.now)
            self.assertIsNone(view["recommendation"])
            self.assertEqual(self.states()[0]["read"], "met")
            self.assertNotIn("A passed.", decision_view.render(self.doc, view))
        self.doc.update(recommend_for={"write": "B", "read": "B"}, recommendation="Send B.", why="B passed.")
        self.assertEqual(decision_view.project(self.doc, self.now)["recommendation"], "Send B.")

    def test_unversioned_intermediate_preserves_upstream_identity(self):
        writer, reader, _, retire = self.checks
        proof = writer["evidence"]
        writer.update(revision="A", evidence=[dict(proof, revision=k) for k in "AB"])
        reader["evidence"] = [dict(proof, inputs={"write": k}) for k in "AB"]
        retire.update(needs=["read"], evidence=dict(proof, observed_at="2026-01-13T11:00:00Z"))
        self.assertEqual(self.states()[0]["retire"], "stale")
        retire["evidence"]["inputs"] = {"write": "A"}
        self.assertEqual(self.states()[0]["retire"], "met")
        writer["revision"] = "B"
        self.assertEqual(self.states()[0], dict(write="met", read="met", retire="stale", restore="open"))
        retire["evidence"]["inputs"] = {"write": "B"}
        self.assertEqual(self.states()[0]["retire"], "met")

    def test_duplicate_evidence_fields_are_not_last_write_wins(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "input.json"
            path.write_text(json.dumps(self.doc).replace('"result": "met"', '"result":"failed","result":"met"'))
            proc = subprocess.run([sys.executable, "-B", decision_view.__file__, path],
                                  capture_output=True, text=True)
            self.assertEqual(proc.returncode, 1)
            self.assertIn("Duplicate", proc.stderr)
            self.assertFalse(proc.stdout)

    def test_unrelated_check_keeps_its_own_target_and_cannot_revive_a_stale_claim(self):
        self.checks[2].update(target="archive", evidence=dict(self.checks[0]["evidence"], target="archive"))
        self.doc["target"] = "new release"
        self.assertEqual(self.states()[0]["restore"], "met")
        self.assertIsNone(decision_view.project(self.doc, self.now)["recommendation"])
        self.doc["recommend_when"] = {"missing": "met"}
        with self.assertRaisesRegex(ValueError, "recommend_when"):
            self.states()

    def test_crossing_the_decision_boundary_hides_both_advice_and_rationale(self):
        self.doc.pop("recommend_when")
        self.doc.update(recommendation="Retire now.", why="All readers passed.")
        for item in self.checks[1:]:
            item["evidence"] = self.checks[0]["evidence"].copy()
        self.assertEqual(decision_view.project(self.doc, self.now)["recommendation"], "Retire now.")
        self.checks[1]["evidence"]["result"] = "failed"
        view = decision_view.project(self.doc, self.now)
        self.assertIsNone(view["recommendation"])
        page = decision_view.render(self.doc, view)
        self.assertNotIn("Retire now.", page)
        self.assertNotIn("All readers passed.", page)
        self.assertIn("Reader compatibility: Failed", page)
        self.doc.update(recommendation="Keep the old format.", why="The oldest reader failed.",
                        recommend_when={"read": "failed"})
        self.assertEqual(decision_view.project(self.doc, self.now)["recommendation"], "Keep the old format.")
        self.checks[1]["evidence"]["result"] = "met"
        updated = decision_view.project(self.doc, self.now)
        self.assertIsNone(updated["recommendation"])
        self.assertNotIn("All listed conditions are met", decision_view.render(self.doc, updated))

    def test_neutral_html_keeps_evidence_behind_the_decision(self):
        self.doc["lang"] = "zh"
        self.checks[0]["evidence"]["source"] = "<em>run-7</em>"
        html = decision_view.render(self.doc, decision_view.project(self.doc, self.now))
        self.assertNotIn("<em>run-7", html)
        self.assertLess(html.index(self.doc["recommendation"]), html.index("<details>"))
        self.assertLess(html.index("<details>"), html.index("&lt;em&gt;run-7"))


class TestAdoption(unittest.TestCase):
    def test_only_complete_shipped_routes_lose_generic_pins(self):
        preset = json.loads((ROOT / "core/models.default.json").read_text())
        v2 = json.loads((ROOT / "tests/fixtures/v2.2/split-eng.json").read_text())
        for name in ("editorial-designer", "general-purpose"):
            v2["subagents"]["agents"][name].update(model="gemini-4-neon", effortLevel="high")
        with tempfile.TemporaryDirectory() as home:
            settings = Path(home) / "settings.json"
            for custom in (False, True):
                before = copy.deepcopy(v2)
                if custom:
                    before["subagents"]["agents"]["explore"]["model"] = "inherit"
                settings.write_text(json.dumps(before))
                set_models.apply_preset(settings, preset, adopt_legacy=True)
                actual = json.loads(settings.read_text())["subagents"]["agents"]
                expected = before if custom else preset
                self.assertEqual(actual, expected["subagents"]["agents"])
                status = set_models.detect_status(settings, set_models.discover_presets())
                self.assertEqual(status["active_preset"], "custom" if custom else "balanced")
                if custom:
                    self.assertIn("explore.model=inherit", " ".join(status["diffs_from_closest"]))
                self.assertFalse(set_models.apply_preset(settings, preset, adopt_legacy=True)[0])

    def test_effective_chief_uses_settings_and_environment_without_rewriting_them(self):
        with patch.dict(os.environ, AGENT_OS_PRINCIPAL_MODEL=""):
            self.assertEqual(set_models.chief_defaults({"model": "user-choice"})["model"], "user-choice")
            os.environ["AGENT_OS_PRINCIPAL_MODEL"] = "temporary"
            self.assertEqual(set_models.chief_defaults({"model": "user-choice"})["model"], "temporary")

    def test_invalid_settings_do_not_replace_an_existing_installation(self):
        with tempfile.TemporaryDirectory() as home:
            cp = Path(home) / ".copilot"
            role = cp / "agents/deep-builder.agent.md"
            role.parent.mkdir(parents=True)
            role.write_text("local role")
            (cp / "settings.json").write_text("{invalid")
            result = subprocess.run([sys.executable, "-B", ROOT / "scripts/install_payload.py",
                                     "--target-home", home, "--copilot-home", cp], capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(role.read_text(), "local role")
            self.assertFalse((cp / "hooks").exists())
