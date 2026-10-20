#!/usr/bin/env python3
"""Exact-dedup unverified single-turn records.

Only ``snapshot_role=unverified_single_turn`` rows are processed. Source records
are copied unchanged. Quality flags are not applied in this step.
"""

from __future__ import annotations

import argparse
from contextlib import nullcontext
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Optional, Sequence


SOURCE_ROLE = "unverified_single_turn"


def positive_integer(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("必须是正整数") from exc
    if parsed <= 0:
        raise argparse.ArgumentTypeError("必须是正整数")
    return parsed


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="对未验证单轮按 system + 第一轮 user 做精确去重。"
    )
    parser.add_argument("--input", required=True, type=Path, help="候选 JSONL")
    parser.add_argument("--unique-output", type=Path, help="精确去重后输出")
    parser.add_argument("--summary", type=Path, help="统计摘要 JSON")
    parser.add_argument(
        "--limit",
        type=positive_integer,
        help="最多处理多少条未验证单轮，适合抽样",
    )
    parser.add_argument(
        "--progress-every",
        type=positive_integer,
        default=5000,
        help="每处理 N 条输出一次进度；默认 5000",
    )
    return parser.parse_args(argv)


def default_paths(input_path: Path) -> dict[str, Path]:
    base = input_path.with_name(f"{input_path.stem}.single_turn")
    return {
        "unique": base.with_name(f"{base.name}.exact_unique.jsonl"),
        "summary": base.with_name(f"{base.name}.exact_unique.summary.json"),
    }


def dedup_key(record: dict[str, Any]) -> Optional[str]:
    system_hash = record.get("system_first_user_hash")
    if isinstance(system_hash, str) and system_hash:
        return system_hash
    first_hash = record.get("first_user_hash")
    if isinstance(first_hash, str) and first_hash:
        return first_hash
    return None


def filter_file(
    input_path: Path,
    unique_output: Path,
    *,
    limit: Optional[int] = None,
    progress_every: int = 5000,
    source_role: Optional[str] = SOURCE_ROLE,
    key_field: Optional[str] = None,
    removed_output: Optional[Path] = None,
) -> Counter[str]:
    if not input_path.is_file():
        raise ValueError(f"输入文件不存在或不是文件：{input_path}")
    if input_path.resolve() == unique_output.resolve():
        raise ValueError("输出文件不能与输入文件相同")
    if removed_output is not None:
        if removed_output.resolve() in {input_path.resolve(), unique_output.resolve()}:
            raise ValueError("重复记录输出不能与输入或保留输出相同")
        removed_output.parent.mkdir(parents=True, exist_ok=True)
    unique_output.parent.mkdir(parents=True, exist_ok=True)

    stats: Counter[str] = Counter()
    seen_keys: dict[str, Any] = {}
    with (
        input_path.open("r", encoding="utf-8") as input_file,
        unique_output.open("w", encoding="utf-8") as unique_file,
        (removed_output.open("w", encoding="utf-8") if removed_output else nullcontext()) as removed_file,
    ):
        for line in input_file:
            if not line.strip():
                stats["blank_lines"] += 1
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                stats["invalid_source_json"] += 1
                continue
            if not isinstance(record, dict):
                stats["invalid_source_record"] += 1
                continue
            if source_role is not None and record.get("snapshot_role") != source_role:
                stats["skipped_other_roles"] += 1
                continue
            if limit is not None and stats["source_single_turn"] >= limit:
                break

            stats["source_single_turn"] += 1
            key = record.get(key_field) if key_field else dedup_key(record)
            if not isinstance(key, str) or not key:
                key = None
            if key is None:
                unique_file.write(
                    json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n"
                )
                stats["exact_unique"] += 1
                stats["unique_without_hash"] += 1
            elif key in seen_keys:
                stats["exact_duplicates_dropped"] += 1
                if removed_file is not None:
                    record["_dedup"] = {"stage": "exact", "kept": seen_keys[key]}
                    removed_file.write(json.dumps(record, ensure_ascii=False) + "\n")
            else:
                seen_keys[key] = record.get("request_id")
                unique_file.write(
                    json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n"
                )
                stats["exact_unique"] += 1

            if progress_every and stats["source_single_turn"] % progress_every == 0:
                print(
                    (
                        f"已处理 {stats['source_single_turn']} 条未验证单轮："
                        f"精确去重后 {stats['exact_unique']}，"
                        f"去掉重复 {stats['exact_duplicates_dropped']}"
                    ),
                    file=sys.stderr,
                )

    for key in ("source_single_turn", "exact_unique", "exact_duplicates_dropped"):
        stats.setdefault(key, 0)
    return stats


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)
    defaults = default_paths(args.input)
    unique_output = args.unique_output or defaults["unique"]
    summary_path = args.summary or defaults["summary"]
    try:
        if summary_path.resolve() in {args.input.resolve(), unique_output.resolve()}:
            raise ValueError("摘要路径不能与输入或输出相同")
        stats = filter_file(
            args.input,
            unique_output,
            limit=args.limit,
            progress_every=args.progress_every,
        )
        summary = {
            "input": str(args.input),
            "unique_output": str(unique_output),
            **dict(stats),
        }
        summary_path.parent.mkdir(parents=True, exist_ok=True)
        summary_path.write_text(
            json.dumps(summary, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1
    print(json.dumps(summary, ensure_ascii=False, indent=2), file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
