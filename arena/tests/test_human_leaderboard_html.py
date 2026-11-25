"""Human boards retain the shared ranking UI with explicit human provenance."""

import copy
import hashlib
import importlib
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch


ARENA = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ARENA))
exporter = importlib.import_module("export_html")


class HumanLeaderboardHtmlTests(unittest.TestCase):
    def setUp(self):
        self.ruler = dict(judge_model="human", prompt_sha256=None,
                          criteria_mode="human_annotation", human_protocol_sha256="a" * 64,
                          human_source_sha256="b" * 64, human_source_field="最终结果")
        self.records = [dict(uid=str(i), task_id=str(i), model_a="Alpha", model_b="Beta",
                             outcome=outcome, decided_by="human", rubric_draft=None,
                             **self.ruler)
                        for i, outcome in enumerate(["A比B好", "B比A好", "A和B都好", "A和B都不好"])]
        self.pool = SimpleNamespace(records=self.records, ruler=self.ruler, source_kind="human",
                                    sources=[dict(path="/tmp/human-battles.jsonl", sha256="c" * 64)])
        self.report = dict(schema_version="agent_arena_leaderboard.v1", rows_fit=[
            dict(model=name, r_i=rating, rawRank_i=i, r_lower_i=900, r_upper_i=1100,
                 CIWidth_i=200, rankSpread_i=[1, 2], N_vote_i=4, status_i="observing",
                 listing_reasons=["insufficient_votes"])
            for i, (name, rating) in enumerate([("Alpha", 1020), ("Beta", 980)], 1)],
            metadata=dict(generated_at="2026-10-29T00:00:00+00:00", models=["Alpha", "Beta"],
                          battle_count=4, task_count=4, ruler=copy.deepcopy(self.ruler),
                          rating_source="human", human_annotation=dict(source_file="/tmp/human.json",
                              source_sha256="b" * 64, protocol_sha256="a" * 64, source_field="最终结果"),
                          battle_pool_sha256=hashlib.sha256(json.dumps(self.records, sort_keys=True).encode()).hexdigest(),
                          engine_config=dict(significance_level=0.05), fit_warnings=[]),
            publication=dict(ready=False, reasons=["human_annotations_provisional"]))
        self.pool.human_annotation = copy.deepcopy(self.report["metadata"]["human_annotation"])

    def data(self):
        with patch.object(exporter, "load_pool", return_value=self.pool):
            return exporter.build_data(self.report, [Path("/tmp/human-battles.jsonl")],
                                       version="human-v1", label="人工整体评价")

    def test_human_counts_and_orientation_are_preserved(self):
        data = self.data()
        self.assertEqual(data["rating_source"], "human")
        self.assertEqual(data["summary"]["decided_by"], {"human": 4})
        self.assertEqual(data["matrix"][0][1], [1, 1, 1, 1])
        self.assertEqual(data["metadata"]["ruler"], self.ruler)

    def test_human_provenance_must_match_complete_ruler(self):
        self.report["metadata"]["ruler"]["human_protocol_sha256"] = "d" * 64
        with self.assertRaisesRegex(ValueError, "metadata.*match"):
            self.data()

    def test_human_pool_cannot_be_exported_as_machine_board(self):
        del self.report["metadata"]["rating_source"]
        with self.assertRaisesRegex(ValueError, "rating source"):
            self.data()

    def test_human_source_provenance_cannot_be_relabelled(self):
        self.report["metadata"]["human_annotation"]["source_file"] = "/tmp/other.json"
        with self.assertRaisesRegex(ValueError, "provenance"):
            self.data()

    def test_human_page_omits_unavailable_sections_and_report_link(self):
        data = self.data()
        html = exporter.render_html(data)
        self.assertIn("<title>人评榜单</title>", html)
        self.assertIn("<h1>人评榜单</h1>", html)
        for token in ('id="model-report-link"', 'id="diagnostics-title"', 'id="mpick"',
                      'id="diag-scope"', "__PAGE_TITLE__", "__DIAGNOSTICS_", "__DIMENSION_SECTION__"):
            self.assertNotIn(token, html)
        embedded = json.loads(html.split('<script id="data" type="application/json">')[1].split('</script>')[0])
        self.assertIsNone(embedded["metadata"]["ruler"]["prompt_sha256"])
        self.assertEqual(embedded["metadata"]["human_annotation"]["source_file"], "/tmp/human.json")
        self.assertIn("if(IS_HUMAN)return", html)

    def test_human_page_retains_dimensions_when_attached(self):
        data = self.data()
        data["dimensions"] = {"dimensions": [{"code": "C1"}]}
        html = exporter.render_html(data)
        self.assertIn('id="dimensions"', html)
        self.assertIn("分维度榜单", html)
        self.assertNotIn('id="diagnostics-title"', html)
        self.assertNotIn('id="model-report-link"', html)


if __name__ == "__main__":
    unittest.main()
