#!/usr/bin/env python3
"""Binary workspace file tests; no real sandbox is created."""

from __future__ import annotations

import hashlib
import io
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch


fake_sandbox_module = types.ModuleType("create_eval_sandbox")
fake_sandbox_module.DEFAULT_PATH = "/bin"
fake_sandbox_module.ROOT = Path("/tmp/nonexistent-run-task-eval-workspace-test")
fake_sandbox_module.create_sandbox = lambda: None
fake_sandbox_module.run = lambda *args, **kwargs: None
sys.modules.setdefault("create_eval_sandbox", fake_sandbox_module)

import run_task_eval as target  # noqa: E402


class FakeFiles:
    def __init__(self) -> None:
        self.writes: list[tuple[str, str | bytes]] = []

    def write(self, path: str, data: str | bytes | io.BufferedReader) -> None:
        stored = data.read() if hasattr(data, "read") else data
        self.writes.append((path, stored))


class FakeSandbox:
    def __init__(self) -> None:
        self.files = FakeFiles()


class RunTaskEvalWorkspaceFilesTest(unittest.TestCase):
    def test_workspace_initialization_preserves_existing_files(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            workdir = Path(temp_dir) / "task_workspace"
            workdir.mkdir()
            existing = {
                "existing.txt": b"existing content",
                ".hidden": b"hidden content",
                "nested/keep.txt": b"nested content",
            }
            for relative, content in existing.items():
                path = workdir / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(content)
            sandbox = FakeSandbox()
            item = {"path": "inputs/prompt.txt", "content": "task input"}

            with patch.object(
                target,
                "run",
                side_effect=lambda _sbx, command: subprocess.run(
                    ["sh", "-c", command], check=True, capture_output=True
                ),
            ):
                target.write_workspace(sandbox, str(workdir), [item], Path(temp_dir))

            for relative, content in existing.items():
                self.assertEqual((workdir / relative).read_bytes(), content)
            self.assertEqual(
                sandbox.files.writes,
                [(f"{workdir}/inputs/prompt.txt", "task input")],
            )

    def test_workspace_initialization_creates_missing_directory(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            workdir = Path(temp_dir) / "tasks" / "new task"
            with patch.object(
                target,
                "run",
                side_effect=lambda _sbx, command: subprocess.run(
                    ["sh", "-c", command], check=True, capture_output=True
                ),
            ):
                target.write_workspace(FakeSandbox(), str(workdir), [], Path(temp_dir))

            self.assertTrue(workdir.is_dir())

    def test_sidecar_binary_is_streamed_to_the_sandbox(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            source_dir = Path(temp_dir)
            asset = source_dir / "assets" / "attachment.pdf"
            asset.parent.mkdir()
            data = b"%PDF-1.7\x00binary-payload"
            asset.write_bytes(data)
            item = {
                "path": "attachment.pdf",
                "source_path": "assets/attachment.pdf",
                "sha256": hashlib.sha256(data).hexdigest(),
            }
            sandbox = FakeSandbox()

            with patch.object(target, "run"):
                target.write_workspace(
                    sandbox,
                    "/workspace",
                    [item],
                    source_dir,
                )

            self.assertEqual(
                sandbox.files.writes,
                [("/workspace/attachment.pdf", data)],
            )
            self.assertEqual(target.workspace_file_size(item, source_dir), len(data))

    def test_sha256_mismatch_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            source_dir = Path(temp_dir)
            asset = source_dir / "attachment.docx"
            asset.write_bytes(b"PK\x03\x04docx-payload")
            item = {
                "path": "attachment.docx",
                "source_path": "attachment.docx",
                "sha256": "0" * 64,
            }
            source = target.resolve_workspace_source(item, source_dir)
            with self.assertRaisesRegex(ValueError, "sha256 mismatch"):
                target.verify_workspace_source(item, source)

    def test_text_workspace_file_remains_utf8_text(self) -> None:
        item = {"path": "说明.md", "content": "中文内容\n"}
        sandbox = FakeSandbox()
        with patch.object(target, "run"):
            target.write_workspace(sandbox, "/workspace", [item], Path.cwd())
        self.assertEqual(sandbox.files.writes, [("/workspace/说明.md", "中文内容\n")])
        self.assertEqual(
            target.workspace_file_size(item, Path.cwd()),
            len("中文内容\n".encode()),
        )

    def test_source_path_cannot_escape_task_directory(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            source_dir = Path(temp_dir) / "tasks"
            source_dir.mkdir()
            item = {"path": "secret.pdf", "source_path": "../secret.pdf"}
            with self.assertRaisesRegex(ValueError, "escapes task directory"):
                target.resolve_workspace_source(item, source_dir)

    def test_turn_attachments_are_named_in_the_effective_message(self) -> None:
        turn = {
            "idx": 2,
            "user_message": "请根据材料回答。",
            "attachments": ["政策.pdf", "竞赛清单.pdf"],
        }
        message = target.build_turn_user_message(turn)
        self.assertTrue(message.startswith("请根据材料回答。"))
        self.assertIn("请先读取附件内容再回答", message)
        self.assertIn("- 政策.pdf", message)
        self.assertIn("- 竞赛清单.pdf", message)

    def test_turn_attachments_are_withheld_until_their_turn(self) -> None:
        policy = {"path": "政策.pdf", "content": "policy"}
        timeline = {"path": "时间表.docx", "content": "timeline"}
        notes = {"path": "说明.txt", "content": "notes"}
        task = {
            "workspace_files": [policy, timeline, notes],
            "turns": [
                {"idx": 1, "user_message": "第一轮"},
                {"idx": 2, "user_message": "第二轮", "attachments": ["政策.pdf"]},
                {"idx": 4, "user_message": "第四轮", "attachments": ["时间表.docx"]},
            ],
        }
        self.assertEqual(target.initial_workspace_files(task), [notes])

        sandbox = FakeSandbox()
        by_path = target.workspace_files_by_path(task["workspace_files"])
        with patch.object(target, "run"):
            staged = target.stage_turn_attachments(
                sandbox,
                "/workspace",
                task["turns"][1],
                by_path,
                Path.cwd(),
            )
        self.assertEqual(staged, ["政策.pdf"])
        self.assertEqual(
            sandbox.files.writes,
            [("/workspace/政策.pdf", "policy")],
        )


if __name__ == "__main__":
    unittest.main()
