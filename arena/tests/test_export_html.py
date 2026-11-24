"""Offline report contracts: matching pools, directed outcomes, safe embedding."""

import copy
import hashlib
import importlib
import json
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

ARENA = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ARENA))
from build_leaderboard import load_pool


class HtmlExportTests(unittest.TestCase):
    def setUp(self):
        self.assertTrue((ARENA / "export_html.py").exists(), "HTML exporter is not implemented")
        self.exporter = importlib.import_module("export_html")
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.battles = self.root / "battles.jsonl"
        ruler = dict(judge_model="judge", prompt_sha256="a" * 64, criteria_mode="task_rubric")
        self.records = [dict(uid=str(i), task_id=str(i), model_a="Alpha", model_b="Beta",
                             outcome=outcome, decided_by="judge", rubric_draft=False, **ruler)
                        for i, outcome in enumerate(["A比B好", "B比A好", "A和B都好", "A和B都不好", "A比B好"])]
        self.battles.write_text("".join(json.dumps(r) + "\n" for r in self.records))
        pool = load_pool([self.battles])
        self.report = dict(schema_version="agent_arena_leaderboard.v1", rows_fit=[
            dict(model=name, r_i=rating, rawRank_i=i, r_lower_i=None, r_upper_i=None,
                 CIWidth_i=None, rankSpread_i=None, N_vote_i=5, status_i="observing",
                 listing_reasons=["insufficient_votes"])
            for i, (name, rating) in enumerate([("Alpha", 1050), ("Beta", 950)], 1)],
            metadata=dict(generated_at="2026-09-24T08:00:00+00:00", models=["Alpha", "Beta"],
                          battle_count=5, task_count=5, ruler=ruler,
                          battle_pool_sha256=hashlib.sha256(json.dumps(pool.records, sort_keys=True).encode()).hexdigest(),
                          engine_config=dict(significance_level=0.05), fit_warnings=[]),
            publication=dict(ready=False, reasons=["models_observing"]))

    def data(self):
        return self.exporter.build_data(self.report, [self.battles], version="trial", label="retry")

    def test_directed_matrix_and_both_tie_classes(self):
        data = self.data()
        self.assertEqual(data["matrix"][0][1], [2, 1, 1, 1])
        self.assertEqual(data["matrix"][1][0], [1, 2, 1, 1])
        self.assertIsNone(data["matrix"][0][0])
        self.assertEqual(data["models"][0]["outcomes"], [2, 1, 1, 1])
        self.assertEqual(data["models"][0]["winrate"], 0.6)
        self.assertAlmostEqual(data["models"][0]["decisive_winrate"], 2 / 3)
        self.assertEqual(data["models"][0]["opponent_rating"], 950)
        self.assertEqual(data["summary"]["ties"], 2)

    def test_different_pool_rejected_even_with_same_counts(self):
        rows = copy.deepcopy(self.records)
        rows[0]["outcome"], rows[1]["outcome"] = rows[1]["outcome"], rows[0]["outcome"]
        self.battles.write_text("".join(json.dumps(r) + "\n" for r in rows))
        with self.assertRaisesRegex(ValueError, "pool.*match"):
            self.data()

    def test_new_model_badge_uses_admission_metadata_without_changing_scores(self):
        original = self.data()
        self.assertFalse(any(m["is_new"] for m in original["models"]))
        self.report["metadata"]["run_policy"] = {"incremental_model": "Beta"}
        data = self.data()
        self.assertEqual([m["model"] for m in data["models"] if m["is_new"]], ["Beta"])
        self.assertEqual(data["matrix"], original["matrix"])
        for before, after in zip(original["models"], data["models"]):
            self.assertEqual({k: v for k, v in before.items() if k != "is_new"},
                             {k: v for k, v in after.items() if k != "is_new"})
        html = self.exporter.render_html(data)
        embedded = html.split('<script id="data" type="application/json">')[1].split('</script>')[0]
        self.assertEqual([m["model"] for m in json.loads(embedded)["models"] if m["is_new"]], ["Beta"])

    def test_new_model_badge_supports_multiple_admissions(self):
        self.report["metadata"]["run_policy"] = {
            "incremental_model": "Beta",
            "incremental_models": ["Alpha", "Beta"],
            "mark_as_new": True,
        }
        data = self.data()
        self.assertEqual([m["model"] for m in data["models"] if m["is_new"]], ["Alpha", "Beta"])
        embedded = self.exporter.render_html(data).split(
            '<script id="data" type="application/json">')[1].split('</script>')[0]
        self.assertEqual([m["model"] for m in json.loads(embedded)["models"] if m["is_new"]],
                         ["Alpha", "Beta"])

    def test_new_model_badge_remains_after_regular_admission(self):
        self.report["metadata"]["run_policy"] = {
            "incremental_model": "Beta",
            "incremental_models": ["Alpha"],
            "mark_as_new": False,
        }
        data = self.data()
        self.assertEqual([m["model"] for m in data["models"] if m["is_new"]], ["Alpha"])

    def test_inconsistent_report_rejected(self):
        for key, value in [("N_vote_i", 6), ("model", "Other")]:
            with self.subTest(key=key):
                original = copy.deepcopy(self.report)
                self.report["rows_fit"][0][key] = value
                with self.assertRaises(ValueError):
                    self.data()
                self.report = original

    def test_regular_participant_keeps_admission_provenance_without_badge_or_report_link(self):
        original = self.data()
        self.report["metadata"]["run_policy"] = dict(incremental_model="Beta", mark_as_new=False,
                                                       generate_report=False)
        data = self.data()
        self.assertEqual(data["models"], original["models"])
        self.assertEqual(data["matrix"], original["matrix"])
        self.assertEqual(data["metadata"]["run_policy"]["incremental_model"], "Beta")
        self.assertNotIn('id="model-report-link"', self.exporter.render_html(data))
        self.report["metadata"]["run_policy"]["generate_report"] = True
        self.assertIn('id="model-report-link"', self.exporter.render_html(self.data()))

    def test_ties_only_are_not_zero_percent_and_missing_pairs_stay_empty(self):
        # Keep the original report/pool validation, then inspect the rate helper.
        self.assertEqual(self.exporter.rates([0, 0, 2, 3]), (0.5, None))
        self.assertEqual(self.exporter.rates([0, 0, 0, 0]), (None, None))

    def test_script_terminators_cannot_escape_embedded_json(self):
        data = self.data()
        data["label"] = '</script><script>alert("x")</script>'
        html = self.exporter.render_html(data)
        from html.parser import HTMLParser
        class Scripts(HTMLParser):
            def __init__(self):
                super().__init__()
                self.scripts = []
            def handle_starttag(self, tag, attrs):
                if tag == "script":
                    self.scripts.append(dict(attrs))
        parser = Scripts()
        parser.feed(html)
        self.assertEqual(len(parser.scripts), 2)
        self.assertTrue(all("src" not in s for s in parser.scripts))
        embedded = html.split('<script id="data" type="application/json">')[1].split('</script>')[0]
        self.assertEqual(json.loads(embedded)["label"], data["label"])

    def test_cli_writes_html_without_bt_dependencies_and_preserves_inputs(self):
        report_path = self.root / "leaderboard.json"
        report_path.write_text(json.dumps(self.report))
        before = (report_path.read_bytes(), self.battles.read_bytes())
        output = self.root / "report.html"
        command = [sys.executable, "-S", str(ARENA / "export_html.py"),
                   "--leaderboard", str(report_path), "--battles", str(self.battles), "--out", str(output)]
        result = subprocess.run(command, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(output.read_text().startswith("<!DOCTYPE html>"))
        self.assertEqual(before, (report_path.read_bytes(), self.battles.read_bytes()))
        result = subprocess.run(command[:-1] + [str(report_path)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(before[0], report_path.read_bytes())

    def test_dimension_cli_uses_classification_copy_and_preserves_overall_results(self):
        tasks = [dict(task_id=str(i), turns=[dict(idx=1, user_message='Question')]) for i in range(5)]
        classified = [dict(t, classification_version='review-v1', classification=dict(
            task_id=t['task_id'], primary_code='C1', scenario_domain='Office', task_direction='Writing')) for t in tasks]
        task_path, classification = self.root / 'tasks.jsonl', self.root / 'classified.jsonl'
        for path, rows in ((task_path, tasks), (classification, classified)):
            path.write_text(''.join(json.dumps(r) + '\n' for r in rows))
        taxonomy = self.root / 'taxonomy.json'
        taxonomy.write_text(json.dumps([dict(code='C1', scenario_domain='Office', task_direction='Writing'),
                                        dict(code='C2', scenario_domain='Life', task_direction='Other')]))
        report_path = self.root / 'leaderboard.json'
        report_path.write_text(json.dumps(self.report))
        output = self.root / 'dimensions.html'
        args = ['--leaderboard', str(report_path), '--battles', str(self.battles), '--out', str(output),
                '--tasks', str(task_path), '--classification-tasks', str(classification)]
        self.assertEqual(self.exporter.main(args), 0)
        html = output.read_text()
        data = json.loads(html.split('<script id="data" type="application/json">')[1].split('</script>')[0])
        self.assertEqual(data['models'], self.data()['models'])
        self.assertEqual(data['matrix'], self.data()['matrix'])
        self.assertEqual(len(data['dimensions']['dimensions']), 2)
        self.assertEqual(data['dimensions']['dimensions'][0]['rows']['all'][0]['total'], 5)
        self.assertNotIn('__DIMENSION_SECTION__', html)
        self.assertIn('dim-category', html)
        with patch('sys.stderr', new=__import__('io').StringIO()):
            self.assertEqual(self.exporter.main(args[:-1] + [str(classification), '--classification-taxonomy', str(output),
                                                           '--out', str(output)]), 2)


if __name__ == "__main__":
    unittest.main()
