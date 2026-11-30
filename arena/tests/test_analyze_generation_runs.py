"""Offline tests for generation attempt analysis."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

import sys

ARENA = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ARENA))

import analyze_generation_runs as analysis


class GenerationAnalysisTests(unittest.TestCase):
    def write_json(self, path: Path, value) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")

    def test_timeout_retry_chain_and_turn_rows(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / ".generation"
            attempt = root / "attempts" / "Model-A" / "task-1" / "outer-1"
            retry_attempt = root / "attempts" / "Model-A" / "task-1" / "outer-2"
            self.write_json(root / "manifest.json", {"turn_wait": 2400})
            self.write_json(root / "batch_1.json", {
                "counts": {"failed": 1},
                "retry_failed": True,
                "results": [{
                    "task_id": "task-1",
                    "status": "failed",
                    "attempt": ".generation/attempts/Model-A/task-1/outer-1",
                    "runner_attempts": 2,
                }],
            })
            self.write_json(root / "batch_2.json", {
                "counts": {"completed": 1},
                "retry_failed": False,
                "results": [{
                    "task_id": "task-1",
                    "status": "completed",
                    "attempt": ".generation/attempts/Model-A/task-1/outer-2",
                    "runner_attempts": 1,
                }],
            })
            self.write_json(attempt / "request.json", {"started_ns": 1})
            self.write_json(attempt / "batch_summary_1.json", [{
                "task_id": "task-1", "ok": True, "attempts": 2,
            }])
            self.write_json(attempt / "task__first.failure.json", {
                "run_status": "failed",
                "stage": "turn_1",
                "current_turn": 1,
                "error": {
                    "type": "TurnTimeoutError",
                    "message": "turn 1 请求提前退出（EXIT:124）",
                },
                "turn_timings": [
                    {"idx": 1, "elapsed_s": 2401.2, "status": "failed"},
                ],
            })
            self.write_json(attempt / "task__retry1.failure.json", {
                "run_status": "failed",
                "stage": "turn_1",
                "current_turn": 1,
                "error": {
                    "type": "RuntimeError",
                    "message": "turn 1 超时，现场诊断如下:",
                },
                "turn_timings": [
                    {"idx": 1, "elapsed_s": 4801.2, "status": "failed"},
                ],
            })
            self.write_json(retry_attempt / "request.json", {"started_ns": 2})
            self.write_json(retry_attempt / "batch_summary_2.json", [{
                "task_id": "task-1", "ok": True, "attempts": 1,
            }])
            self.write_json(retry_attempt / "task__success.trajectory.json", {
                "run_status": "completed",
                "turn_timings": [
                    {"idx": 1, "elapsed_s": 21.5, "status": "completed"},
                    {"idx": 2, "elapsed_s": 5.2, "status": "completed"},
                ],
            })

            report = analysis.analyze([
                analysis.RunSpec("Model-A", root),
            ])
            task = report["tasks"][0]
            self.assertEqual(task["final_status"], "completed")
            self.assertEqual(task["failure_count"], 2)
            self.assertEqual(task["failed_turns"], [1])
            self.assertEqual(task["retry_count_until_success"], 2)
            self.assertEqual(task["runner_attempts_until_success"], [2, 1])
            self.assertEqual(task["runner_retries_until_success"], 1)
            self.assertEqual(task["total_retries_until_success"], 2)
            self.assertTrue(task["retry_same_reason"])
            self.assertEqual(len(report["turns"]), 4)
            self.assertEqual(
                sum(row["is_failure_turn"] for row in report["turns"]),
                2,
            )

    def test_roots_file_accepts_report_inputs_shape(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / ".generation"
            root.mkdir(parents=True)
            roots = Path(temporary) / "roots.json"
            roots.write_text(json.dumps({"inputs": [{
                "model": "Model-A", "generation_root": str(root),
            }]}), encoding="utf-8")
            specs = analysis.load_root_specs([], roots)
            self.assertEqual(specs, [analysis.RunSpec("Model-A", root.resolve())])


if __name__ == "__main__":
    unittest.main()
