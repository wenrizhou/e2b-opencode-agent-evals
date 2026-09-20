from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

import extract_user_prompts


class ExtractUserPromptsTest(unittest.TestCase):
    def test_extracts_one_output_per_source_record_without_changing_messages(self) -> None:
        messages = [
            {"role": "system", "content": "You are helpful."},
            {"role": "user", "content": "First question"},
            {"role": "assistant", "content": None, "tool_calls": [{"id": "call_1"}]},
            {
                "role": "tool",
                "content": "tool result",
                "tool_call_id": "call_1",
            },
        ]
        request = {
            "model": "source-model",
            "messages": messages,
            "temperature": 0.7,
            "tools": [{"type": "function", "function": {"name": "lookup"}}],
            "tool_choice": "auto",
            "response_format": {"type": "json_object"},
        }
        source = {
            "request_id": "req-1",
            "request_content": json.dumps(request, ensure_ascii=False),
            "response_content": "ignored",
        }

        output, error = extract_user_prompts.extract_record(source)

        self.assertIsNone(error)
        self.assertEqual(output["request_id"], "req-1")
        self.assertEqual(output["request"]["messages"], messages)
        self.assertEqual(output["request"]["tools"], request["tools"])
        self.assertNotIn("model", output["request"])
        self.assertNotIn("temperature", output["request"])

    def test_preserves_invalid_request_content_instead_of_dropping_row(self) -> None:
        source = {
            "request_id": "req-bad",
            "request_content": '{"messages":[{"role":"user","content":“Hi”}]}',
        }

        output, error = extract_user_prompts.extract_record(source)

        self.assertEqual(error, "invalid_json")
        self.assertEqual(output["request_id"], "req-bad")
        self.assertIsNone(output["request"])
        self.assertEqual(output["request_content_raw"], source["request_content"])
        self.assertEqual(output["parse_error"]["type"], "invalid_json")

    def test_file_extraction_keeps_record_count_and_order(self) -> None:
        source_records = [
            {
                "request_id": "req-1",
                "request_content": json.dumps(
                    {"messages": [{"role": "user", "content": "one"}]}
                ),
            },
            {
                "request_id": "req-2",
                "request_content": json.dumps(
                    {
                        "messages": [
                            {"role": "user", "content": "two"},
                            {"role": "assistant", "content": "answer"},
                        ]
                    }
                ),
            },
            {
                "request_id": "req-3",
                "request_content": "not json",
            },
        ]

        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            input_path = root / "input.jsonl"
            output_path = root / "output.jsonl"
            input_path.write_text(
                "".join(
                    json.dumps(record, ensure_ascii=False) + "\n"
                    for record in source_records
                ),
                encoding="utf-8",
            )

            stats = extract_user_prompts.extract_file(
                input_path,
                output_path,
                progress_every=100,
            )
            outputs = [
                json.loads(line)
                for line in output_path.read_text(encoding="utf-8").splitlines()
            ]

        self.assertEqual(stats["records"], 3)
        self.assertEqual(stats["written"], 3)
        self.assertEqual([item["request_id"] for item in outputs], [
            "req-1",
            "req-2",
            "req-3",
        ])
        self.assertEqual(
            outputs[1]["request"]["messages"][-1]["role"],
            "assistant",
        )
        self.assertEqual(outputs[2]["parse_error"]["type"], "invalid_json")


if __name__ == "__main__":
    unittest.main()
