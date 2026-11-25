from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from trajectory_viewer.battle_results import BattleResultCatalog, HumanAnnotationCatalog


def record(session_id: str, model_id: str) -> dict:
    return {"session": {"id": session_id}, "model": {"model_id": model_id}}


class BattleResultCatalogTest(unittest.TestCase):
    def test_resolves_and_swaps_direction_for_reversed_runs(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "results.jsonl"
            path.write_text(
                json.dumps(
                    {
                        "index": 3,
                        "uid": "u3",
                        "task_id": "task-3",
                        "model_a": "model-a",
                        "model_b": "model-b",
                        "session_a": "session-a",
                        "session_b": "session-b",
                        "human_verdict": "a_better",
                        "machine_verdict": "b_better",
                        "machine_decided_by": "judge",
                        "machine_judge_model": "judge-model",
                        "machine_reason": "Original A is better than original B.",
                        "exact_match": False,
                        "coarse_match": False,
                    }
                )
                + "\n",
                encoding="utf-8",
            )
            catalog = BattleResultCatalog(path)
            result = catalog.resolve("task-3", record("session-b", "model-b"), record("session-a", "model-a"))

        self.assertEqual(result["status"], "available")
        battle = result["battles"][0]
        self.assertFalse(battle["same_direction"])
        self.assertEqual(battle["human_verdict"], "b_better")
        self.assertEqual(battle["machine_verdict"], "a_better")
        self.assertFalse(battle["exact_match"])
        self.assertEqual(battle["machine_reason"], "Original A is better than original B.")
        self.assertEqual(battle["machine_judge_model"], "judge-model")
        self.assertEqual(battle["canonical_model_a"], "model-a")
        self.assertEqual(battle["canonical_model_b"], "model-b")

    def test_missing_pair_is_explicit(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "results.jsonl"
            path.write_text("", encoding="utf-8")
            result = BattleResultCatalog(path).resolve(
                "task", record("session-a", "model-a"), record("session-b", "model-b")
            )
        self.assertEqual(result["status"], "missing")
        self.assertEqual(result["battles"], [])


class HumanAnnotationCatalogTest(unittest.TestCase):
    def test_resolves_turn_and_checkpoint_results_and_ignores_quality_repeats(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "annotations.json"
            row = {
                "question_id": "task-1__uid-1",
                "范围": "turn",
                "轮次号": "1",
                "侧别": "a",
                "原始标签ID": "task-1.t1.rubric_1",
                "运行标签ID": "task-1.t1.rubric_1#a",
                "标签名称": "是否完成任务？",
                "标签结果": "yes",
                "维度": "task_fulfillment",
            }
            turn = {
                "question_id": "task-1__uid-1",
                "范围": "turn",
                "轮次号": "1",
                "侧别": "turn",
                "原始标签ID": "tag-official-trajectory-turn-winner",
                "标签结果": "A 更好",
            }
            path.write_text(
                json.dumps({
                    "最终结果": [turn, row],
                    "质检结果": [{**row, "标签结果": ""}],
                }, ensure_ascii=False),
                encoding="utf-8",
            )
            result = HumanAnnotationCatalog([path]).resolve("task-1", "uid-1")

        self.assertEqual(result["status"], "available")
        self.assertEqual(result["overall"], None)
        self.assertEqual(result["turns"][0]["verdict"], "a_better")
        self.assertEqual(result["turns"][0]["sides"]["a"][0]["result"], "yes")

    def test_current_export_without_turns_is_overall_only(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "annotations.json"
            path.write_text(json.dumps({"最终结果": [{
                "question_id": "task-1__uid-1",
                "范围": "global",
                "标签结果": "都不好",
            }]}, ensure_ascii=False), encoding="utf-8")
            result = HumanAnnotationCatalog([path]).resolve("task-1", "uid-1")
        self.assertEqual(result["status"], "overall_only")
        self.assertEqual(result["overall"], "both_bad")

    def test_reversed_history_swaps_verdict_sides_and_notes(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "annotations.json"
            rows = [
                {
                    "question_id": "task-1__uid-1",
                    "范围": "global",
                    "标签结果": "A 更好",
                },
                {
                    "question_id": "task-1__uid-1",
                    "范围": "turn",
                    "轮次号": "1",
                    "侧别": "turn",
                    "标签结果": "A 更好",
                },
                {
                    "question_id": "task-1__uid-1",
                    "范围": "turn",
                    "轮次号": "1",
                    "侧别": "a",
                    "原始标签ID": "rubric-1",
                    "标签名称": "原始 A 检查项",
                    "标签结果": "yes",
                    "维度": "quality",
                },
                {
                    "question_id": "task-1__uid-1",
                    "范围": "turn",
                    "轮次号": "1",
                    "侧别": "a",
                    "原始标签ID": "rubric-1.notes",
                    "标签结果": "原始 A 备注",
                },
                {
                    "question_id": "task-1__uid-1",
                    "范围": "turn",
                    "轮次号": "1",
                    "侧别": "b",
                    "原始标签ID": "rubric-1",
                    "标签名称": "原始 B 检查项",
                    "标签结果": "no",
                    "维度": "quality",
                },
                {
                    "question_id": "task-1__uid-1",
                    "范围": "turn",
                    "轮次号": "1",
                    "侧别": "b",
                    "原始标签ID": "rubric-1.notes",
                    "标签结果": "原始 B 备注",
                },
            ]
            path.write_text(json.dumps({"最终结果": rows}, ensure_ascii=False), encoding="utf-8")
            result = HumanAnnotationCatalog([path]).resolve("task-1", "uid-1", reverse=True)

        self.assertEqual(result["overall"], "b_better")
        turn = result["turns"][0]
        self.assertEqual(turn["verdict"], "b_better")
        self.assertEqual(turn["sides"]["a"][0]["result"], "no")
        self.assertEqual(turn["sides"]["a"][0]["note"], "原始 B 备注")
        self.assertEqual(turn["sides"]["b"][0]["result"], "yes")
        self.assertEqual(turn["sides"]["b"][0]["note"], "原始 A 备注")


if __name__ == "__main__":
    unittest.main()
