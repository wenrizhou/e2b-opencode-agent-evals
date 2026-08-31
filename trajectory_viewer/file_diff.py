"""Side-by-side file diff rows for the comparison UI."""

from __future__ import annotations

import difflib
from typing import Any


def side_by_side_rows(left: str, right: str) -> list[dict[str, Any]]:
    left_lines = left.splitlines()
    right_lines = right.splitlines()
    matcher = difflib.SequenceMatcher(a=left_lines, b=right_lines, autojunk=False)
    rows: list[dict[str, Any]] = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            for left_idx, right_idx in zip(range(i1, i2), range(j1, j2)):
                rows.append(
                    {
                        "left_no": left_idx + 1,
                        "left_text": left_lines[left_idx],
                        "left_kind": "equal",
                        "right_no": right_idx + 1,
                        "right_text": right_lines[right_idx],
                        "right_kind": "equal",
                    }
                )
            continue
        left_block = left_lines[i1:i2]
        right_block = right_lines[j1:j2]
        count = max(len(left_block), len(right_block))
        for offset in range(count):
            rows.append(
                {
                    "left_no": i1 + offset + 1 if offset < len(left_block) else None,
                    "left_text": left_block[offset] if offset < len(left_block) else "",
                    "left_kind": "delete" if offset < len(left_block) else "empty",
                    "right_no": j1 + offset + 1 if offset < len(right_block) else None,
                    "right_text": right_block[offset] if offset < len(right_block) else "",
                    "right_kind": "add" if offset < len(right_block) else "empty",
                }
            )
    return rows

