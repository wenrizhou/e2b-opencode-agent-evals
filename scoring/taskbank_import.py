#!/usr/bin/env python3
"""Import the multi-turn text-agent task bank (xlsx) into taskbank.v1 JSON.

Block A (model-visible) is only the per-turn user query. Block B (evaluator-only)
carries the source materials and the reference answer, which must never be fed to
the system under test.

Parsing is done with the stdlib (zipfile + ElementTree) so no openpyxl dependency
is required.
"""

from __future__ import annotations

import argparse
import json
import re
import zipfile
from collections import defaultdict
from pathlib import Path
from typing import Dict, List, Optional
from xml.etree import ElementTree as ET

ROOT = Path(__file__).resolve().parent

_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_NSD = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}

COLUMNS = [
    "题库id",
    "二级任务方向",
    "材料来源链接",
    "对话轮次",
    "user问题",
    "语料留底",
    "材料1",
    "材料2",
    "材料3",
    "模型回答/参考回答",
    "答案是否唯一",
    "标注员",
    "备注",
    "标注日期",
]
TURN_KEYS = ["Q1", "Q2", "Q3", "Q4"]


def _col_index(ref: str) -> int:
    letters = re.match(r"([A-Z]+)", ref).group(1)
    n = 0
    for ch in letters:
        n = n * 26 + (ord(ch) - 64)
    return n - 1


def read_sheet(xlsx_path: Path) -> List[Dict[str, str]]:
    """Return the sheet as a list of {column_name: value} dicts."""
    z = zipfile.ZipFile(xlsx_path)
    shared: List[str] = []
    if "xl/sharedStrings.xml" in z.namelist():
        root = ET.fromstring(z.read("xl/sharedStrings.xml"))
        for si in root.findall("m:si", _NSD):
            shared.append("".join(t.text or "" for t in si.iter(_NS + "t")))

    sheet = ET.fromstring(z.read("xl/worksheets/sheet1.xml"))
    rows: List[Dict[str, str]] = []
    for row in sheet.findall(".//m:sheetData/m:row", _NSD):
        cells: Dict[int, str] = {}
        for c in row.findall("m:c", _NSD):
            t = c.get("t")
            v = c.find("m:v", _NSD)
            inline = c.find("m:is", _NSD)
            if t == "s" and v is not None:
                val = shared[int(v.text)]
            elif inline is not None:
                val = "".join(x.text or "" for x in inline.iter(_NS + "t"))
            elif v is not None:
                val = v.text or ""
            else:
                val = ""
            cells[_col_index(c.get("r"))] = val
        rows.append({COLUMNS[i]: cells.get(i, "").strip() for i in range(len(COLUMNS))})
    return rows[1:]  # drop header


def _answer_unique(raw: str) -> Optional[bool]:
    """'否，合理即可' -> False; blank -> None (unspecified)."""
    if not raw:
        return None
    return not raw.startswith("否")


def build_tasks(rows: List[Dict[str, str]]) -> List[Dict]:
    grouped: Dict[str, Dict[str, Dict[str, str]]] = defaultdict(dict)
    for r in rows:
        tid = r.get("题库id")
        turn = r.get("对话轮次")
        if tid and turn:
            grouped[tid][turn] = r

    tasks = []
    for tid in sorted(grouped, key=lambda x: int(x) if x.isdigit() else 1 << 30):
        turns_raw = grouped[tid]
        category = next(
            (turns_raw[q].get("二级任务方向") for q in TURN_KEYS if turns_raw.get(q, {}).get("二级任务方向")),
            "",
        )
        turns = []
        for i, q in enumerate(TURN_KEYS, start=1):
            row = turns_raw.get(q) or {}
            query = row.get("user问题") or ""
            if not query:
                continue
            materials = [m for m in (row.get("材料1"), row.get("材料2"), row.get("材料3")) if m]
            turns.append(
                {
                    "idx": i,
                    "turn_key": q,
                    # block A: the only thing the system under test may see
                    "block_a": {"user_query": query},
                    # block B: evaluator-only
                    "block_b": {
                        "reference_answer": row.get("模型回答/参考回答") or "",
                        "materials_text": row.get("语料留底") or "",
                        "materials_extra": materials,
                        "material_url": row.get("材料来源链接") or "",
                        "answer_unique": _answer_unique(row.get("答案是否唯一") or ""),
                        "annotator": row.get("标注员") or "",
                        "note": row.get("备注") or "",
                    },
                }
            )
        if not turns:
            continue
        tasks.append(
            {
                "schema_version": "taskbank.v1",
                "task_id": f"tb_{int(tid):03d}" if tid.isdigit() else f"tb_{tid}",
                "source_row_id": tid,
                "category": category,
                "modality": "text_multiturn",
                "n_turns": len(turns),
                "complete": len(turns) == len(TURN_KEYS),
                "turns": turns,
            }
        )
    return tasks


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument(
        "--xlsx",
        default=str(ROOT.parent / "fixtures" / "题库扩充-文本agent多轮体感评测202608.xlsx"),
    )
    ap.add_argument("--out", default=str(ROOT / "data" / "taskbank"))
    ap.add_argument(
        "--only-complete",
        action="store_true",
        help="keep only tasks with all 4 turns populated",
    )
    args = ap.parse_args()

    rows = read_sheet(Path(args.xlsx))
    tasks = build_tasks(rows)
    if args.only_complete:
        tasks = [t for t in tasks if t["complete"]]

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    for t in tasks:
        (out_dir / f"{t['task_id']}.json").write_text(
            json.dumps(t, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    index = {
        "schema_version": "taskbank_index.v1",
        "source": Path(args.xlsx).name,
        "n_tasks": len(tasks),
        "tasks": [
            {
                "task_id": t["task_id"],
                "source_row_id": t["source_row_id"],
                "category": t["category"],
                "n_turns": t["n_turns"],
                "complete": t["complete"],
            }
            for t in tasks
        ],
    }
    (out_dir / "index.json").write_text(
        json.dumps(index, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps({"n_tasks": len(tasks), "out": str(out_dir)}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
