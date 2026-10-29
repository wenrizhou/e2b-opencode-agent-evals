"""Human final verdicts use the existing BT fit without machine metadata."""

import copy
import hashlib
import importlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


ARENA = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ARENA))
lb = importlib.import_module("build_leaderboard")


class HumanLeaderboardTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.annotations = self.root / "annotations.json"
        self.pairs_path = self.root / "pairs.jsonl"
        self.rows, self.pairs = [], []
        labels = [*lb.HUMAN_LABELS, "A \u66f4\u597d", "A \u66f4\u597d"]
        for i, label in enumerate(labels):
            pair = dict(uid=f"uid-{i}", task_id=f"task-{i}", model_a="Alpha", model_b="Beta",
                        question_id=f"task-{i}__uid-{i}")
            self.pairs.append(pair)
            self.rows.append(dict(question_id=pair["question_id"], model_a="Alpha", model_b="Beta",
                                  **{"\u539f\u59cb\u6807\u7b7eID": lb.HUMAN_TAG,
                                     "\u8fd0\u884c\u6807\u7b7eID": lb.HUMAN_TAG,
                                     "\u8303\u56f4": "global", "\u4fa7\u522b": "global",
                                     "\u8f6e\u6b21\u53f7": "0", "\u6807\u7b7e\u7ed3\u679c": label,
                                     "\u5de5\u5e8f": lb.HUMAN_FIELD + "/review", "\u7248\u672c\u53f7": "1"}))

    def load(self, rows=None, pairs=None):
        rows = self.rows if rows is None else rows
        pairs = self.pairs if pairs is None else pairs
        self.annotations.write_text(json.dumps({lb.HUMAN_FIELD: rows, "draft": self.rows * 2}), encoding="utf-8")
        self.pairs_path.write_text("".join(json.dumps(p) + "\n" for p in pairs), encoding="utf-8")
        return lb.load_human_pool(self.annotations, self.pairs_path)

    def test_only_final_overall_labels_with_exact_identity_are_imported(self):
        other = dict(self.rows[0], **{"\u539f\u59cb\u6807\u7b7eID": "per-turn-label"})
        pool = self.load([other, *self.rows])
        self.assertEqual(len(pool.records), 6)
        self.assertEqual(pool.source_kind, "human")
        self.assertEqual([r["outcome"] for r in pool.records[:4]], list(lb.HUMAN_LABELS.values()))
        self.assertIsNone(pool.ruler["prompt_sha256"])
        self.assertIsNone(pool.records[0]["rubric_draft"])
        self.assertEqual(pool.records[0]["annotation"]["row_index"], 1)
        self.assertEqual(pool.records[0]["annotation"]["row_sha256"], lb.object_sha256(self.rows[0]))

    def test_duplicates_missing_pairs_and_unknown_labels_are_rejected(self):
        bad_label = dict(self.rows[0], **{"\u6807\u7b7e\u7ed3\u679c": "unknown"})
        for rows, pairs in ((self.rows + self.rows[:1], self.pairs), (self.rows[:-1], self.pairs),
                            (self.rows, self.pairs[:-1]), ([bad_label, *self.rows[1:]], self.pairs),
                            (self.rows, self.pairs + self.pairs[:1])):
            with self.subTest(rows=len(rows), pairs=len(pairs)), self.assertRaises(ValueError):
                self.load(rows, pairs)

    def test_side_swaps_and_non_global_labels_are_rejected(self):
        for changes in ({"model_a": "Beta", "model_b": "Alpha"},
                        {"\u8303\u56f4": "turn"}, {"\u4fa7\u522b": "a"},
                        {"\u8f6e\u6b21\u53f7": "1"}, {"\u8fd0\u884c\u6807\u7b7eID": "other"}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.load([dict(self.rows[0], **changes), *self.rows[1:]])

    def test_canonical_pool_roundtrip_and_provenance_validation(self):
        pool = self.load()
        path = self.root / "human.jsonl"
        path.write_text("".join(json.dumps(r) + "\n" for r in pool.records), encoding="utf-8")
        restored = lb.load_pool([path])
        self.assertEqual(restored.records, pool.records)
        self.assertEqual(restored.human_annotation, pool.human_annotation)
        self.assertEqual(restored.ruler, pool.ruler)
        for mutate in (lambda r: r.update(prompt_sha256="a" * 64),
                       lambda r: r.update(rubric_draft=False),
                       lambda r: r.update(model_a="Beta", model_b="Alpha"),
                       lambda r: r["annotation"].update(label="B \u66f4\u597d"),
                       lambda r: (r["annotation"].update(label="B \u66f4\u597d"), r.update(outcome="B\u6bd4A\u597d")),
                       lambda r: r["annotation"]["source_row"].update(model_a="Beta"),
                       lambda r: r["human_annotation"].update(source_sha256="a" * 64)):
            row = copy.deepcopy(pool.records[0])
            mutate(row)
            with self.assertRaises(ValueError):
                lb.normalized_row(row)
        path.write_text("".join(json.dumps(r) + "\n" for r in pool.records[:-1]), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "complete frozen pair set"):
            lb.load_pool([path])

    def test_human_and_machine_judgments_cannot_mix(self):
        human = self.load().records[0]
        machine = dict(uid="machine-uid", task_id="machine-task", model_a="Alpha", model_b="Beta",
                       outcome=human["outcome"], decided_by="judge", rubric_draft=False,
                       judge_model="model", prompt_sha256="a" * 64, criteria_mode="task_rubric")
        for rows in ([human, machine], [machine, human]):
            path = self.root / "mixed.jsonl"
            path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "mixed human and machine"):
                lb.load_pool([path])

    def test_real_bt_matches_machine_fit_without_manufacturing_history(self):
        pool = self.load()
        report = lb.build_report(pool, {"engine_config": {"batch_size": 2}})
        machine_rows = [dict(uid=r["uid"], task_id=r["task_id"], model_a=r["model_a"],
                             model_b=r["model_b"], outcome=r["outcome"], decided_by="judge", rubric_draft=False,
                             judge_model="model", prompt_sha256="a" * 64, criteria_mode="task_rubric")
                        for r in pool.records]
        path = self.root / "machine.jsonl"
        path.write_text("".join(json.dumps(r) + "\n" for r in machine_rows), encoding="utf-8")
        machine = lb.build_report(lb.load_pool([path]), {})
        for human_row, machine_row in zip(report["rows_fit"], machine["rows_fit"]):
            for key in ("r_i", "r_lower_i", "r_upper_i"):
                self.assertAlmostEqual(human_row[key], machine_row[key], places=5)
            self.assertEqual(len(human_row["rating_history_last3"]), 1)
        self.assertEqual(report["metadata"]["recompute_battle_counts"], [6])
        self.assertEqual(report["metadata"]["rating_source"], "human")
        self.assertFalse(report["publication"]["ready"])
        self.assertIn("human_annotations_provisional", report["publication"]["reasons"])
        self.assertNotIn("prompt_not_frozen", report["publication"]["reasons"])
        text = lb.markdown_report(report)
        self.assertIn("Human Leaderboard", text)
        self.assertNotIn("Prompt SHA-256", text)

    def test_cli_exports_reusable_human_battles(self):
        self.load()
        out = self.root / "board"
        result = subprocess.run([sys.executable, str(ARENA / "build_leaderboard.py"),
                                 "--human-annotations", str(self.annotations), "--human-pairs", str(self.pairs_path),
                                 "--out", str(out)], text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        pool = lb.load_pool([out / "battles.jsonl"])
        report = json.loads((out / "leaderboard.json").read_text())
        self.assertEqual(report["metadata"]["battle_pool_sha256"],
                         hashlib.sha256(json.dumps(pool.records, sort_keys=True).encode()).hexdigest())
        self.assertTrue((out / "leaderboard.csv").is_file())
        self.assertTrue((out / "leaderboard.md").is_file())

    def test_default_machine_pool_is_preserved_for_postprocessing(self):
        pool = lb.BattlePool()
        report = dict(rows_fit=[], metadata=dict(battle_count=0), publication=dict(ready=True))
        with patch.object(lb, "load_pool", return_value=pool) as load, \
                patch.object(lb, "load_config", return_value={}), \
                patch.object(lb, "build_report", return_value=report), \
                patch.object(lb, "export_report"), \
                patch("postprocess_leaderboard.main", return_value=0) as postprocess:
            self.assertEqual(lb.main(["--postprocess-spec", "spec.json", "--out", str(self.root / "board")]), 0)
        default = lb.ARENA / "out" / "battles.jsonl"
        load.assert_called_once_with([default])
        self.assertEqual(postprocess.call_args.args[0][-1], str(default))

    def test_human_postprocessing_is_rejected_before_writing(self):
        self.load()
        with patch.object(lb, "export_report") as export:
            code = lb.main(["--human-annotations", str(self.annotations), "--human-pairs", str(self.pairs_path),
                            "--postprocess-spec", "spec.json", "--out", str(self.root / "board")])
        self.assertEqual(code, 2)
        export.assert_not_called()

    def test_human_export_requires_explicit_output(self):
        self.load()
        with patch.object(lb, "export_report") as export:
            code = lb.main(["--human-annotations", str(self.annotations), "--human-pairs", str(self.pairs_path)])
        self.assertEqual(code, 2)
        export.assert_not_called()


if __name__ == "__main__":
    unittest.main()
