#!/usr/bin/env python3
"""run_task_eval 强制脱敏的本地单元测试；不创建真实 sandbox。"""

from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch


# 本机不一定安装集群使用的 e2b 包。脱敏函数不依赖 e2b，因此用一个最小假模块
# 隔离导入，确保这些测试不会创建 sandbox 或发起网络请求。
fake_sandbox_module = types.ModuleType("create_eval_sandbox")
fake_sandbox_module.DEFAULT_PATH = "/bin"
fake_sandbox_module.ROOT = Path("/tmp/nonexistent-run-task-eval-redaction-test")
fake_sandbox_module.create_sandbox = lambda: None
fake_sandbox_module.run = lambda *args, **kwargs: None
sys.modules.setdefault("create_eval_sandbox", fake_sandbox_module)

import run_task_eval as target  # noqa: E402


class RunTaskEvalRedactionTest(unittest.TestCase):
    def test_runtime_secret_is_replaced_without_needing_known_key_format(self) -> None:
        secret = "opaque-runtime-credential-123456789"
        with patch.dict(os.environ, {"EVAL_LLM_API_KEY": secret}, clear=False):
            safe = target.redact_text(
                f"OPENAI_API_KEY={secret}\nmessage contains {secret} twice: {secret}"
            )

        self.assertNotIn(secret, safe)
        self.assertEqual(safe.count(target.REDACTION_REPLACEMENT), 3)
        self.assertIn("OPENAI_API_KEY=[REDACTED]", safe)

    def test_nested_sensitive_fields_are_redacted_but_usage_is_preserved(self) -> None:
        raw = {
            "apiKey": "plain-credential-value",
            "nested": {
                "access_token": "another-credential-value",
                "token": "third-credential-value",
            },
            "usage": {
                "prompt_tokens": 6578,
                "completion_tokens": 121,
                "total_tokens": 6699,
            },
        }

        safe = target.sanitize(raw)

        self.assertEqual(safe["apiKey"], target.REDACTION_REPLACEMENT)
        self.assertEqual(safe["nested"]["access_token"], target.REDACTION_REPLACEMENT)
        self.assertEqual(safe["nested"]["token"], target.REDACTION_REPLACEMENT)
        self.assertEqual(safe["usage"], raw["usage"])

    def test_common_text_formats_are_redacted_and_idempotent(self) -> None:
        raw = (
            "Authorization: Bearer abcdefghijklmnopqrstuvwxyz\n"
            "url=https://example.test/run?access_token=query-secret-value\n"
            'config={"client_secret": "json-secret-value"}\n'
            "token=plain-token-value\n"
            "prompt_tokens=6578\n"
            "fallback=sk-1234567890abcdef"
        )

        safe = target.redact_text(raw)

        self.assertNotIn("abcdefghijklmnopqrstuvwxyz", safe)
        self.assertNotIn("query-secret-value", safe)
        self.assertNotIn("json-secret-value", safe)
        self.assertNotIn("plain-token-value", safe)
        self.assertNotIn("sk-1234567890abcdef", safe)
        self.assertIn("prompt_tokens=6578", safe)
        self.assertEqual(target.redact_text(safe), safe)

    def test_logger_redacts_file_and_console(self) -> None:
        secret = "logger-runtime-credential-123456789"
        with tempfile.TemporaryDirectory() as temp_dir:
            log_path = Path(temp_dir) / "task.run.log"
            output = io.StringIO()
            with patch.dict(os.environ, {"EVAL_LLM_API_KEY": secret}, clear=False):
                with contextlib.redirect_stdout(output):
                    logger = target.TaskLogger(log_path)
                    logger.block(
                        "TOOL OUTPUT",
                        f"EVAL_LLM_API_KEY={secret}\nprompt_tokens=123",
                    )

            persisted = log_path.read_text(encoding="utf-8")
            console = output.getvalue()

        self.assertNotIn(secret, persisted)
        self.assertNotIn(secret, console)
        self.assertIn("EVAL_LLM_API_KEY=[REDACTED]", persisted)
        self.assertIn("prompt_tokens=123", persisted)

    def test_json_writer_redacts_nested_tool_output(self) -> None:
        secret = "writer-runtime-credential-123456789"
        value = {
            "messages": [
                {
                    "parts": [
                        {
                            "type": "tool",
                            "state": {
                                "output": f"OPENAI_API_KEY={secret}",
                            },
                        }
                    ]
                }
            ],
            "tokens": {"input": 10, "output": 20, "total": 30},
        }
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "trajectory.json"
            with patch.dict(os.environ, {"EVAL_LLM_API_KEY": secret}, clear=False):
                target.write_sanitized_json(path, value)
            persisted = path.read_text(encoding="utf-8")
            parsed = json.loads(persisted)

        self.assertNotIn(secret, persisted)
        self.assertIn("OPENAI_API_KEY=[REDACTED]", persisted)
        self.assertEqual(parsed["tokens"], value["tokens"])

    def test_json_writer_fails_closed_without_persisting_input(self) -> None:
        class NotJsonSerializable:
            pass

        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "failure.json"
            with self.assertRaises(target.RedactionError):
                target.write_sanitized_json(
                    path,
                    {
                        "unsafe_payload": NotJsonSerializable(),
                        "apiKey": "must-not-be-persisted",
                    },
                )
            persisted = path.read_text(encoding="utf-8")
            parsed = json.loads(persisted)

        self.assertNotIn("must-not-be-persisted", persisted)
        self.assertEqual(parsed["run_status"], "redaction_failed")
        self.assertTrue(parsed["redaction"]["fail_closed"])


if __name__ == "__main__":
    unittest.main()
