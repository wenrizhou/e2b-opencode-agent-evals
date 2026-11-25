#!/usr/bin/env python3
"""run_task_eval 的整题超时重试测试；不创建真实 sandbox。"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import Mock, patch


fake_sandbox_module = types.ModuleType("create_eval_sandbox")
fake_sandbox_module.DEFAULT_PATH = "/bin"
fake_sandbox_module.ROOT = Path("/tmp/nonexistent-run-task-eval-timeout-test")
fake_sandbox_module.create_sandbox = lambda: None
fake_sandbox_module.run = lambda *args, **kwargs: None
sys.modules.setdefault("create_eval_sandbox", fake_sandbox_module)

import run_task_eval as target  # noqa: E402


def task_failure(*, timed_out: bool, run_attempt: int = 0) -> target.TaskRunFailed:
    return target.TaskRunFailed(
        "failed",
        stage="turn_1",
        current_turn=1,
        failure_path=Path(f"/tmp/attempt-{run_attempt}.failure.json"),
        log_path=Path(f"/tmp/attempt-{run_attempt}.run.log"),
        tool_usage={},
        timed_out=timed_out,
        run_attempt=run_attempt,
    )


class RunTaskEvalTimeoutRetryTest(unittest.TestCase):
    def test_exit_124_is_classified_as_turn_timeout(self) -> None:
        sandbox = types.SimpleNamespace(
            files=types.SimpleNamespace(write=Mock()),
            commands=types.SimpleNamespace(run=Mock()),
        )
        command_results = [
            types.SimpleNamespace(stdout="", stderr=""),
            types.SimpleNamespace(stdout="EXIT:124", stderr=""),
        ]

        with (
            patch.object(target, "run", side_effect=command_results),
            patch.object(target, "safe_remote_read", return_value=""),
            self.assertRaises(target.TurnTimeoutError),
        ):
            target.send_turn(
                sandbox,
                "http://127.0.0.1:4096",
                "/workspace",
                "session-id",
                1,
                "user message",
                "model-id",
                300,
            )

    def test_timeout_retries_whole_task_once_with_600_seconds(self) -> None:
        first_failure = task_failure(timed_out=True)
        with tempfile.TemporaryDirectory() as temp_dir:
            with patch.object(
                target,
                "run_one_task",
                side_effect=[first_failure, {"path": "retry.trajectory.json"}],
            ) as run_one_task:
                result, attempts = target.run_task_with_timeout_retry(
                    {"task_id": "task-1"},
                    out_dir=Path(temp_dir),
                    force=False,
                    initial_turn_wait_s=300,
                    keep_sandbox=False,
                )

        self.assertEqual(result["path"], "retry.trajectory.json")
        self.assertEqual(attempts, 2)
        self.assertEqual(run_one_task.call_count, 2)
        self.assertEqual(run_one_task.call_args_list[0].kwargs["turn_wait_s"], 300)
        self.assertEqual(run_one_task.call_args_list[0].kwargs["run_attempt"], 0)
        self.assertEqual(run_one_task.call_args_list[1].kwargs["turn_wait_s"], 600)
        self.assertEqual(run_one_task.call_args_list[1].kwargs["run_attempt"], 1)

    def test_timeout_retry_can_be_raised_through_environment(self) -> None:
        first_failure = task_failure(timed_out=True)
        with tempfile.TemporaryDirectory() as temp_dir:
            with (
                patch.dict(os.environ, {"OPENCODE_RETRY_TURN_WAIT": "1200"}),
                patch.object(
                    target,
                    "run_one_task",
                    side_effect=[first_failure, {"path": "retry.trajectory.json"}],
                ) as run_one_task,
            ):
                _, attempts = target.run_task_with_timeout_retry(
                    {"task_id": "task-1"},
                    out_dir=Path(temp_dir),
                    force=False,
                    initial_turn_wait_s=600,
                    keep_sandbox=False,
                )

        self.assertEqual(attempts, 2)
        self.assertEqual(run_one_task.call_args_list[0].kwargs["turn_wait_s"], 600)
        self.assertEqual(run_one_task.call_args_list[1].kwargs["turn_wait_s"], 1200)

    def test_non_timeout_failure_is_not_retried(self) -> None:
        failure = task_failure(timed_out=False)
        with (
            patch.object(target, "run_one_task", side_effect=failure) as run_one_task,
            self.assertRaises(target.TaskRunFailed),
        ):
            target.run_task_with_timeout_retry(
                {"task_id": "task-1"},
                out_dir=Path("/tmp"),
                force=False,
                initial_turn_wait_s=300,
                keep_sandbox=False,
            )

        run_one_task.assert_called_once()

    def test_timeout_new_sandboxes_keep_the_same_model_request_configuration(self) -> None:
        from opencode_runtime_config import render_runtime_opencode_config
        repository_config = Path(__file__).with_name("opencode.json")
        seen = []

        def attempt(task, **kwargs):
            config = json.loads(render_runtime_opencode_config(repository_config, "candidate"))
            seen.append((kwargs["turn_wait_s"], config["provider"]["openai"]["models"]["candidate"]["options"]))
            if kwargs["run_attempt"] == 0:
                raise task_failure(timed_out=True)
            return {"path": "retry.trajectory.json"}

        with (
            patch.dict(os.environ, {"EVAL_LLM_EXTRA_BODY": '{"chat_template_kwargs":{"enable_thinking":false}}'}),
            patch.object(target, "run_one_task", side_effect=attempt),
        ):
            _, attempts = target.run_task_with_timeout_retry(
                {"task_id": "task-1"}, out_dir=Path("/tmp"), force=True,
                initial_turn_wait_s=300, keep_sandbox=False,
            )
        self.assertEqual(attempts, 2)
        self.assertEqual([wait for wait, _ in seen], [300, 600])
        self.assertEqual(seen[0][1], seen[1][1])
        self.assertIs(seen[1][1]["chat_template_kwargs"]["enable_thinking"], False)

    def test_second_failure_is_returned_to_batch_loop(self) -> None:
        first_failure = task_failure(timed_out=True)
        second_failure = task_failure(timed_out=False, run_attempt=1)
        with (
            patch.object(
                target,
                "run_one_task",
                side_effect=[first_failure, second_failure],
            ) as run_one_task,
            self.assertRaises(target.TaskRunFailed) as raised,
        ):
            target.run_task_with_timeout_retry(
                {"task_id": "task-1"},
                out_dir=Path("/tmp"),
                force=False,
                initial_turn_wait_s=300,
                keep_sandbox=False,
            )

        self.assertIs(raised.exception, second_failure)
        self.assertEqual(run_one_task.call_count, 2)


if __name__ == "__main__":
    unittest.main()
