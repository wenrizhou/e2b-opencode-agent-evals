#!/usr/bin/env python3
"""run_task_eval 强制脱敏的本地单元测试；不创建真实 sandbox。"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import sys
import tarfile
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
    def test_failure_diagnostics_ignore_expected_artifact_metadata(self) -> None:
        class TaskWithGuard(dict):
            def get(self, key, default=None):
                if key == "expected_artifacts":
                    raise AssertionError("runner must ignore expected_artifacts")
                return super().get(key, default)

        task = TaskWithGuard(
            turns=[],
            expected_artifacts=["fixed/output/name.md"],
        )
        sandbox = types.SimpleNamespace()

        with tempfile.TemporaryDirectory() as temp_dir:
            project_root = Path(temp_dir)
            workspace_diff = {
                "created": ["actual.md"],
                "modified": [],
                "deleted": [],
            }
            with (
                patch.object(target, "safe_remote_read", return_value=None),
                patch.object(
                    target,
                    "download_workspace_artifacts",
                    return_value=({"actual.md": "results/run.artifacts/actual.md"}, workspace_diff),
                ),
            ):
                diagnostics = target.capture_failure_diagnostics(
                    sandbox,
                    base=None,
                    session_id=None,
                    workdir="/workspace",
                    task=task,
                    artifact_dir=project_root / "results" / "run.artifacts",
                    project_root=project_root,
                    baseline_hashes={},
                )

        self.assertEqual(
            diagnostics["artifacts"],
            {"actual.md": "results/run.artifacts/actual.md"},
        )
        self.assertEqual(diagnostics["workspace_diff"], workspace_diff)
        self.assertNotIn("expected_check", diagnostics)

    def test_download_artifacts_keeps_only_created_and_modified_files(self) -> None:
        old_input = b"old input"
        new_input = b"new input"
        unchanged = b"unchanged"
        generated = b"\x89PNG\r\n\x1a\nimage"
        archive_buffer = io.BytesIO()
        with tarfile.open(fileobj=archive_buffer, mode="w") as archive:
            for name, payload in (
                ("./input.txt", new_input),
                ("./unchanged.txt", unchanged),
                ("./output/chart.png", generated),
            ):
                info = tarfile.TarInfo(name)
                info.size = len(payload)
                archive.addfile(info, io.BytesIO(payload))

        class FakeFiles:
            def __init__(self, payload: bytes) -> None:
                self.payload = payload
                self.reads = []

            def read(self, path: str, format: str = "text") -> bytes:
                self.reads.append((path, format))
                return self.payload

        files = FakeFiles(archive_buffer.getvalue())
        sandbox = types.SimpleNamespace(files=files)
        baseline = {
            "input.txt": hashlib.sha256(old_input).hexdigest(),
            "unchanged.txt": hashlib.sha256(unchanged).hexdigest(),
            "deleted.txt": hashlib.sha256(b"deleted").hexdigest(),
        }

        with tempfile.TemporaryDirectory() as temp_dir:
            project_root = Path(temp_dir)
            artifact_dir = project_root / "results" / "run.artifacts"
            with patch.object(target, "run"):
                artifacts, workspace_diff = target.download_workspace_artifacts(
                    sandbox,
                    "/workspace",
                    artifact_dir,
                    project_root,
                    baseline,
                )

            self.assertEqual(
                artifacts,
                {
                    "input.txt": "results/run.artifacts/input.txt",
                    "output/chart.png": "results/run.artifacts/output/chart.png",
                },
            )
            self.assertEqual(
                workspace_diff,
                {
                    "created": ["output/chart.png"],
                    "modified": ["input.txt"],
                    "deleted": ["deleted.txt"],
                },
            )
            self.assertEqual((artifact_dir / "input.txt").read_bytes(), new_input)
            self.assertEqual(
                (artifact_dir / "output" / "chart.png").read_bytes(), generated
            )
            self.assertFalse((artifact_dir / "unchanged.txt").exists())

        self.assertEqual(
            files.reads,
            [("/tmp/eval-workspace-final.tar", "bytes")],
        )

    def test_download_artifacts_rejects_archive_path_traversal(self) -> None:
        archive_buffer = io.BytesIO()
        with tarfile.open(fileobj=archive_buffer, mode="w") as archive:
            payload = b"escape"
            info = tarfile.TarInfo("../escape.txt")
            info.size = len(payload)
            archive.addfile(info, io.BytesIO(payload))

        files = types.SimpleNamespace(
            read=lambda path, format="text": archive_buffer.getvalue()
        )
        sandbox = types.SimpleNamespace(files=files)
        with tempfile.TemporaryDirectory() as temp_dir:
            project_root = Path(temp_dir)
            artifact_dir = project_root / "results" / "run.artifacts"
            with (
                patch.object(target, "run"),
                self.assertRaisesRegex(ValueError, "unsafe workspace path"),
            ):
                target.download_workspace_artifacts(
                    sandbox,
                    "/workspace",
                    artifact_dir,
                    project_root,
                    {},
                )
            self.assertFalse(artifact_dir.exists())

    def test_turn_capture_persists_full_snapshot_when_workspace_changes(self) -> None:
        old_input = b"old input"
        new_input = b"new input"
        unchanged = b"unchanged"
        generated = b"generated output"
        archive_buffer = io.BytesIO()
        with tarfile.open(fileobj=archive_buffer, mode="w") as archive:
            for name, payload in (
                ("./input.txt", new_input),
                ("./unchanged.txt", unchanged),
                ("./output/result.bin", generated),
            ):
                info = tarfile.TarInfo(name)
                info.size = len(payload)
                archive.addfile(info, io.BytesIO(payload))

        class FakeFiles:
            def read(self, path: str, format: str = "text") -> bytes:
                self.last_read = (path, format)
                return archive_buffer.getvalue()

        files = FakeFiles()
        sandbox = types.SimpleNamespace(files=files)
        before_hashes = {
            "input.txt": hashlib.sha256(old_input).hexdigest(),
            "unchanged.txt": hashlib.sha256(unchanged).hexdigest(),
            "deleted.txt": hashlib.sha256(b"deleted").hexdigest(),
        }

        with tempfile.TemporaryDirectory() as temp_dir:
            project_root = Path(temp_dir)
            snapshot_dir = project_root / "results" / "run.snapshots" / "turn_002"
            with patch.object(target, "run"):
                snapshot, workspace_diff, after_hashes = (
                    target.capture_turn_workspace(
                        sandbox,
                        "/workspace",
                        2,
                        snapshot_dir,
                        project_root,
                        before_hashes,
                    )
                )

            self.assertEqual(
                workspace_diff,
                {
                    "created": ["output/result.bin"],
                    "modified": ["input.txt"],
                    "deleted": ["deleted.txt"],
                },
            )
            self.assertEqual(
                after_hashes,
                {
                    "input.txt": hashlib.sha256(new_input).hexdigest(),
                    "unchanged.txt": hashlib.sha256(unchanged).hexdigest(),
                    "output/result.bin": hashlib.sha256(generated).hexdigest(),
                },
            )
            self.assertIsNotNone(snapshot)
            assert snapshot is not None
            self.assertEqual(snapshot["root"], "results/run.snapshots/turn_002")
            self.assertEqual(snapshot["file_count"], 3)
            self.assertEqual(
                [item["path"] for item in snapshot["files"]],
                ["input.txt", "output/result.bin", "unchanged.txt"],
            )
            self.assertEqual((snapshot_dir / "input.txt").read_bytes(), new_input)
            self.assertEqual(
                (snapshot_dir / "output" / "result.bin").read_bytes(), generated
            )
            self.assertEqual(
                (snapshot_dir / "unchanged.txt").read_bytes(), unchanged
            )

        self.assertEqual(
            files.last_read,
            ("/tmp/eval-workspace-turn-2.tar", "bytes"),
        )

    def test_turn_capture_skips_snapshot_when_workspace_is_unchanged(self) -> None:
        unchanged = b"unchanged"
        archive_buffer = io.BytesIO()
        with tarfile.open(fileobj=archive_buffer, mode="w") as archive:
            info = tarfile.TarInfo("./unchanged.txt")
            info.size = len(unchanged)
            archive.addfile(info, io.BytesIO(unchanged))

        files = types.SimpleNamespace(
            read=lambda path, format="text": archive_buffer.getvalue()
        )
        sandbox = types.SimpleNamespace(files=files)
        before_hashes = {
            "unchanged.txt": hashlib.sha256(unchanged).hexdigest(),
        }

        with tempfile.TemporaryDirectory() as temp_dir:
            project_root = Path(temp_dir)
            snapshot_dir = project_root / "results" / "run.snapshots" / "turn_003"
            with patch.object(target, "run"):
                snapshot, workspace_diff, after_hashes = (
                    target.capture_turn_workspace(
                        sandbox,
                        "/workspace",
                        3,
                        snapshot_dir,
                        project_root,
                        before_hashes,
                    )
                )

            self.assertIsNone(snapshot)
            self.assertEqual(
                workspace_diff,
                {"created": [], "modified": [], "deleted": []},
            )
            self.assertEqual(after_hashes, before_hashes)
            self.assertFalse(snapshot_dir.exists())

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

    def test_json_writer_preserves_redacted_examples_after_json_escaping(self) -> None:
        cases = (
            (
                "Authorization: Bearer example-credential-value\nNext line",
                "Authorization: [REDACTED]\nNext line",
            ),
            ('api_key="example-credential-value"', 'api_key="[REDACTED]"'),
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            for raw, expected in cases:
                with self.subTest(raw=raw):
                    path = Path(temp_dir) / "trajectory.json"
                    target.write_sanitized_json(
                        path, {"run_status": "completed", "message": raw}
                    )
                    saved = json.loads(path.read_text(encoding="utf-8"))
                    self.assertEqual(saved["run_status"], "completed")
                    self.assertEqual(saved["message"], expected)
                    self.assertNotIn("example-credential-value", path.read_text())

    def test_known_runtime_secret_check_still_rejects_residual_secret(self) -> None:
        secret = "synthetic-residual-credential-123456789"
        with patch.dict(os.environ, {"EVAL_LLM_API_KEY": secret}, clear=False):
            with self.assertRaisesRegex(target.RedactionError, "known runtime secret"):
                target.assert_no_known_secrets(json.dumps({"message": secret}))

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
