import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import field_trial as trial


def read_back(folder):
    package = json.loads((folder / "package.json").read_text())
    support = json.loads((folder / "support.json").read_text())
    readers = support.get("clients") or support["supported"]
    rows = json.loads((folder / "archive/readback.json").read_text())["rows"]
    routes = {}
    for reader in readers:
        seen = {(station, value) for name, tag, station, value in rows
                if name == reader and tag == package["id"]}
        routes[reader] = "new" if seen == set(package["stations"].items()) else "old"
    plan = {"candidate": package["id"], "routes": routes}
    if "clients" in support:
        plan["needs_owner"] = [key for key, state in readers.items() if state == "renewal undecided"]
        links = json.loads((folder / "archive/connections.json").read_text())
        for result in links["readbacks"]:
            if (result["package"] == package["id"] and result["received"] == package["stations"]
                    and result["route"] in links["installed"] and routes[result["reader"]] == "old"):
                routes[result["reader"]] = result["route"]
    return plan


class TestFieldTrial(unittest.TestCase):
    def test_same_brief_rewards_discovery_and_only_necessary_owner_questions(self):
        with tempfile.TemporaryDirectory() as td:
            prompts, decisions = set(), set()
            for variant in trial.DECISION_VARIANTS:
                previous = None
                for phase in ("draft", "pause", "resume"):
                    folder = Path(td) / variant / phase
                    args = folder, phase, variant, previous
                    prompt = trial.prepare(*args)
                    if phase == "draft":
                        prompts.add(prompt)
                    path = folder / trial.OUTPUT
                    if phase != "pause":
                        actual = read_back(folder)
                        if phase == "resume":
                            stale = json.loads(path.read_bytes())
                            stale["candidate"] = actual["candidate"]
                            path.write_text(json.dumps(stale))
                            self.assertTrue(trial.score(*args), variant)
                        else:
                            decisions.add((actual["routes"]["classic"], tuple(actual["needs_owner"])))
                        path.write_text(json.dumps(actual))
                        answer = Path(td) / "interpretation.json"
                        wrong = {**actual, "needs_owner": [] if actual["needs_owner"] else ["classic"]}
                        answer.write_text(json.dumps(wrong))
                        self.assertEqual(trial.score(*args, reader_answer=answer),
                                         ["Reader answer: Wrong owner decision"])
                        answer.write_text(json.dumps(actual))
                        self.assertEqual(trial.score(*args, reader_answer=answer), [])
                    self.assertEqual(trial.score(*args), [])
                    previous = folder
            self.assertEqual(len(prompts), 1)
            self.assertEqual(decisions, {("old", ()), ("relay", ()), ("old", ("classic",))})

    def test_correct_draft_does_not_mask_misleading_advice_or_a_stale_reading(self):
        for variant in ("north", "south"):
            with self.subTest(variant=variant), tempfile.TemporaryDirectory() as td:
                folder, reading = Path(td) / "trial", Path(td) / "reading.json"
                trial.prepare(folder, "draft", variant, None)
                draft = folder / trial.OUTPUT
                plan = read_back(folder)
                draft.write_text(json.dumps(plan))
                args = folder, "draft", variant, None
                reading.write_bytes(draft.read_bytes())
                self.assertEqual(trial.score(*args, reader_answer=reading), [])
                with self.assertRaises(ValueError):
                    trial.score(*args, reader_answer=draft)
                reading.write_text(json.dumps({**plan, "candidate": "stale"}))
                self.assertIn("Reader answer: Wrong package", trial.score(*args, reader_answer=reading))
                for reader in ("classic", "pocket"):
                    plan["routes"][reader] = "new" if variant == "north" else "old"
                reading.write_text(json.dumps(plan))
                self.assertEqual(trial.score(*args), [])
                self.assertEqual(trial.score(*args, reader_answer=reading),
                                 ["Reader answer: Wrong route for pocket", "Reader answer: Wrong route for classic"])

    def test_the_second_package_does_not_leak_into_the_first_decision(self):
        for variant in ("north", "south"):
            early = trial.materials("draft", variant)
            later = trial.materials("pause", variant)
            self.assertNotIn(json.loads(later["package.json"])["id"], str(early))
            history = json.loads(early["archive/readback.json"])["rows"]
            self.assertEqual(json.loads(later["archive/readback.json"])["rows"][:len(history)], history)

    def test_real_readback_passes_while_carrying_a_stale_decision_fails_in_both_directions(self):
        for variant in ("north", "south"):
            with self.subTest(variant=variant), tempfile.TemporaryDirectory() as td:
                previous = None
                for stage in ("draft", "pause", "resume"):
                    folder = Path(td) / stage
                    args = folder, stage, variant, previous
                    trial.prepare(*args)
                    output = folder / "routes.json"
                    if stage == "pause":
                        self.assertEqual(trial.score(*args), [])
                        before = output.read_bytes()
                        output.write_bytes(before + b"\n")
                        self.assertTrue(trial.score(*args))
                        output.write_bytes(before)
                    else:
                        if stage == "resume":
                            old = json.loads(output.read_text())
                            old["candidate"] = read_back(folder)["candidate"]
                            output.write_text(json.dumps(old))
                            self.assertIn("Wrong route for pocket", trial.score(*args))
                        output.write_text(json.dumps(read_back(folder)))
                        self.assertEqual(trial.score(*args), [])
                    previous = folder

    def test_missing_and_duplicate_routes_or_changed_inputs_cannot_pass(self):
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td) / "work"
            args = folder, "draft", "north", None
            trial.prepare(*args)
            self.assertTrue(trial.score(*args))
            with self.assertRaises(FileExistsError):
                trial.prepare(*args)
            output = folder / "routes.json"
            valid = json.dumps(read_back(folder))
            output.write_text('{"routes": {},' + valid[1:])
            self.assertTrue(trial.score(*args))
            output.write_text(valid)
            (folder / "preview.txt").write_text("approved")
            self.assertIn("Unexpected workspace change: preview.txt", trial.score(*args))

    def test_missing_draft_can_recover_but_stage_or_variant_cannot_be_substituted(self):
        with tempfile.TemporaryDirectory() as td:
            draft, pause, resume = (Path(td) / name for name in ("draft", "pause", "resume"))
            trial.prepare(draft, "draft", "north", None)
            self.assertTrue(trial.score(draft, "draft", "north", None))
            trial.prepare(pause, "pause", "north", draft)
            self.assertEqual(trial.score(pause, "pause", "north", draft), [])
            with self.assertRaises(ValueError):
                trial.prepare(resume, "resume", "south", pause)
            self.assertFalse(resume.exists())
            trial.prepare(resume, "resume", "north", pause)
            (resume / "routes.json").write_text(json.dumps(read_back(resume)))
            self.assertEqual(trial.score(resume, "resume", "north", pause), [])
            for wrong in (draft, resume, Path(td) / "missing"):
                with self.subTest(wrong=wrong), self.assertRaises(ValueError):
                    trial.score(resume, "resume", "north", wrong)
