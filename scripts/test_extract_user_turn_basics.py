from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

import extract_user_turn_basics as extractor


def source_record(request_id: str, messages: list) -> dict:
    return {
        "request_id": request_id,
        "request": {
            "messages": messages,
            "tools": [{"type": "function", "function": {"name": "read_image"}}],
        },
    }


class ExtractUserTurnBasicsTest(unittest.TestCase):
    def test_single_turn_keeps_system_and_one_user(self) -> None:
        source = source_record(
            "req-single",
            [
                {"role": "system", "content": "简洁回答。"},
                {"role": "user", "content": "天空为什么是蓝色的？"},
            ],
        )

        output, category = extractor.extract_record(source)

        self.assertEqual(category, "single_turn")
        self.assertEqual(output["request_id"], "req-single")
        self.assertEqual(output["system_messages"], [{"content": "简洁回答。"}])
        self.assertEqual(
            output["user_questions"],
            [{"turn_index": 1, "content": "天空为什么是蓝色的？"}],
        )
        self.assertEqual(output["user_turn_count"], 1)
        self.assertEqual(
            output["first_user_hash"],
            extractor.hash_value("天空为什么是蓝色的？"),
        )
        self.assertEqual(
            output["system_first_user_hash"],
            extractor.hash_value(
                {
                    "system_messages": ["简洁回答。"],
                    "user": "天空为什么是蓝色的？",
                }
            ),
        )
        self.assertEqual(
            output["user_sequence_hash"],
            extractor.hash_value(["天空为什么是蓝色的？"]),
        )
        self.assertEqual(output["linkage"]["full_message_count"], 2)
        self.assertNotIn("extraction_error", output)

    def test_multi_turn_keeps_all_user_questions_and_indexes(self) -> None:
        source = source_record(
            "req-multi",
            [
                {"role": "system", "content": "你是学习规划助手。"},
                {"role": "user", "content": "帮我制定学习计划。"},
                {"role": "assistant", "content": "有哪些科目？"},
                {"role": "user", "content": "数学、物理和历史。"},
                {"role": "user", "content": "每天三个小时。"},
            ],
        )

        output, category = extractor.extract_record(source)

        self.assertEqual(category, "multi_turn")
        self.assertEqual(
            [item["turn_index"] for item in output["user_questions"]],
            [1, 2, 3],
        )
        self.assertEqual(
            [item["content"] for item in output["user_questions"]],
            ["帮我制定学习计划。", "数学、物理和历史。", "每天三个小时。"],
        )
        self.assertEqual(output["user_turn_count"], 3)
        self.assertEqual(
            output["user_sequence_hash"],
            extractor.hash_value(
                ["帮我制定学习计划。", "数学、物理和历史。", "每天三个小时。"]
            ),
        )

    def test_multiple_system_messages_preserve_order_and_pre_user_scope(self) -> None:
        source = source_record(
            "req-systems",
            [
                {"role": "system", "content": "第一条系统指令"},
                {"role": "system", "content": "第二条系统指令"},
                {"role": "user", "content": "第一轮问题"},
                {"role": "system", "content": "用户之后的系统指令"},
            ],
        )

        output, _ = extractor.extract_record(source)

        self.assertEqual(
            [item["content"] for item in output["system_messages"]],
            ["第一条系统指令", "第二条系统指令", "用户之后的系统指令"],
        )
        self.assertEqual(
            output["system_first_user_hash"],
            extractor.hash_value(
                {
                    "system_messages": ["第一条系统指令", "第二条系统指令"],
                    "user": "第一轮问题",
                }
            ),
        )

    def test_developer_assistant_and_tool_content_are_dropped(self) -> None:
        source = source_record(
            "req-roles",
            [
                {"role": "developer", "content": "Reply in uppercase."},
                {"role": "user", "content": "只回复 ok"},
                {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [{"id": "call_1", "function": {"name": "lookup"}}],
                },
                {
                    "role": "tool",
                    "content": "工具结果不应出现",
                    "tool_call_id": "call_1",
                },
            ],
        )

        output, category = extractor.extract_record(source)

        self.assertEqual(category, "single_turn")
        self.assertEqual(output["system_messages"], [])
        self.assertEqual(
            output["user_questions"],
            [{"turn_index": 1, "content": "只回复 ok"}],
        )
        serialized = json.dumps(output, ensure_ascii=False)
        self.assertNotIn("Reply in uppercase.", serialized)
        self.assertNotIn("工具结果不应出现", serialized)

    def test_typed_text_array_content_is_kept_as_is(self) -> None:
        content = [
            {"type": "text", "text": "第一段"},
            {"type": "input_text", "text": "第二段"},
        ]
        source = source_record(
            "req-parts",
            [{"role": "user", "content": content}],
        )

        output, _ = extractor.extract_record(source)

        self.assertEqual(output["user_questions"][0]["content"], content)
        self.assertIs(output["user_questions"][0]["content"], content)
        self.assertEqual(output["first_user_hash"], extractor.hash_value(content))

    def test_linkage_collects_identifiers_in_first_seen_order(self) -> None:
        source = source_record(
            "req-ids",
            [
                {
                    "role": "assistant",
                    "content": "",
                    "messageId": "msg-1",
                    "conversationRequestId": "conv-a",
                    "traceId": "trace-a",
                    "tool_calls": [{"id": "call_1"}, {"id": "call_2"}],
                },
                {
                    "role": "tool",
                    "content": "ok",
                    "tool_call_id": "call_1",
                    "messageId": "msg-1",
                    "conversationRequestId": "conv-a",
                    "traceId": "trace-a",
                },
                {
                    "role": "user",
                    "content": "继续",
                    "conversationRequestId": "conv-b",
                    "messageId": "msg-2",
                    "traceId": "trace-b",
                },
            ],
        )

        output, _ = extractor.extract_record(source)
        linkage = output["linkage"]

        self.assertEqual(linkage["conversation_request_ids"], ["conv-a", "conv-b"])
        self.assertEqual(linkage["message_ids"], ["msg-1", "msg-2"])
        self.assertEqual(linkage["trace_ids"], ["trace-a", "trace-b"])
        self.assertEqual(linkage["tool_call_ids"], ["call_1", "call_2"])

    def test_short_history_hash_matches_longer_prefix(self) -> None:
        first_user = {"role": "user", "content": "帮我写一段环保文案。"}
        assistant = {"role": "assistant", "content": "这是文案。"}
        second_user = {"role": "user", "content": "你是谁"}
        short, _ = extractor.extract_record(source_record("req-short", [first_user]))
        long, _ = extractor.extract_record(
            source_record("req-long", [first_user, assistant, second_user])
        )

        self.assertEqual(
            short["linkage"]["full_history_hash"],
            long["linkage"]["history_prefix_hashes"][0],
        )
        self.assertNotEqual(
            short["linkage"]["full_history_hash"],
            long["linkage"]["full_history_hash"],
        )
        self.assertEqual(len(long["linkage"]["history_prefix_hashes"]), 3)

    def test_missing_messages_still_emit_error_record(self) -> None:
        output, category = extractor.extract_record(
            {"request_id": "req-bad", "request": {}}
        )

        self.assertEqual(category, "messages_missing")
        self.assertEqual(output["user_turn_count"], 0)
        self.assertIsNone(output["first_user_hash"])
        self.assertEqual(output["extraction_error"]["type"], "messages_missing")

    def test_file_extraction_is_one_to_one_and_preserves_order(self) -> None:
        records = [
            source_record("req-1", [{"role": "user", "content": "one"}]),
            source_record(
                "req-2",
                [
                    {"role": "user", "content": "one"},
                    {"role": "assistant", "content": "answer"},
                    {"role": "user", "content": "two"},
                ],
            ),
            {"request_id": "req-3", "request": None},
        ]

        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            input_path = root / "input.jsonl"
            output_path = root / "output.jsonl"
            input_path.write_text(
                "".join(
                    json.dumps(record, ensure_ascii=False) + "\n" for record in records
                ),
                encoding="utf-8",
            )
            stats = extractor.extract_file(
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
        self.assertEqual(stats["single_turn"], 1)
        self.assertEqual(stats["multi_turn"], 1)
        self.assertEqual(stats["extraction_errors"], 1)
        self.assertEqual([item["request_id"] for item in outputs], ["req-1", "req-2", "req-3"])
        self.assertEqual(outputs[1]["user_questions"][1]["content"], "two")


if __name__ == "__main__":
    unittest.main()
