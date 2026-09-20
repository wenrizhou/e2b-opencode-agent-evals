"""Offline checks against real BT fits and the generator's archive contract."""

import copy
import csv
import gzip
import importlib
import json
import math
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ARENA = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ARENA))
SCRIPT = ARENA / "build_leaderboard.py"
A_WINS = "A\u6bd4B\u597d"
B_WINS = "B\u6bd4A\u597d"
BOTH_GOOD = "A\u548cB\u90fd\u597d"
BOTH_BAD = "A\u548cB\u90fd\u4e0d\u597d"
RULER = {"judge_model": "test-judge", "prompt_sha256": "a" * 64,
         "criteria_mode": "task_rubric"}


def battle(index, outcome=A_WINS, a="Alpha", b="Beta"):
    return {"uid": f"vote-{index}", "task_id": f"task-{index}",
            "model_a": a, "model_b": b, "outcome": outcome,
            "decided_by": "judge", "rubric_draft": False, **RULER}


def config():
    return {"judge": {"model": RULER["judge_model"],
                      "prompt_sha256": RULER["prompt_sha256"],
                      "criteria_mode": "task_rubric"},
            "engine_config": {"significance_level": 0.05, "use_ipw": False,
                              "use_rank_scores": True, "batch_size": 32,
                              "listing_gates": {"min_votes": 30, "max_ci_width": 36.0,
                                                "max_rating_delta_last3": 25.0}}}


class LeaderboardTests(unittest.TestCase):
    def setUp(self):
        self.assertTrue(SCRIPT.is_file(), "leaderboard exporter is not implemented")
        self.lb = importlib.import_module("build_leaderboard")
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.rows = [battle(i, outcome) for i, outcome in enumerate(
            [A_WINS, B_WINS, BOTH_GOOD, BOTH_BAD, A_WINS, A_WINS])]

    def write_pool(self, rows=None, name="battles.jsonl"):
        path = self.root / name
        text = "".join(json.dumps(row, ensure_ascii=False) + "\n"
                       for row in (self.rows if rows is None else rows))
        if name.endswith(".gz"):
            with gzip.open(path, "wt", encoding="utf-8") as stream:
                stream.write(text)
        else:
            path.write_text(text, encoding="utf-8")
        return path

    def load(self, rows=None):
        return self.lb.load_pool([self.write_pool(rows)])

    def test_all_four_outcomes_produce_expected_bt_direction_and_votes(self):
        report = self.lb.build_report(self.load(), config())
        a, b = report["rows_fit"]
        self.assertEqual([a["model"], b["model"]], ["Alpha", "Beta"])
        self.assertEqual([a["N_vote_i"], b["N_vote_i"]], [6, 6])
        # Three wins, one loss, two half-point ties: effective odds are 2:1.
        self.assertAlmostEqual(a["r_i"] - b["r_i"], 400 * math.log10(2), places=2)
        # Independently fitted with tigan-arena's original scoring.py (arena-rank 0.1.1).
        self.assertAlmostEqual(a["r_i"], 1060.2059990854727, places=4)
        self.assertAlmostEqual(a["r_lower_i"], 943.6530499976828, places=4)
        self.assertAlmostEqual(a["r_upper_i"], 1176.7589481732625, places=4)
        self.assertAlmostEqual(a["CIWidth_i"], 233.10589817557968, places=4)
        self.assertEqual(a["rankSpread_i"], [1, 2])
        self.assertFalse(report["publication"]["ready"])
        self.assertEqual(a["status_i"], "observing")
        self.assertIn("insufficient_votes", a["listing_reasons"])
        self.assertIn("insufficient_history", a["listing_reasons"])

    def test_side_swap_preserves_ratings(self):
        original = self.lb.build_report(self.load(), config())["rows_fit"]
        swapped = copy.deepcopy(self.rows)
        for row in swapped:
            row["model_a"], row["model_b"] = row["model_b"], row["model_a"]
            row["outcome"] = {A_WINS: B_WINS, B_WINS: A_WINS}.get(row["outcome"], row["outcome"])
        actual = self.lb.build_report(self.load(swapped), config())["rows_fit"]
        for before, after in zip(original, actual):
            self.assertEqual(before["model"], after["model"])
            self.assertAlmostEqual(before["r_i"], after["r_i"], places=5)

    def test_full_archive_gzip_and_slim_are_one_vote_per_uid(self):
        from run_arena import Archive
        archive_dir = self.root / "archive"
        archive = Archive(archive_dir)
        full = []
        for row in self.rows:
            item = {k: v for k, v in row.items() if k not in RULER}
            full.append(dict(item, ruler=dict(RULER), reason="example", prompt="private prompt"))
        archive.write_batch("test-batch", full)
        pool = self.lb.load_pool([archive.slim_path, archive.full_path,
                                  archive.raw_dir / "test-batch.jsonl.gz"])
        self.assertEqual(len(pool.records), 6)
        self.assertEqual(pool.duplicates_skipped, 12)
        self.assertNotIn("private prompt", json.dumps(self.lb.build_report(pool, config())))

    def test_mixed_rulers_and_missing_metadata_are_rejected(self):
        for key in RULER:
            with self.subTest(key=key):
                rows = copy.deepcopy(self.rows)
                rows[-1][key] = "b" * 64 if key == "prompt_sha256" else "different"
                with self.assertRaisesRegex(ValueError, "ruler|metadata"):
                    self.load(rows)
                del rows[-1][key]
                with self.assertRaisesRegex(ValueError, "ruler|metadata"):
                    self.load(rows)

    def test_conflicting_uid_and_repeated_pair_task_are_rejected(self):
        conflict = dict(self.rows[0], outcome=B_WINS)
        with self.assertRaisesRegex(ValueError, "uid"):
            self.load([*self.rows, conflict])
        repeated = dict(self.rows[0], uid="another-judgment")
        with self.assertRaisesRegex(ValueError, "pair.*task|combination"):
            self.load([*self.rows, repeated])
        repeated.update(model_a="Beta", model_b="Alpha", outcome=B_WINS)
        with self.assertRaisesRegex(ValueError, "pair.*task|combination"):
            self.load([*self.rows, repeated])

    def test_invalid_rows_and_audit_inputs_are_rejected(self):
        for changes in ({"outcome": "unknown"}, {"model_b": "Alpha"}, {"uid": ""},
                        {"rubric_draft": "false"}, {"decided_by": "flip_audit"}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.load([dict(self.rows[0], **changes)])
        with self.assertRaisesRegex(ValueError, "audit"):
            self.lb.load_pool([self.write_pool(name="flip_audit.jsonl")])
        path = self.root / "broken.jsonl"
        path.write_text('{"outcome":', encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "broken.jsonl:1"):
            self.lb.load_pool([path])

    def test_skips_only_explicitly_unjudged_records(self):
        rows = [*self.rows, dict(battle(99), outcome=None, decided_by="skipped")]
        pool = self.load(rows)
        self.assertEqual(pool.skipped_rows, 1)
        self.assertEqual(len(pool.records), 6)
        with self.assertRaises(ValueError):
            self.load([dict(battle(99), outcome=None)])
        with self.assertRaisesRegex(ValueError, "no.*battle|empty"):
            self.load([])

    def test_disconnected_models_cannot_receive_a_global_ranking(self):
        with self.assertRaisesRegex(ValueError, "disconnected"):
            self.lb.build_report(self.load([battle(0), battle(1, a="Gamma", b="Delta")]), config())

    def test_listing_uses_three_growing_data_snapshots(self):
        cfg = config()
        cfg["engine_config"].update(batch_size=2, listing_gates={
            "min_votes": 3, "max_ci_width": 100000, "max_rating_delta_last3": 100000})
        report = self.lb.build_report(self.load(), cfg)
        self.assertEqual(report["metadata"]["recompute_battle_counts"], [2, 4, 6])
        self.assertTrue(report["publication"]["ready"])
        self.assertTrue(all(r["status_i"] == "listed" for r in report["rows_fit"]))
        repeated = self.lb.build_report(self.load(self.rows + self.rows), cfg)
        self.assertEqual(report["rows_fit"], repeated["rows_fit"])
        self.assertEqual(repeated["metadata"]["battle_count"], 6)

    def test_frozen_prompt_and_draft_records_are_reported_without_hiding_scores(self):
        cfg = config()
        cfg["judge"]["prompt_sha256"] = None
        report = self.lb.build_report(self.load([dict(r, rubric_draft=True) for r in self.rows]), cfg)
        self.assertEqual(len(report["rows_fit"]), 2)
        self.assertIn("prompt_not_frozen", report["publication"]["reasons"])
        self.assertEqual(report["metadata"]["draft_battle_count"], 6)

    def test_separation_cannot_produce_a_listed_model_or_precise_interval(self):
        cfg = config()
        cfg["engine_config"].update(batch_size=1, listing_gates={
            "min_votes": 1, "max_ci_width": 100000, "max_rating_delta_last3": 100000})
        report = self.lb.build_report(self.load([battle(i) for i in range(3)]), cfg)
        self.assertFalse(report["publication"]["ready"])
        self.assertIn("separated_comparisons", report["metadata"].get("fit_warnings", []))
        for row in report["rows_fit"]:
            self.assertEqual(row["status_i"], "observing")
            self.assertIn("separated_comparisons", row["listing_reasons"])
            self.assertIsNone(row["r_lower_i"])
            self.assertIsNone(row["r_upper_i"])
            self.assertIsNone(row["rankSpread_i"])
            self.assertTrue(math.isfinite(row["r_i"]))
        self.assertIn("no finite maximum", self.lb.markdown_report(report).lower())

    def test_a_win_cycle_does_not_trigger_separation(self):
        rows = [battle(0, a="Alpha", b="Beta"), battle(1, a="Beta", b="Gamma"),
                battle(2, a="Gamma", b="Alpha")]
        report = self.lb.build_report(self.load(rows), config())
        self.assertNotIn("separated_comparisons", report["metadata"].get("fit_warnings", []))
        self.assertEqual({row["model"] for row in report["rows_fit"]}, {"Alpha", "Beta", "Gamma"})

    def test_invalid_scoring_settings_are_not_silently_ignored(self):
        for key, value in (("batch_size", 0), ("significance_level", 1.5), ("use_ipw", True)):
            cfg = config()
            cfg["engine_config"][key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.lb.build_report(self.load(), cfg)

    def test_cli_exports_json_csv_markdown_and_metadata_without_network(self):
        cfg = self.root / "config.json"
        cfg.write_text(json.dumps(config()), encoding="utf-8")
        out = self.root / "board"
        command = [sys.executable, str(SCRIPT), "--battles", str(self.write_pool()),
                   "--config", str(cfg), "--out", str(out)]
        result = subprocess.run(command, text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads((out / "leaderboard.json").read_text())
        metadata = json.loads((out / "metadata.json").read_text())
        self.assertEqual(report["metadata"], metadata)
        self.assertEqual(metadata["battle_count"], 6)
        with (out / "leaderboard.csv").open(newline="") as stream:
            rows = list(csv.DictReader(stream))
        self.assertEqual(rows[0]["model"], "Alpha")
        self.assertEqual(rows[0]["rank"], str(report["rows_fit"][0]["rawRank_i"]))
        self.assertIn("provisional", (out / "leaderboard.md").read_text().lower())
        self.assertNotIn("NaN", (out / "leaderboard.json").read_text())
        result = subprocess.run(command + ["--require-publishable"], text=True, capture_output=True)
        self.assertEqual(result.returncode, 3, result.stderr)

    def test_missing_bt_dependencies_fail_instead_of_exporting_an_empty_board(self):
        out = self.root / "no-deps"
        result = subprocess.run([sys.executable, "-S", str(SCRIPT), "--battles", str(self.write_pool()),
                                 "--out", str(out)], text=True, capture_output=True)
        self.assertEqual(result.returncode, 2)
        self.assertIn("BT", result.stderr)
        self.assertFalse(out.exists())


if __name__ == "__main__":
    unittest.main()
