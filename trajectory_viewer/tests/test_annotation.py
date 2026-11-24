from __future__ import annotations

import copy
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from trajectory_viewer.annotation_store import AnnotationError, AnnotationStore, comparison_identity
from trajectory_viewer.comparison import build_comparison
from trajectory_viewer.rubric_catalog import RubricCatalog, RubricError, rubric_digest
from trajectory_viewer.run_bundle import RunBundle


def sample_rubric() -> dict:
    return {
        "schema_version": "turn_rubrics.v1",
        "generated_by": "unit-test",
        "turns": [
            {
                "turn_index": 1,
                "user_message": "共享问题",
                "attachments": ["input.txt"],
                "checkpoints": [
                    {
                        "id": "review-task.t1.c1",
                        "dimension": "task_fulfillment",
                        "question": "是否回答问题？",
                        "yes_when": "直接回答",
                        "no_when": "没有回答",
                        "unknown_when": "缺少证据",
                        "critical": True,
                        "review_flags": [],
                    },
                    {
                        "id": "review-task.t1.c2",
                        "dimension": "tool_use",
                        "question": "是否读取附件？",
                        "yes_when": "读取成功",
                        "no_when": "没有读取",
                        "unknown_when": "工具记录缺失",
                        "critical": False,
                        "review_flags": [],
                    },
                ],
            }
        ],
    }


def make_entry(run_id: str, reply: str, root: Path) -> tuple[SimpleNamespace, RunBundle]:
    record = {
        "schema_version": "sandbox_trajectory.v1",
        "model": {"provider_id": "test", "model_id": f"model-{run_id}"},
        "task": {
            "task_id": "review-task",
            "workspace_files": [{"path": "input.txt", "bytes": 5}],
            "turns": [{"idx": 1, "user_message": "共享问题", "attachments": ["input.txt"]}],
        },
        "turn_logs": [
            {
                "idx": 1,
                "assistant_text": [reply],
                "tools": [
                    {
                        "tool": "read",
                        "status": "completed",
                        "title": "input.txt",
                        "input": {"filePath": "input.txt"},
                        "output": "附件内容",
                        "error": None,
                    }
                ],
                "workspace_diff": {"created": [f"{run_id}.txt"], "modified": [], "deleted": []},
            }
        ],
    }
    source_path = root / f"{run_id}.trajectory.json"
    summary = {"title": "标注任务", "source_name": source_path.name, "source_line": 1}
    entry = SimpleNamespace(
        entry_id=run_id,
        record=record,
        raw_text=json.dumps(record, ensure_ascii=False),
        summary=summary,
        source_path=source_path,
    )
    bundle = RunBundle(run_id, record, summary, source_path, root)
    return entry, bundle


def sample_submission(rubric: dict) -> dict:
    return {
        "rubric_sha256": rubric_digest(rubric),
        "turns": [
            {
                "turn_index": 1,
                "rubric_results": [
                    {"checkpoint_id": "review-task.t1.c1", "a": "yes", "b": "no"},
                    {"checkpoint_id": "review-task.t1.c2", "a": "unknown", "b": "yes"},
                ],
                "turn_verdict": "a_better",
            }
        ],
        "overall_verdict": "a_better",
    }


class RubricCatalogTest(unittest.TestCase):
    def test_top_level_task_id_rubric_file_is_supported(self) -> None:
        rubric = sample_rubric()
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "tasks_with_rubrics.jsonl"
            path.write_text(
                json.dumps({"task_id": "review-task", "rubrics": rubric}, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
            result = RubricCatalog(path).resolve("review-task", {}, {})

        self.assertEqual(result["status"], "available")
        self.assertEqual(result["sha256"], rubric_digest(rubric))

    def test_external_rubric_is_shared_by_both_runs(self) -> None:
        rubric = sample_rubric()
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "rubrics.jsonl"
            path.write_text(
                json.dumps({"task": {"task_id": "review-task"}, "rubrics": rubric}, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
            result = RubricCatalog(path).resolve("review-task", {}, {})

        self.assertEqual(result["status"], "available")
        self.assertEqual(result["sha256"], rubric_digest(rubric))
        self.assertEqual(len(result["rubric"]["turns"][0]["checkpoints"]), 2)

    def test_conflicting_embedded_rubrics_are_rejected(self) -> None:
        first = sample_rubric()
        second = copy.deepcopy(first)
        second["turns"][0]["checkpoints"][0]["question"] = "不同的检查标准"
        result = RubricCatalog().resolve("review-task", {"rubrics": first}, {"rubrics": second})
        self.assertEqual(result["status"], "conflict")

    def test_duplicate_checkpoint_ids_are_rejected(self) -> None:
        rubric = sample_rubric()
        rubric["turns"][0]["checkpoints"][1]["id"] = rubric["turns"][0]["checkpoints"][0]["id"]
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "rubrics.jsonl"
            path.write_text(json.dumps({"task": {"task_id": "review-task"}, "rubrics": rubric}) + "\n")
            with self.assertRaisesRegex(RubricError, "duplicate checkpoint"):
                RubricCatalog(path)


class AnnotationStoreTest(unittest.TestCase):
    def test_confirm_appends_full_trajectories_and_preserves_revisions(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            path = root / "annotations" / "reviews.jsonl"
            store = AnnotationStore(path)
            rubric = sample_rubric()
            left_entry, left = make_entry("left", "A 回复", root)
            right_entry, right = make_entry("right", "B 回复", root)
            comparison = build_comparison(left, right)
            rubric_payload = {"status": "available", "sha256": rubric_digest(rubric), "rubric": rubric}

            first = store.confirm(
                sample_submission(rubric),
                comparison=comparison,
                rubric_payload=rubric_payload,
                left_entry=left_entry,
                right_entry=right_entry,
            )
            revised_submission = sample_submission(rubric)
            revised_submission["turns"][0]["rubric_results"][0]["b"] = "yes"
            revised_submission["turns"][0]["turn_verdict"] = "both_good"
            revised_submission["overall_verdict"] = "both_good"
            second = store.confirm(
                revised_submission,
                comparison=comparison,
                rubric_payload=rubric_payload,
                left_entry=left_entry,
                right_entry=right_entry,
            )

            lines = path.read_text(encoding="utf-8").splitlines()
            reopened = AnnotationStore(path)
            reopened_revision = reopened.latest(first["comparison_id"])["revision"]
            reopened_statuses = reopened.task_statuses()

        self.assertEqual(len(lines), 2)
        self.assertEqual(first["revision"], 1)
        self.assertEqual(second["revision"], 2)
        self.assertEqual(second["supersedes_revision"], 1)
        self.assertEqual(second["original_query"], "共享问题")
        self.assertEqual(second["turns"][0]["assistant"], {"a": "A 回复", "b": "B 回复"})
        self.assertEqual(second["trajectory_snapshots"]["a"], left_entry.record)
        self.assertEqual(second["trajectory_snapshots"]["b"], right_entry.record)
        self.assertEqual(second["rubric"]["snapshot"], rubric)
        self.assertEqual(reopened_revision, 2)
        self.assertEqual(reopened_statuses["review-task"]["confirmed_pairs"], 1)
        self.assertNotEqual(
            comparison_identity("review-task", left_entry, right_entry),
            comparison_identity("review-task", right_entry, left_entry),
        )

    def test_incomplete_choices_and_changed_rubrics_cannot_be_saved(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            store = AnnotationStore(root / "reviews.jsonl")
            rubric = sample_rubric()
            left_entry, left = make_entry("left", "A 回复", root)
            right_entry, right = make_entry("right", "B 回复", root)
            comparison = build_comparison(left, right)
            rubric_payload = {"status": "available", "sha256": rubric_digest(rubric), "rubric": rubric}

            missing_choice = sample_submission(rubric)
            missing_choice["turns"][0]["rubric_results"][1]["b"] = ""
            with self.assertRaisesRegex(AnnotationError, "yes、no 或 unknown"):
                store.confirm(
                    missing_choice,
                    comparison=comparison,
                    rubric_payload=rubric_payload,
                    left_entry=left_entry,
                    right_entry=right_entry,
                )

            changed_rubric = sample_submission(rubric)
            changed_rubric["rubric_sha256"] = "outdated"
            with self.assertRaisesRegex(AnnotationError, "Rubric 已变化"):
                store.confirm(
                    changed_rubric,
                    comparison=comparison,
                    rubric_payload=rubric_payload,
                    left_entry=left_entry,
                    right_entry=right_entry,
                )
            self.assertFalse(store.path.exists())

    def test_turn_evidence_comes_from_original_trajectory(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            _, left = make_entry("left", "A 回复", root)
            _, right = make_entry("right", "B 回复", root)
            evidence = build_comparison(left, right)["turns"][0]["evidence"]

        self.assertEqual(evidence["left"]["assistant"], "A 回复")
        self.assertEqual(evidence["right"]["assistant"], "B 回复")
        self.assertEqual(evidence["left"]["tools"][0]["output"], "附件内容")
        self.assertEqual(evidence["left"]["attachments"], ["input.txt"])
        self.assertEqual(evidence["left"]["changes"], [{"path": "left.txt", "status": "created"}])
        self.assertTrue(evidence["left"]["tools_recorded"])
        self.assertTrue(evidence["left"]["changes_recorded"])
        self.assertFalse(evidence["left"]["snapshot_recorded"])


if __name__ == "__main__":
    unittest.main()
