"""Task-classification compatibility and direct, dimension-level win rates."""

import copy
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

ARENA = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ARENA))
from build_leaderboard import (HUMAN_FIELD, HUMAN_LABELS, HUMAN_PROTOCOL,
                               HUMAN_PROTOCOL_SHA256, HUMAN_TAG, normalized_row,
                               object_sha256)
from dimension_leaderboard import build_dimension_data


class DimensionLeaderboardTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.tasks = self.root / "tasks.jsonl"
        self.classified = self.root / "tasks_classified.jsonl"
        self.taxonomy = self.root / "taxonomy.json"
        self.categories = [dict(code=code, scenario_domain=domain, task_direction=direction)
                           for code, domain, direction in (("A", "domain", "writing"),
                                                           ("B", "domain", "other"),
                                                           ("C", "different domain", "other"))]
        self.original = [dict(task_id=f"t{i}", turns=[dict(idx=1, user_message=f"request {i}")],
                              workspace_files=[]) for i in range(1, 9)]
        self.labels = []
        for index, task in enumerate(self.original[:-1]):
            category = self.categories[0 if index < 6 else 1]
            self.labels.append({**copy.deepcopy(task), "classification_version": "confirmed_r3",
                                "classification": {"task_id": task["task_id"],
                                                   "primary_code": category["code"],
                                                   "scenario_domain": category["scenario_domain"],
                                                   "task_direction": category["task_direction"],
                                                   "label_authority": "inherited" if index else "user_explicit_confirmation",
                                                   "user_confirmed": not index,
                                                   "confirmation_id": "D01" if not index else None}})
        self.write_catalogs()
        self.models = ["Alpha", "Beta", "Gamma", "Unplayed"]
        self.battles = [self.battle("1", "t1", "Alpha", "Beta", "A比B好"),
                        self.battle("2", "t2", "Alpha", "Beta", "B比A好"),
                        self.battle("3", "t3", "Alpha", "Beta", "A和B都好"),
                        self.battle("4", "t4", "Alpha", "Beta", "A和B都不好", "failure_routing"),
                        self.battle("5", "t5", "Gamma", "Beta", "A比B好"),
                        self.battle("6", "t6", "Gamma", "Beta", "B比A好"),
                        self.battle("7", "t7", "Alpha", "Gamma", "B比A好", "failure_routing")]

    def write_catalogs(self):
        for path, tasks in ((self.tasks, self.original), (self.classified, self.labels)):
            path.write_text("".join(json.dumps(task) + "\n" for task in tasks), encoding="utf-8")
        self.taxonomy.write_text(json.dumps(self.categories), encoding="utf-8")

    @staticmethod
    def battle(uid, task_id, a, b, outcome, source="judge"):
        return dict(uid=uid, task_id=task_id, model_a=a, model_b=b, outcome=outcome,
                    decided_by=source, rubric_draft=False, judge_model="judge",
                    prompt_sha256="a" * 64, criteria_mode="task_rubric")

    def data(self, battles=None, models=None):
        return build_dimension_data(self.battles if battles is None else battles,
                                    self.models if models is None else models,
                                    tasks_path=self.tasks, classification_path=self.classified)

    @staticmethod
    def row(dimension, name, source="all"):
        return next(row for row in dimension["rows"][source] if row["model"] == name)

    def test_direct_outcomes_sources_empty_categories_and_evidence_reconcile(self):
        data = self.data()
        first, second, empty = data["dimensions"]
        alpha, beta = self.row(first, "Alpha"), self.row(first, "Beta")
        self.assertEqual(alpha["outcomes"], [1, 1, 1, 1])
        self.assertEqual(beta["outcomes"], [2, 2, 1, 1])
        self.assertEqual(alpha["winrate"], 0.5)
        self.assertEqual(alpha["decisive_winrate"], 0.5)
        self.assertEqual(alpha["task_count"], 4)
        self.assertEqual(alpha["opponents"], ["Beta"])
        self.assertEqual(alpha["source_counts"], {"judge": 3, "failure_routing": 1})
        self.assertEqual(self.row(first, "Alpha", "judge")["outcomes"], [1, 1, 1, 0])
        self.assertEqual(self.row(second, "Alpha", "judge")["total"], 0)
        self.assertIsNone(self.row(second, "Alpha", "judge")["rank_decisive"])
        self.assertEqual(empty["task_count"], 0)
        self.assertEqual(len(empty["rows"]["all"]), 4)
        self.assertTrue(all(row["winrate"] is None for row in empty["rows"]["all"]))
        self.assertTrue(all(row["rank_half"] is None for row in empty["rows"]["all"]))
        self.assertEqual(sum(d["battle_count"] for d in data["dimensions"]), len(self.battles))
        self.assertEqual(sum(row["total"] for d in data["dimensions"] for row in d["rows"]["all"]),
                         2 * len(self.battles))
        self.assertEqual({b["uid"] for d in data["dimensions"] for b in d["evidence"]},
                         {b["uid"] for b in self.battles})
        normalized = [normalized_row(battle) for battle in self.battles]
        self.assertEqual(data["battle_pool_sha256"],
                         hashlib.sha256(json.dumps(normalized, sort_keys=True).encode()).hexdigest())

    def test_human_source_rows_and_default_source(self):
        def humanize(battle):
            label = next(label for label, outcome in HUMAN_LABELS.items()
                         if outcome == battle["outcome"])
            question_id = f'{battle["task_id"]}__{battle["uid"]}'
            source_row = {"question_id": question_id, "标签结果": label,
                          "原始标签ID": HUMAN_TAG, "运行标签ID": HUMAN_TAG,
                          "范围": "global", "侧别": "global", "轮次号": "0",
                          "model_a": battle["model_a"], "model_b": battle["model_b"]}
            source_hash = object_sha256(source_row)
            provenance = {"source_file": "/tmp/human.json", "pairs_file": "/tmp/pairs.json",
                          "source_sha256": "b" * 64, "protocol_sha256": HUMAN_PROTOCOL_SHA256,
                          "source_field": HUMAN_FIELD, "protocol": HUMAN_PROTOCOL,
                          "label_mapping": HUMAN_LABELS, "pairs_sha256": "c" * 64,
                          "pair_count": 1, "pair_identity_sha256": "d" * 64}
            return {**battle, "decided_by": "human", "rubric_draft": None,
                    "judge_model": "human", "prompt_sha256": None,
                    "criteria_mode": "human_annotation",
                    "human_protocol_sha256": HUMAN_PROTOCOL_SHA256,
                    "human_source_sha256": "b" * 64, "human_source_field": HUMAN_FIELD,
                    "human_annotation": provenance,
                    "annotation": {"question_id": question_id, "label": label,
                                   "row_sha256": source_hash, "source_row": source_row}}

        battles = [humanize(battle) for battle in self.battles]
        data = self.data(battles)
        first = data["dimensions"][0]
        self.assertEqual(data["policy"]["default_source"], "human")
        self.assertEqual(data["summary"]["source_counts"],
                         {"judge": 0, "failure_routing": 0, "human": len(battles)})
        self.assertEqual(first["human_battle_count"], 6)
        self.assertEqual(self.row(first, "Alpha", "human")["outcomes"], [1, 1, 1, 1])
        self.assertEqual(self.row(first, "Alpha", "judge")["total"], 0)

    def test_exact_competition_ranks_ties_and_unplayed_models(self):
        first = self.data()["dimensions"][0]
        for name in ("Alpha", "Beta", "Gamma"):
            self.assertEqual(self.row(first, name)["rank_half"], 1)
            self.assertEqual(self.row(first, name)["rank_decisive"], 1)
        self.assertEqual(self.row(first, "Alpha")["rate_half"], {"numerator": 4, "denominator": 8})
        self.assertEqual(self.row(first, "Beta")["rate_half"], {"numerator": 6, "denominator": 12})
        self.assertIsNone(self.row(first, "Unplayed")["rank_half"])
        battles = [self.battle("a", "t1", "Alpha", "Gamma", "A比B好"),
                   self.battle("b", "t1", "Beta", "Gamma", "A比B好")]
        dimension = self.data(battles)["dimensions"][0]
        self.assertEqual([self.row(dimension, name)["rank_decisive"] for name in self.models],
                         [1, 1, 3, None])

    def test_ties_only_have_half_rate_and_no_decisive_rank(self):
        battles = [self.battle("tie", "t1", "Alpha", "Beta", "A和B都不好")]
        row = self.row(self.data(battles)["dimensions"][0], "Alpha")
        self.assertEqual(row["winrate"], 0.5)
        self.assertEqual(row["rank_half"], 1)
        self.assertIsNone(row["decisive_winrate"])
        self.assertIsNone(row["rank_decisive"])
        self.assertEqual(row["rate_decisive"], {"numerator": 0, "denominator": 0})

    def test_each_battle_has_equal_weight_not_each_opponent(self):
        battles = [self.battle("a", "t1", "Alpha", "Beta", "A比B好"),
                   self.battle("b", "t2", "Alpha", "Beta", "A比B好"),
                   self.battle("c", "t3", "Alpha", "Gamma", "B比A好")]
        row = self.row(self.data(battles)["dimensions"][0], "Alpha")
        self.assertAlmostEqual(row["decisive_winrate"], 2 / 3)
        self.assertEqual(row["opponents"], ["Beta", "Gamma"])

    def test_classification_provenance_preserves_confirmation_without_inventing_it(self):
        flags = [dict(model=name, is_new=name == "Alpha") for name in self.models]
        data = self.data(models=flags)
        self.assertEqual(data["version"], "confirmed_r3")
        self.assertEqual(data["classification_version"], "confirmed_r3")
        provenance = data["provenance"]
        self.assertEqual(provenance["excluded_task_ids"], ["t8"])
        self.assertTrue(provenance["original_task_fields_unchanged"])
        self.assertEqual(provenance["classification_source"]["sha256"],
                         hashlib.sha256(self.classified.read_bytes()).hexdigest())
        records = {record["task_id"]: record["classification"] for record in provenance["classification_records"]}
        self.assertTrue(records["t1"]["user_confirmed"])
        self.assertFalse(records["t2"]["user_confirmed"])
        self.assertEqual(records["t2"]["label_authority"], "inherited")
        self.assertTrue(self.row(data["dimensions"][0], "Alpha")["is_new"])

    def test_task_content_changes_missing_labels_unknown_codes_and_duplicate_ids_rejected(self):
        mutations = [
            ("content changed", lambda: self.labels[0]["turns"][0].update(user_message="changed")),
            ("content changed", lambda: self.labels[0]["turns"][0].update(idx=True)),
            ("missing or mismatched classification", lambda: self.labels[0].pop("classification")),
            ("unknown classification", lambda: self.labels[0]["classification"].update(primary_code="unknown")),
            ("does not match taxonomy", lambda: self.labels[0]["classification"].update(task_direction="different")),
            ("mixed classification", lambda: self.labels[0].update(classification_version="other")),
            ("duplicate task_id", lambda: self.labels.append(copy.deepcopy(self.labels[0]))),
            ("missing from original", lambda: self.labels[0].update(task_id="unknown")),
        ]
        baseline = copy.deepcopy(self.labels)
        for message, mutate in mutations:
            with self.subTest(message=message):
                self.labels = copy.deepcopy(baseline)
                mutate()
                self.write_catalogs()
                with self.assertRaisesRegex(ValueError, message):
                    self.data()

    def test_battle_without_classification_unknown_roster_or_duplicate_is_rejected(self):
        cases = [([self.battle("excluded", "t8", "Alpha", "Beta", "A比B好")], "no classification"),
                 ([self.battle("unknown", "t1", "Unknown", "Beta", "A比B好")], "model roster"),
                 (self.battles + [self.battles[0]], "duplicate battle"),
                 (self.battles + [{**self.battles[0], "uid": "duplicate_pair"}], "duplicate battle")]
        for battles, message in cases:
            with self.subTest(message=message):
                with self.assertRaisesRegex(ValueError, message):
                    self.data(battles)
        with self.assertRaisesRegex(ValueError, "duplicate model"):
            self.data(models=["Alpha", "Alpha"])

    def test_invalid_taxonomy_missing_version_and_mixed_judge_pool_rejected(self):
        self.categories.append(copy.deepcopy(self.categories[0]))
        self.write_catalogs()
        with self.assertRaisesRegex(ValueError, "duplicate taxonomy"):
            self.data()
        self.categories.pop()
        self.labels[0].pop("classification_version")
        self.write_catalogs()
        with self.assertRaisesRegex(ValueError, "missing classification_version"):
            self.data()
        self.labels[0]["classification_version"] = "confirmed_r3"
        self.write_catalogs()
        changed = copy.deepcopy(self.battles)
        changed[-1]["judge_model"] = "different"
        with self.assertRaisesRegex(ValueError, "mixed ruler"):
            self.data(changed)

    def test_manifest_and_approval_are_preserved_and_current_hashes_validated(self):
        approval = dict(authority="user_batch_confirmation", scope="keep inherited confirmations")
        (self.root / "approval.json").write_text(json.dumps(approval), encoding="utf-8")
        manifest = dict(classification_version="confirmed_r3",
                        source_tasks_sha256=hashlib.sha256(self.tasks.read_bytes()).hexdigest(),
                        outputs={self.classified.name: dict(sha256=hashlib.sha256(self.classified.read_bytes()).hexdigest())})
        manifest_path = self.root / "tasks_export_manifest.json"
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        sources = self.data()["provenance"]["confirmation_sources"]
        self.assertEqual(sources[0]["document"], approval)
        manifest["source_tasks_sha256"] = "a" * 64
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "original task hash mismatch"):
            self.data()


if __name__ == "__main__":
    unittest.main()
