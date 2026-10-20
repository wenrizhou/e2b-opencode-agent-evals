"""Focused report: attribution, provenance, literal evidence and safe HTML."""

import copy
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from export_model_report import aggregate_reasons, build_model_report, load_run, outcome_for, reason_index, render_report


class ModelReportTests(unittest.TestCase):
    def setUp(self):
        self.battle = dict(uid="b1", task_id="t1", model_a="A", model_b="B",
                           outcome="A比B好", decided_by="judge")
        self.selected = {name: {"t1": {"file": name+".json"}} for name in ("A", "B")}
        self.evidence = dict(battle_uid="b1", task_id="t1", model_a="A", model_b="B",
                             run_a="A.json", run_b="B.json", original_reason="B missed the file.",
                             result=dict(valid=True, mentions=[dict(category="artifact_problem", quote="missed the file")]))
        self.metrics = dict(models={"A": {"loss_reasons": {"evidence": []}},
                                   "B": {"loss_reasons": {"evidence": [self.evidence]}}})

    def test_b_side_outcomes_are_inverted_but_ties_are_not(self):
        self.assertEqual(outcome_for(self.battle, "A"), "win")
        self.assertEqual(outcome_for(self.battle, "B"), "loss")
        for raw, expected in [("A和B都好", "both_good"), ("A和B都不好", "both_bad")]:
            self.assertEqual(outcome_for(dict(self.battle, outcome=raw), "B"), expected)
        with self.assertRaises(ValueError):
            outcome_for(self.battle, "C")

    def test_winning_view_counts_opponent_defects_only(self):
        index = reason_index(self.metrics, {"b1": self.battle}, self.selected)
        result = aggregate_reasons([self.battle], index, "A", "win")
        self.assertEqual(result["categories"], {"artifact_problem": 1})
        self.assertEqual(result["valid"], 1)
        self.assertEqual(aggregate_reasons([self.battle], index, "A", "loss")["valid"], 0)

    def test_wrong_loser_or_selected_run_is_rejected(self):
        wrong = copy.deepcopy(self.metrics)
        wrong["models"]["A"]["loss_reasons"]["evidence"] = wrong["models"]["B"]["loss_reasons"].pop("evidence")
        with self.assertRaisesRegex(ValueError, "wrong loser"):
            reason_index(wrong, {"b1": self.battle}, self.selected)
        self.evidence["run_b"] = "retry.json"
        with self.assertRaisesRegex(ValueError, "selected runs"):
            reason_index(self.metrics, {"b1": self.battle}, self.selected)

    def test_invalid_quote_is_rejected(self):
        self.evidence["result"]["mentions"][0]["quote"] = "invented evidence"
        with self.assertRaisesRegex(ValueError, "verbatim"):
            reason_index(self.metrics, {"b1": self.battle}, self.selected)

    def test_automatic_wins_do_not_enter_reason_denominator(self):
        index = reason_index(self.metrics, {"b1": self.battle}, self.selected)
        automatic = dict(self.battle, uid="b2", task_id="t2", decided_by="failure_routing")
        result = aggregate_reasons([self.battle, automatic], index, "A", "win")
        self.assertEqual((result["total"], result["valid"], result["automatic"]), (2, 1, 1))

    def test_changed_trajectory_is_rejected(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root)/"run.json"
            path.write_text('{"value": 1}')
            run = dict(file=path.name, path=str(path), sha256=hashlib.sha256(path.read_bytes()).hexdigest())
            self.assertEqual(load_run(run), {"value": 1})
            path.write_text('{"value": 2}')
            with self.assertRaisesRegex(ValueError, "hash"):
                load_run(run)

    def test_trajectory_markup_cannot_escape_embedded_json(self):
        payload = dict(value='</script><script>alert("x")</script>', model="A&B")
        html = render_report(payload)
        embedded = html.split('<script id="data" type="application/json">')[1].split('</script>')[0]
        self.assertEqual(json.loads(embedded), payload)
        self.assertNotIn(payload["value"], html)

    def test_classification_taxonomy_requires_classified_tasks(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "spec.json"
            path.write_text(json.dumps(dict(classification_taxonomy="taxonomy.json")))
            with self.assertRaisesRegex(ValueError, "requires classification_tasks"):
                build_model_report(path)


if __name__ == "__main__":
    unittest.main()
