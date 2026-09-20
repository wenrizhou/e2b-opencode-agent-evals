from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

import filter_multimodal


def record_with_content(content: object) -> dict:
    return {
        "request_id": "req-test",
        "request": {
            "messages": [
                {
                    "role": "user",
                    "content": content,
                }
            ]
        },
    }


class FilterMultimodalTest(unittest.TestCase):
    def test_plain_text_is_text_only(self) -> None:
        category, reason = filter_multimodal.classify_record(
            record_with_content("请解释牛顿第二定律")
        )
        self.assertEqual((category, reason), ("text_only", "text_content_only"))

    def test_typed_text_parts_are_not_multimodal(self) -> None:
        category, _ = filter_multimodal.classify_record(
            record_with_content(
                [
                    {"type": "text", "text": "第一部分"},
                    {"type": "input_text", "text": "第二部分"},
                ]
            )
        )
        self.assertEqual(category, "text_only")

    def test_image_file_video_and_audio_parts_are_multimodal(self) -> None:
        parts = [
            {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA=="}},
            {"type": "file", "file": {"file_url": "https://example.com/a.pdf"}},
            {"type": "video_url", "video_url": {"url": "https://example.com/a.mp4"}},
            {"type": "input_audio", "audio_url": {"url": "https://example.com/a.wav"}},
        ]
        for part in parts:
            with self.subTest(part=part["type"]):
                category, _ = filter_multimodal.classify_record(
                    record_with_content([{"type": "text", "text": "分析附件"}, part])
                )
                self.assertEqual(category, "multimodal")

    def test_multimodal_responses_input_is_detected(self) -> None:
        record = {
            "request_id": "req-input",
            "request": {
                "input": [
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "input_image",
                                "image_url": "https://example.com/image.png",
                            }
                        ],
                    }
                ]
            },
        }
        category, _ = filter_multimodal.classify_record(record)
        self.assertEqual(category, "multimodal")

    def test_multimodal_tool_name_does_not_make_text_request_multimodal(self) -> None:
        record = record_with_content("请使用工具完成任务")
        record["request"]["tools"] = [
            {
                "type": "function",
                "function": {"name": "read_image", "parameters": {}},
            }
        ]
        category, _ = filter_multimodal.classify_record(record)
        self.assertEqual(category, "text_only")

    def test_unavailable_or_unrecognized_input_is_unknown(self) -> None:
        cases = [
            {"request_id": "bad", "request": None},
            {"request_id": "empty", "request": {"messages": []}},
            {"request_id": "shape", "request": {"messages": "not-an-array"}},
            record_with_content({"unexpected": "object"}),
        ]
        for record in cases:
            with self.subTest(record=record["request_id"]):
                category, _ = filter_multimodal.classify_record(record)
                self.assertEqual(category, "unknown")

    def test_filter_file_preserves_each_record_in_exactly_one_output(self) -> None:
        records = [
            record_with_content("纯文本"),
            record_with_content(
                [
                    {"type": "text", "text": "看图"},
                    {
                        "type": "image_url",
                        "image_url": {"url": "data:image/png;base64,AA=="},
                    },
                ]
            ),
            {"request_id": "bad", "request": None},
        ]

        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            input_path = root / "input.jsonl"
            text_path = root / "text.jsonl"
            multimodal_path = root / "multimodal.jsonl"
            unknown_path = root / "unknown.jsonl"
            input_path.write_text(
                "".join(
                    json.dumps(record, ensure_ascii=False) + "\n"
                    for record in records
                ),
                encoding="utf-8",
            )

            stats = filter_multimodal.filter_file(
                input_path,
                text_path,
                multimodal_path,
                unknown_path,
                progress_every=100,
            )

            outputs = [
                json.loads(path.read_text(encoding="utf-8"))
                for path in (text_path, multimodal_path, unknown_path)
            ]

        self.assertEqual(stats["records"], 3)
        self.assertEqual(stats["text_only"], 1)
        self.assertEqual(stats["multimodal"], 1)
        self.assertEqual(stats["unknown"], 1)
        self.assertEqual(
            [record["request_id"] for record in outputs],
            ["req-test", "req-test", "bad"],
        )


if __name__ == "__main__":
    unittest.main()
