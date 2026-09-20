from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

import filter_single_turn_quality as filter_mod


def user_record(
    request_id: str,
    *,
    first_user_hash: str | None = None,
    system_first_user_hash: str | None = None,
    snapshot_role: str = "unverified_single_turn",
) -> dict:
    return {
        "request_id": request_id,
        "snapshot_role": snapshot_role,
        "first_user_hash": first_user_hash,
        "system_first_user_hash": system_first_user_hash,
    }


class ExactDedupTest(unittest.TestCase):
    def test_same_user_and_system_keep_first_request(self) -> None:
        unique = self._run(
            [
                user_record(
                    "req-early",
                    first_user_hash="user-a",
                    system_first_user_hash="sys-user-a",
                ),
                user_record(
                    "req-late",
                    first_user_hash="user-a",
                    system_first_user_hash="sys-user-a",
                ),
            ]
        )
        self.assertEqual([item["request_id"] for item in unique], ["req-early"])
        self.assertNotIn("quality_flags", unique[0])

    def test_same_user_different_system_are_not_merged(self) -> None:
        unique = self._run(
            [
                user_record(
                    "sys-1",
                    first_user_hash="user-a",
                    system_first_user_hash="hash-zh",
                ),
                user_record(
                    "sys-2",
                    first_user_hash="user-a",
                    system_first_user_hash="hash-en",
                ),
            ]
        )
        self.assertEqual([item["request_id"] for item in unique], ["sys-1", "sys-2"])

    def test_falls_back_to_first_user_hash_without_system_hash(self) -> None:
        unique = self._run(
            [
                user_record("a", first_user_hash="user-a"),
                user_record("b", first_user_hash="user-a"),
            ]
        )
        self.assertEqual([item["request_id"] for item in unique], ["a"])

    def test_skips_non_single_turn_roles(self) -> None:
        unique = self._run(
            [
                user_record(
                    "multi",
                    first_user_hash="user-a",
                    system_first_user_hash="sys-a",
                    snapshot_role="explicit_multi_turn",
                ),
                user_record(
                    "single",
                    first_user_hash="user-a",
                    system_first_user_hash="sys-a",
                ),
            ]
        )
        self.assertEqual([item["request_id"] for item in unique], ["single"])

    def _run(self, records: list[dict]) -> list[dict]:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            input_path = root / "input.jsonl"
            unique = root / "unique.jsonl"
            input_path.write_text(
                "".join(json.dumps(record, ensure_ascii=False) + "\n" for record in records),
                encoding="utf-8",
            )
            filter_mod.filter_file(input_path, unique)
            return [json.loads(line) for line in unique.read_text().splitlines()]


if __name__ == "__main__":
    unittest.main()
