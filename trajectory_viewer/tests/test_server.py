from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from trajectory_viewer.server import TrajectoryStore


class TrajectoryStoreTest(unittest.TestCase):
    def test_jsonl_loads_valid_rows_and_reports_invalid_rows(self) -> None:
        record = {
            "schema_version": "sandbox_trajectory.v1",
            "run_status": "completed",
            "captured_at": "2026-08-20T12:00:00+08:00",
            "model": {"provider_id": "openai", "model_id": "test-model"},
            "task": {
                "task_id": "funcdex_research_due_diligence_report_002_zh",
                "turns": [{"idx": 1, "user_message": "测试问题"}],
                "expected_artifacts": ["output.md"],
            },
            "turn_logs": [{"idx": 1, "elapsed_s": 2.5, "user_message": "测试问题"}],
            "messages": [
                {
                    "info": {"id": "m1", "role": "assistant"},
                    "parts": [
                        {
                            "id": "p1",
                            "type": "tool",
                            "tool": "read",
                            "state": {"status": "error", "input": {}, "error": "not found"},
                        }
                    ],
                }
            ],
            "artifacts": {"actual.md": "hello"},
            "expected_check": {"output.md": False},
            "artifact_complete": False,
        }

        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "sample.jsonl"
            path.write_text(json.dumps(record, ensure_ascii=False) + "\n{invalid json\n", encoding="utf-8")
            store = TrajectoryStore([path])
            listing = store.listing()

        self.assertEqual(listing["meta"]["count"], 1)
        self.assertEqual(len(listing["meta"]["load_errors"]), 1)
        summary = listing["items"][0]
        self.assertEqual(summary["title"], "研究尽调报告")
        self.assertEqual(summary["turn_count"], 1)
        self.assertEqual(summary["message_count"], 1)
        self.assertEqual(summary["tool_call_count"], 1)
        self.assertEqual(summary["tool_error_count"], 1)
        self.assertEqual(summary["artifact_count"], 1)
        self.assertFalse(summary["artifact_complete"])

    def test_json_array_input_is_supported(self) -> None:
        records = [
            {"schema_version": "sandbox_trajectory.v1", "task": {"task_id": "one"}},
            {"schema_version": "sandbox_trajectory.v1", "task": {"task_id": "two"}},
        ]
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "sample.json"
            path.write_text(json.dumps(records), encoding="utf-8")
            listing = TrajectoryStore([path]).listing()

        self.assertEqual(listing["meta"]["count"], 2)
        self.assertEqual(len({item["id"] for item in listing["items"]}), 2)

    def test_directory_store_discovers_new_and_updated_files(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            data_root = Path(temp_dir)
            first_path = data_root / "first.jsonl"
            first_path.write_text(
                json.dumps({"schema_version": "sandbox_trajectory.v1", "task": {"task_id": "one"}}) + "\n",
                encoding="utf-8",
            )
            store = TrajectoryStore(data_root=data_root)
            first_listing = store.listing()
            first_id = first_listing["items"][0]["id"]

            second_path = data_root / "second.jsonl"
            second_path.write_text(
                json.dumps({"schema_version": "sandbox_trajectory.v1", "task": {"task_id": "two"}}) + "\n",
                encoding="utf-8",
            )
            self.assertTrue(store.refresh_if_changed())
            second_listing = store.listing()

            self.assertEqual(second_listing["meta"]["count"], 2)
            self.assertTrue(second_listing["meta"]["auto_discovery"])
            self.assertEqual(second_listing["meta"]["data_root"], str(data_root.resolve()))
            self.assertIn(first_id, {item["id"] for item in second_listing["items"]})
            self.assertFalse(store.refresh_if_changed())


if __name__ == "__main__":
    unittest.main()
