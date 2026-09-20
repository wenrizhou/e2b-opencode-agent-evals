from __future__ import annotations

import unittest
from types import SimpleNamespace

from trajectory_viewer.browse import build_browse_items
from trajectory_viewer.tests.test_comparison import make_bundle


class BrowseListingTest(unittest.TestCase):
    def test_task_only_items_keep_definition_kind(self) -> None:
        items = build_browse_items(
            task_items=[
                {
                    "id": "q_one",
                    "task_id": "task-one",
                    "first_user_message": "只看题目",
                    "turn_count": 1,
                    "input_file_count": 0,
                }
            ],
            trajectory_entries=[],
        )

        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["kind"], "task")
        self.assertEqual(items[0]["run_status"], "not_run")
        self.assertIsNone(items[0]["model_id"])

    def test_two_trajectories_are_both_browsable(self) -> None:
        left = make_bundle("run-a", "model-a", "A")
        right = make_bundle("run-b", "model-b", "B")
        items = build_browse_items(
            task_items=[],
            trajectory_entries=[
                SimpleNamespace(
                    entry_id="t_left",
                    record={**left.record, "schema_version": "sandbox_trajectory.v1"},
                    summary={"id": "t_left", "title": "测试任务", "source_name": "a.json"},
                ),
                SimpleNamespace(
                    entry_id="t_right",
                    record={
                        **right.record,
                        "schema_version": "sandbox_trajectory.v1",
                        "task": {**right.record["task"], "task_id": "other-task"},
                    },
                    summary={"id": "t_right", "title": "另一任务", "source_name": "b.json"},
                ),
            ],
        )

        self.assertEqual(len(items), 2)
        self.assertEqual({item["kind"] for item in items}, {"trajectory"})
        self.assertEqual({item["task_id"] for item in items}, {"same-task", "other-task"})

    def test_trajectories_replace_task_definitions_when_both_are_passed(self) -> None:
        bundle = make_bundle("run-a", "model-a", "A")
        items = build_browse_items(
            task_items=[
                {
                    "id": "q_one",
                    "task_id": "same-task",
                    "first_user_message": "共享问题",
                    "turn_count": 1,
                    "input_file_count": 1,
                },
                {
                    "id": "q_two",
                    "task_id": "unrun-task",
                    "first_user_message": "还没跑",
                    "turn_count": 1,
                    "input_file_count": 0,
                },
            ],
            trajectory_entries=[
                SimpleNamespace(
                    entry_id="t_left",
                    record={**bundle.record, "schema_version": "sandbox_trajectory.v1"},
                    summary={"id": "t_left", "title": "测试任务", "source_name": "a.json"},
                )
            ],
        )

        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["kind"], "trajectory")
        self.assertEqual(items[0]["task_id"], "same-task")

    def test_failure_records_are_skipped(self) -> None:
        items = build_browse_items(
            task_items=[],
            trajectory_entries=[
                SimpleNamespace(
                    entry_id="t_fail",
                    record={
                        "schema_version": "sandbox_trajectory_failure.v1",
                        "task": {"task_id": "failed-task", "turns": [{"idx": 1}]},
                    },
                    summary={"id": "t_fail"},
                )
            ],
        )
        self.assertEqual(items, [])


if __name__ == "__main__":
    unittest.main()
