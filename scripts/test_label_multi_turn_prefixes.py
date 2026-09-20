from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

import extract_user_turn_basics as basics
import label_multi_turn_prefixes as labeler


def basics_record(request_id: str, messages: list) -> dict:
    output, _category = basics.extract_record(
        {
            "request_id": request_id,
            "request": {"messages": messages},
        }
    )
    return output


class LabelMultiTurnPrefixesTest(unittest.TestCase):
    def test_single_first_message_only_is_ambiguous(self) -> None:
        first = {"role": "user", "content": "帮我写一段环保文案。"}
        short = basics_record("req-short", [first])
        long = basics_record(
            "req-long",
            [
                first,
                {"role": "assistant", "content": "这是文案。"},
                {"role": "user", "content": "你是谁"},
            ],
        )

        prefix_index, parents = self._index([short, long])
        role, info = labeler.classify_record(short, None, prefix_index, parents)

        self.assertEqual(role, labeler.AMBIGUOUS_FIRST_TURN)
        self.assertEqual(info["primary_parent_request_id"], "req-long")

    def test_shared_system_and_user_snapshot_is_prefix(self) -> None:
        messages = [
            {"role": "system", "content": "简洁回答。"},
            {"role": "user", "content": "天空为什么是蓝色的？"},
        ]
        short = basics_record("req-short", messages)
        long = basics_record(
            "req-long",
            [
                *messages,
                {"role": "assistant", "content": "因为散射。"},
                {"role": "user", "content": "那傍晚为什么是红色的？"},
            ],
        )

        prefix_index, parents = self._index([short, long])
        role, info = labeler.classify_record(short, None, prefix_index, parents)

        self.assertEqual(role, labeler.MULTI_TURN_PREFIX)
        self.assertEqual(info["parent_request_ids"], ["req-long"])
        self.assertIn("message_count_ge_2", info["evidence"])

    def test_shorter_multi_turn_is_prefix_of_longer_multi_turn(self) -> None:
        first = {"role": "user", "content": "帮我制定学习计划。"}
        assistant = {"role": "assistant", "content": "有哪些科目？"}
        second = {"role": "user", "content": "数学和物理。"}
        shorter = basics_record("req-mid", [first, assistant, second])
        longer = basics_record(
            "req-long",
            [
                first,
                assistant,
                second,
                {"role": "assistant", "content": "每天多久？"},
                {"role": "user", "content": "三个小时。"},
            ],
        )

        prefix_index, parents = self._index([shorter, longer])
        mid_role, mid_info = labeler.classify_record(
            shorter, None, prefix_index, parents
        )
        long_role, _ = labeler.classify_record(longer, None, prefix_index, parents)

        self.assertEqual(mid_role, labeler.MULTI_TURN_PREFIX)
        self.assertEqual(mid_info["primary_parent_request_id"], "req-long")
        self.assertEqual(long_role, labeler.EXPLICIT_MULTI_TURN)

    def test_id_overlap_can_confirm_single_message_prefix(self) -> None:
        first = {
            "role": "user",
            "content": "继续",
            "conversationRequestId": "conv-shared",
        }
        short = basics_record("req-short", [first])
        long = basics_record(
            "req-long",
            [
                first,
                {
                    "role": "assistant",
                    "content": "好的",
                    "conversationRequestId": "conv-shared",
                },
                {"role": "user", "content": "第二轮"},
            ],
        )

        prefix_index, parents = self._index([short, long])
        role, info = labeler.classify_record(short, None, prefix_index, parents)

        self.assertEqual(role, labeler.MULTI_TURN_PREFIX)
        self.assertIn("id_overlap", info["evidence"])

    def test_unrelated_single_turn_stays_unverified(self) -> None:
        short = basics_record("req-short", [{"role": "user", "content": "完全独立的问题"}])
        long = basics_record(
            "req-long",
            [
                {"role": "user", "content": "另一个问题"},
                {"role": "assistant", "content": "回答"},
                {"role": "user", "content": "追问"},
            ],
        )

        prefix_index, parents = self._index([short, long])
        role, info = labeler.classify_record(short, None, prefix_index, parents)

        self.assertEqual(role, labeler.UNVERIFIED_SINGLE_TURN)
        self.assertEqual(info, {})

    def test_file_labeling_is_one_to_one(self) -> None:
        first = {"role": "user", "content": "第一轮"}
        records = [
            basics_record("req-1", [first]),
            basics_record(
                "req-2",
                [
                    {"role": "system", "content": "系统"},
                    first,
                ],
            ),
            basics_record(
                "req-3",
                [
                    {"role": "system", "content": "系统"},
                    first,
                    {"role": "assistant", "content": "回答"},
                    {"role": "user", "content": "第二轮"},
                ],
            ),
            {"request_id": "req-4", "user_turn_count": 0, "user_questions": []},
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
            stats = labeler.label_file(input_path, output_path, progress_every=100)
            outputs = [
                json.loads(line)
                for line in output_path.read_text(encoding="utf-8").splitlines()
            ]

        self.assertEqual(stats["records"], 4)
        self.assertEqual(stats["written"], 4)
        self.assertEqual(
            [item["request_id"] for item in outputs],
            ["req-1", "req-2", "req-3", "req-4"],
        )
        self.assertEqual(outputs[0]["snapshot_role"], labeler.UNVERIFIED_SINGLE_TURN)
        self.assertEqual(outputs[1]["snapshot_role"], labeler.MULTI_TURN_PREFIX)
        self.assertEqual(outputs[2]["snapshot_role"], labeler.EXPLICIT_MULTI_TURN)
        self.assertEqual(outputs[3]["snapshot_role"], labeler.NO_USER)

    def _index(self, records: list[dict]) -> tuple[dict, dict]:
        prefix_index: dict[str, list[tuple[str, int]]] = {}
        parents = {}
        for record in records:
            parent = labeler.compact_parent(record)
            if parent is None:
                continue
            request_id = parent["request_id"]
            parents[request_id] = parent
            for index, prefix_hash in enumerate(parent["history_prefix_hashes"]):
                prefix_index.setdefault(prefix_hash, []).append((request_id, index))
        return prefix_index, parents


if __name__ == "__main__":
    unittest.main()
