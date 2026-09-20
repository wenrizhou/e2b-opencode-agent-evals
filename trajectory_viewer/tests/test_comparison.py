from __future__ import annotations

import unittest
from pathlib import Path

from trajectory_viewer.comparison import build_comparison, build_run_view
from trajectory_viewer.run_bundle import RunBundle


def make_bundle(run_id: str, model_id: str, reply: str) -> RunBundle:
    record = {
        "model": {"provider_id": "test", "model_id": model_id},
        "run_status": "completed",
        "task": {
            "task_id": "same-task",
            "workspace_files": [{"path": "input.txt", "bytes": 5}],
            "turns": [{"idx": 1, "user_message": "共享问题", "attachments": ["input.txt"]}],
        },
        "turn_logs": [
            {
                "idx": 1,
                "assistant_text": ["过程文本", reply],
                "workspace_diff": {"created": [f"{run_id}.txt"], "modified": [], "deleted": []},
                "workspace_snapshot": None,
            }
        ],
    }
    return RunBundle(
        run_id=run_id,
        record=record,
        summary={"title": "测试任务", "source_name": f"{run_id}.trajectory.json"},
        source_path=Path(f"/tmp/{run_id}.trajectory.json"),
        project_root=Path("/tmp"),
    )


class ComparisonTest(unittest.TestCase):
    def test_two_independent_runs_are_aligned_without_query_or_reply_diff_markup(self) -> None:
        result = build_comparison(
            make_bundle("run-a", "model-a", "A 的最终回复"),
            make_bundle("run-b", "model-b", "B 的最终回复"),
        )

        self.assertEqual(result["task_id"], "same-task")
        self.assertEqual(result["left"]["model_id"], "model-a")
        self.assertEqual(result["right"]["model_id"], "model-b")
        self.assertEqual(result["turns"][0]["user_query"], "共享问题")
        self.assertEqual(result["turns"][0]["assistant"]["left"], "A 的最终回复")
        self.assertEqual(result["turns"][0]["assistant"]["right"], "B 的最终回复")
        self.assertEqual(result["turns"][0]["input_files"], [{"path": "input.txt", "bytes": 5}])
        turn = result["turns"][0]
        self.assertEqual(turn["changes"]["left"], [{"path": "run-a.txt", "status": "created"}])
        self.assertEqual(turn["changes"]["right"], [{"path": "run-b.txt", "status": "created"}])
        self.assertNotIn("outputs", turn)
        self.assertNotIn("recommended_pairs", turn)

    def test_single_run_view_exposes_query_assistant_and_file_changes(self) -> None:
        result = build_run_view(make_bundle("run-a", "model-a", "A 的最终回复"))

        self.assertEqual(result["kind"], "trajectory")
        self.assertEqual(result["task_id"], "same-task")
        self.assertEqual(result["run"]["model_id"], "model-a")
        self.assertEqual(result["turns"][0]["user_query"], "共享问题")
        self.assertEqual(result["turns"][0]["assistant"], "A 的最终回复")
        self.assertEqual(result["turns"][0]["input_files"], [{"path": "input.txt", "bytes": 5}])
        self.assertEqual(result["turns"][0]["changes"], [{"path": "run-a.txt", "status": "created"}])
        self.assertEqual(result["turns"][0]["evidence"]["assistant"], "A 的最终回复")

    def test_same_run_cannot_be_compared_with_itself(self) -> None:
        bundle = make_bundle("run-a", "model-a", "reply")
        with self.assertRaisesRegex(ValueError, "independent"):
            build_comparison(bundle, bundle)

    def test_task_id_must_match(self) -> None:
        left = make_bundle("run-a", "model-a", "reply")
        right = make_bundle("run-b", "model-b", "reply")
        right.record["task"]["task_id"] = "another-task"
        with self.assertRaisesRegex(ValueError, "same task_id"):
            build_comparison(left, right)


if __name__ == "__main__":
    unittest.main()
