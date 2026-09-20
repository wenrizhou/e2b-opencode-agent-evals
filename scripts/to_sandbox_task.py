#!/usr/bin/env python3
"""把筛选后的用户提问转成 sandbox_task.v1 格式。

对齐 data/05_sidecar_multiturn/tasks.jsonl 的约定：
  - 严格 5 个顶层字段，不加额外字段
  - turns 元素为 {idx, user_message, attachments}
  - expected_artifacts 一律为 []

挖掘出来的数据没有附件（多模态在流程第 2 步就被剔除了），
所以 workspace_files 和 attachments 都是空的 —— 需要 workspace 的任务
得你自己补 task_assets，或从 agent 轨迹的 tool 消息里还原。

溯源信息（request_id 等）不放进任务文件，另存一份 mapping.jsonl，
避免污染 schema。

用法：
  python3 scripts/to_sandbox_task.py \
    --input  data/12_minicpm2b_return_data/screening/zh_final_kept.jsonl \
    --output data/12_minicpm2b_return_data/screening/mined_tasks_zh.jsonl \
    --prefix mined
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Optional, Sequence

sys.path.insert(0, str(Path(__file__).resolve().parent))
from minhash_dedup import _flatten_content  # noqa: E402

SCHEMA_VERSION = "sandbox_task.v1"


def turn_texts(record: dict[str, Any]) -> list[str]:
    qs = sorted(record.get("user_questions") or [], key=lambda x: x.get("turn_index", 0))
    return [_flatten_content(q.get("content", "")).strip() for q in qs]


def build_task(record: dict[str, Any], task_id: str) -> dict[str, Any]:
    turns = [
        {"idx": i, "user_message": text, "attachments": []}
        for i, text in enumerate(turn_texts(record), 1)
    ]
    return {
        "schema_version": SCHEMA_VERSION,
        "task_id": task_id,
        "workspace_files": [],
        "turns": turns,
        "expected_artifacts": [],
    }


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="转成 sandbox_task.v1")
    ap.add_argument("--input", required=True, type=Path)
    ap.add_argument("--output", required=True, type=Path)
    ap.add_argument("--prefix", default="mined", help="task_id 前缀，默认 mined")
    ap.add_argument("--lang", default="zh", help="task_id 语言后缀，默认 zh")
    args = ap.parse_args(argv)

    records = []
    with open(args.input, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                records.append(json.loads(line))

    # 单轮在前、多轮在后，各自按轮数与原始顺序稳定排序，编号才可复现
    records.sort(key=lambda r: (len(turn_texts(r)), r.get("request_id", "")))

    tasks: list[dict[str, Any]] = []
    mapping: list[dict[str, Any]] = []
    counters = {"singleturn": 0, "multiturn": 0}

    for rec in records:
        texts = turn_texts(rec)
        if not texts or not any(texts):
            print(f"  跳过空记录 {rec.get('request_id')}", file=sys.stderr)
            continue
        kind = "singleturn" if len(texts) == 1 else "multiturn"
        counters[kind] += 1
        task_id = f"{args.prefix}_{kind}_{counters[kind]:03d}_{args.lang}"
        tasks.append(build_task(rec, task_id))
        src = rec.get("_source") or {}
        mapping.append({
            "task_id": task_id,
            "request_id": rec.get("request_id"),
            "turns": len(texts),
            "lang": rec.get("_lang"),
            "review_index": rec.get("_review_index"),
            "selected_from": rec.get("_selected_from"),
            "api_key_name": src.get("api_key_name"),
            "user_id": src.get("user_id"),
            "created_at": src.get("created_at"),
        })

    args.output.parent.mkdir(parents=True, exist_ok=True)
    with open(args.output, "w", encoding="utf-8") as f:
        for t in tasks:
            f.write(json.dumps(t, ensure_ascii=False) + "\n")

    map_path = args.output.with_name(f"{args.output.stem}.mapping.jsonl")
    with open(map_path, "w", encoding="utf-8") as f:
        for m in mapping:
            f.write(json.dumps(m, ensure_ascii=False) + "\n")

    total_turns = sum(len(t["turns"]) for t in tasks)
    print(f"  单轮 {counters['singleturn']} + 多轮 {counters['multiturn']} = {len(tasks)} 条任务"
          f"（{total_turns} 轮）")
    print(f"  任务文件 → {args.output}")
    print(f"  溯源映射 → {map_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
