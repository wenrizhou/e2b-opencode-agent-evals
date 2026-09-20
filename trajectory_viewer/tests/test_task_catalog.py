from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from trajectory_viewer.task_catalog import TaskCatalog, TaskCatalogError


class TaskCatalogTest(unittest.TestCase):
    def test_loads_task_rows_and_reports_invalid_rows(self) -> None:
        record = {
            "schema_version": "sandbox_task.v1",
            "task_id": "task-one",
            "workspace_files": [],
            "turns": [{"idx": 1, "user_message": "完成任务", "attachments": []}],
            "expected_artifacts": ["result.txt"],
        }
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            path = root / "tasks.jsonl"
            path.write_text(
                json.dumps(record, ensure_ascii=False) + "\n{invalid json\n",
                encoding="utf-8",
            )
            catalog = TaskCatalog([path], project_root=root)
            listing = catalog.listing()
            detail = catalog.detail(listing["items"][0]["id"])

        self.assertEqual(listing["meta"]["count"], 1)
        self.assertEqual(len(listing["meta"]["load_errors"]), 1)
        self.assertEqual(listing["items"][0]["first_user_message"], "完成任务")
        self.assertEqual(detail["run_status"], "not_run")
        self.assertEqual(detail["expected_artifacts"], ["result.txt"])
        self.assertIsNone(detail["rubrics"])

    def test_detail_exposes_embedded_rubrics(self) -> None:
        rubrics = {
            "schema_version": "turn_rubrics.v1",
            "turns": [{
                "turn_index": 1,
                "checkpoints": [{
                    "id": "task-one.t1.rubric_1",
                    "dimension": "task_fulfillment",
                    "question": "是否完成任务？",
                    "yes_when": "完成。",
                    "no_when": "未完成。",
                    "unknown_when": "缺少回复。",
                }],
            }],
        }
        record = {
            "schema_version": "sandbox_task.v1",
            "task_id": "task-one",
            "workspace_files": [],
            "turns": [{"idx": 1, "user_message": "完成任务", "attachments": []}],
            "expected_artifacts": [],
            "rubrics": rubrics,
        }
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            path = root / "tasks.json"
            path.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
            catalog = TaskCatalog([path], project_root=root)
            entry_id = catalog.listing()["items"][0]["id"]

            detail = catalog.detail(entry_id)

        self.assertEqual(detail["rubrics"], rubrics)

    def test_resolves_declared_task_asset_and_checks_hash(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            asset = root / "task_assets" / "task-one" / "input.txt"
            asset.parent.mkdir(parents=True)
            asset.write_text("hello\n", encoding="utf-8")
            digest = hashlib.sha256(asset.read_bytes()).hexdigest()
            record = {
                "schema_version": "sandbox_task.v1",
                "task_id": "task-one",
                "workspace_files": [{
                    "path": "input.txt",
                    "source_path": "task_assets/task-one/input.txt",
                    "sha256": digest,
                }],
                "turns": [{"idx": 1, "user_message": "读取文件", "attachments": ["input.txt"]}],
                "expected_artifacts": [],
            }
            path = root / "tasks.jsonl"
            path.write_text(json.dumps(record), encoding="utf-8")
            catalog = TaskCatalog([path], project_root=root)
            entry_id = catalog.listing()["items"][0]["id"]
            reference = catalog.resolve_file(entry_id, "input.txt")

            self.assertEqual(reference.read_bytes(), b"hello\n")
            self.assertEqual(reference.expected_sha256, reference.actual_sha256)
            with self.assertRaises(TaskCatalogError):
                catalog.resolve_file(entry_id, "../input.txt")
            with self.assertRaises(TaskCatalogError):
                catalog.resolve_file(entry_id, "undeclared.txt")

    def test_resolves_sidecar_assets_next_to_task_file(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            nested = root / "batch" / "sidecar_tasks"
            asset = nested / "task_assets" / "task-one" / "input.txt"
            asset.parent.mkdir(parents=True)
            asset.write_text("sidecar\n", encoding="utf-8")
            digest = hashlib.sha256(asset.read_bytes()).hexdigest()
            record = {
                "schema_version": "sandbox_task.v1",
                "task_id": "task-one",
                "workspace_files": [{
                    "path": "input.txt",
                    "source_path": "task_assets/task-one/input.txt",
                    "sha256": digest,
                }],
                "turns": [{"idx": 1, "user_message": "读取文件", "attachments": ["input.txt"]}],
                "expected_artifacts": [],
            }
            path = nested / "tasks.jsonl"
            path.write_text(json.dumps(record), encoding="utf-8")
            catalog = TaskCatalog([path], project_root=root)
            entry_id = catalog.listing()["items"][0]["id"]
            reference = catalog.resolve_file(entry_id, "input.txt")

            self.assertEqual(reference.read_bytes(), b"sidecar\n")
            self.assertEqual(reference.expected_sha256, reference.actual_sha256)

    def test_selected_single_turn_dataset_contains_19_tasks(self) -> None:
        project_root = Path(__file__).resolve().parents[2]
        path = (
            project_root
            / "data"
            / "07_single_turn"
            / "tasks_single_turn_selected.jsonl"
        )
        if not path.is_file():
            self.skipTest("local ignored dataset is not present")
        catalog = TaskCatalog([path], project_root=project_root)

        self.assertEqual(catalog.listing()["meta"]["count"], 19)
        self.assertTrue(all(item["turn_count"] == 1 for item in catalog.listing()["items"]))


if __name__ == "__main__":
    unittest.main()
