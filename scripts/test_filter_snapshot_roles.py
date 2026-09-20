from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

import filter_snapshot_roles


class FilterSnapshotRolesTest(unittest.TestCase):
    def test_moves_prefix_and_ambiguous_out_of_candidates(self) -> None:
        records = [
            {"request_id": "a", "snapshot_role": "explicit_multi_turn"},
            {"request_id": "b", "snapshot_role": "multi_turn_prefix"},
            {"request_id": "c", "snapshot_role": "ambiguous_first_turn"},
            {"request_id": "d", "snapshot_role": "unverified_single_turn"},
            {"request_id": "e", "snapshot_role": "no_user"},
        ]
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            input_path = root / "input.jsonl"
            kept_path = root / "kept.jsonl"
            removed_path = root / "removed.jsonl"
            input_path.write_text(
                "".join(json.dumps(record) + "\n" for record in records),
                encoding="utf-8",
            )
            stats = filter_snapshot_roles.filter_file(
                input_path,
                kept_path,
                removed_path,
                {"multi_turn_prefix", "ambiguous_first_turn"},
            )
            kept = [json.loads(line) for line in kept_path.read_text().splitlines()]
            removed = [json.loads(line) for line in removed_path.read_text().splitlines()]

        self.assertEqual(stats["kept"], 3)
        self.assertEqual(stats["removed"], 2)
        self.assertEqual(
            [item["request_id"] for item in kept],
            ["a", "d", "e"],
        )
        self.assertEqual(
            [item["request_id"] for item in removed],
            ["b", "c"],
        )


if __name__ == "__main__":
    unittest.main()
