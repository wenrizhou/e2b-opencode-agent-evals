from __future__ import annotations

import hashlib
import io
import tempfile
import unittest
import zipfile
from pathlib import Path

from trajectory_viewer.file_access import FileResolutionError, FileResolver
from trajectory_viewer.file_diff import side_by_side_rows
from trajectory_viewer.file_preview import preview_payload
from trajectory_viewer.run_bundle import RunBundle


def zip_bytes(files: dict[str, str]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for path, content in files.items():
            archive.writestr(path, content)
    return buffer.getvalue()


class FileAccessTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        source_dir = self.root / "data"
        source_dir.mkdir()
        self.source = source_dir / "run-a.trajectory.json"
        self.source.write_text("{}", encoding="utf-8")

        asset = self.root / "task_assets" / "same-task" / "input.txt"
        asset.parent.mkdir(parents=True)
        asset.write_text("initial\n", encoding="utf-8")

        turn_1 = source_dir / "run-a.snapshots" / "turn_001"
        turn_1.mkdir(parents=True)
        (turn_1 / "input.txt").write_text("changed by model\n", encoding="utf-8")
        (turn_1 / "output.txt").write_text("created\n", encoding="utf-8")

        turn_2 = source_dir / "run-a.snapshots" / "turn_002"
        turn_2.mkdir(parents=True)
        (turn_2 / "input.txt").write_text("changed by model\n", encoding="utf-8")

        def manifest(turn: int, paths: list[str]) -> dict:
            return {
                "root": f"data/run-a.snapshots/turn_{turn:03d}",
                "files": [
                    {
                        "path": path,
                        "bytes": (source_dir / "run-a.snapshots" / f"turn_{turn:03d}" / path).stat().st_size,
                        "sha256": hashlib.sha256(
                            (source_dir / "run-a.snapshots" / f"turn_{turn:03d}" / path).read_bytes()
                        ).hexdigest(),
                        "snapshot_path": f"data/run-a.snapshots/turn_{turn:03d}/{path}",
                    }
                    for path in paths
                ],
            }

        record = {
            "model": {"model_id": "model-a"},
            "task": {
                "task_id": "same-task",
                "workspace_files": [{"path": "input.txt", "bytes": 8}],
                "turns": [
                    {"idx": 1, "user_message": "q1", "attachments": ["input.txt"]},
                    {"idx": 2, "user_message": "q2", "attachments": []},
                ],
            },
            "turn_logs": [
                {
                    "idx": 1,
                    "workspace_diff": {"created": ["output.txt"], "modified": ["input.txt"], "deleted": []},
                    "workspace_snapshot": manifest(1, ["input.txt", "output.txt"]),
                },
                {
                    "idx": 2,
                    "workspace_diff": {"created": [], "modified": [], "deleted": ["output.txt"]},
                    "workspace_snapshot": manifest(2, ["input.txt"]),
                },
            ],
        }
        self.bundle = RunBundle("run-a", record, {}, self.source, self.root)
        self.resolver = FileResolver(self.bundle)

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_input_before_after_and_deleted_versions_are_resolved(self) -> None:
        self.assertEqual(self.resolver.resolve_input("input.txt").read_bytes(), b"initial\n")
        self.assertEqual(self.resolver.resolve_before(1, "input.txt").read_bytes(), b"initial\n")
        self.assertEqual(self.resolver.resolve_after(1, "input.txt").read_bytes(), b"changed by model\n")
        self.assertEqual(self.resolver.resolve_before(2, "output.txt").read_bytes(), b"created\n")
        self.assertIsNone(self.resolver.resolve_after(2, "output.txt"))

    def test_unsafe_paths_are_rejected(self) -> None:
        with self.assertRaises(FileResolutionError):
            self.resolver.resolve_input("../secret.txt")

    def test_text_preview_and_side_by_side_diff(self) -> None:
        payload = preview_payload("input.txt", b"one\ntwo\n", limit=4)
        self.assertEqual(payload["kind"], "text")
        self.assertFalse(payload["complete"])
        rows = side_by_side_rows("one\ntwo", "one\nthree")
        self.assertEqual(rows[1]["left_kind"], "delete")
        self.assertEqual(rows[1]["right_kind"], "add")

    def test_plain_text_with_binary_extension_is_previewed_with_warning(self) -> None:
        cases = {
            "fake.docx": "Word 文档",
            "fake.xlsx": "Excel 工作簿",
            "fake.pdf": "PDF 文档",
            "fake.png": "PNG 图片",
            "fake.bin": ".bin 格式文件",
        }
        for path, label in cases.items():
            with self.subTest(path=path):
                payload = preview_payload(path, b"plain text output")
                self.assertEqual(payload["kind"], "text")
                self.assertEqual(payload["text"], "plain text output")
                self.assertEqual(
                    payload["format_warning"],
                    f"文件扩展名为 {Path(path).suffix}，但内容不是有效的 {label}；以上内容已按纯文本展示。",
                )

    def test_gb18030_text_with_docx_extension_is_detected(self) -> None:
        payload = preview_payload("结果.docx", "中文内容".encode("gb18030"))

        self.assertEqual(payload["kind"], "text")
        self.assertEqual(payload["text"], "中文内容")
        self.assertIn("不是有效的 Word 文档", payload["format_warning"])

    def test_valid_docx_and_xlsx_are_extracted_without_warning(self) -> None:
        docx = zip_bytes({
            "word/document.xml": (
                '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                "<w:body><w:p><w:r><w:t>Valid Word</w:t></w:r></w:p></w:body></w:document>"
            ),
        })
        xlsx = zip_bytes({
            "xl/workbook.xml": '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"/>',
            "xl/sharedStrings.xml": (
                '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                "<si><t>Valid Excel</t></si></sst>"
            ),
            "xl/worksheets/sheet1.xml": (
                '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                '<sheetData><row><c t="s"><v>0</v></c></row></sheetData></worksheet>'
            ),
        })

        docx_payload = preview_payload("valid.docx", docx)
        xlsx_payload = preview_payload("valid.xlsx", xlsx)

        self.assertEqual(docx_payload["text"], "Valid Word")
        self.assertIsNone(docx_payload["format_warning"])
        self.assertIn("Valid Excel", xlsx_payload["text"])
        self.assertIsNone(xlsx_payload["format_warning"])

    def test_docx_with_backslash_archive_paths_is_extracted(self) -> None:
        docx = zip_bytes({
            "word\\document.xml": (
                '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                "<w:body><w:p><w:r><w:t>兼容 Word</w:t></w:r></w:p></w:body></w:document>"
            ),
        })

        payload = preview_payload("nonstandard.docx", docx)

        self.assertEqual(payload["kind"], "text")
        self.assertEqual(payload["text"], "兼容 Word")
        self.assertIsNone(payload["format_warning"])

    def test_recognized_binary_signatures_are_not_forced_to_text(self) -> None:
        png = preview_payload("image.png", b"\x89PNG\r\n\x1a\n\x00binary")
        pdf = preview_payload("document.pdf", b"%PDF-1.7\nbinary")
        unknown = preview_payload("archive.bin", b"\x00\x01\x02\x03")

        self.assertEqual(png["kind"], "image")
        self.assertEqual(pdf["kind"], "pdf")
        self.assertEqual(unknown["kind"], "binary")
        self.assertNotIn("format_warning", unknown)


if __name__ == "__main__":
    unittest.main()
