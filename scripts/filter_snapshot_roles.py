#!/usr/bin/env python3
"""Split prefix-labeled records into kept candidates and removed rows.

By default this removes ``multi_turn_prefix`` and ``ambiguous_first_turn``.
Source rows are copied unchanged into exactly one output file.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Optional, Sequence


DEFAULT_REMOVE = ("multi_turn_prefix", "ambiguous_first_turn")


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="按 snapshot_role 把前缀和模糊首轮移出候选集。"
    )
    parser.add_argument("--input", required=True, type=Path, help="带 snapshot_role 的 JSONL")
    parser.add_argument("--kept-output", type=Path, help="保留候选输出路径")
    parser.add_argument("--removed-output", type=Path, help="被移出记录输出路径")
    parser.add_argument("--summary", type=Path, help="统计摘要 JSON 输出路径")
    parser.add_argument(
        "--remove-roles",
        default=",".join(DEFAULT_REMOVE),
        help="要移出的 snapshot_role，逗号分隔",
    )
    parser.add_argument(
        "--progress-every",
        type=int,
        default=5000,
        help="每处理 N 条输出一次进度；默认 5000",
    )
    return parser.parse_args(argv)


def default_paths(input_path: Path) -> dict[str, Path]:
    base = input_path.with_suffix("")
    return {
        "kept": base.with_name(f"{base.name}.candidates.jsonl"),
        "removed": base.with_name(f"{base.name}.removed.jsonl"),
        "summary": base.with_name(f"{base.name}.candidates.summary.json"),
    }


def parse_roles(raw: str) -> set[str]:
    roles = {item.strip() for item in raw.split(",") if item.strip()}
    if not roles:
        raise ValueError("必须指定至少一个要移出的 snapshot_role")
    return roles


def filter_file(
    input_path: Path,
    kept_output: Path,
    removed_output: Path,
    remove_roles: set[str],
    *,
    progress_every: int = 5000,
) -> Counter[str]:
    if not input_path.is_file():
        raise ValueError(f"输入文件不存在或不是文件：{input_path}")
    resolved = {
        input_path.resolve(),
        kept_output.resolve(),
        removed_output.resolve(),
    }
    if len(resolved) != 3:
        raise ValueError("输入和输出路径必须彼此不同")

    kept_output.parent.mkdir(parents=True, exist_ok=True)
    removed_output.parent.mkdir(parents=True, exist_ok=True)
    stats: Counter[str] = Counter()

    with (
        input_path.open("r", encoding="utf-8") as input_file,
        kept_output.open("w", encoding="utf-8") as kept_file,
        removed_output.open("w", encoding="utf-8") as removed_file,
    ):
        for line in input_file:
            if not line.strip():
                stats["blank_lines"] += 1
                continue
            stats["records"] += 1
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                removed_file.write(line if line.endswith("\n") else line + "\n")
                stats["removed"] += 1
                stats["invalid_source_json"] += 1
                continue

            role = record.get("snapshot_role") if isinstance(record, dict) else None
            if not isinstance(role, str):
                role = "missing_snapshot_role"
            stats[f"role:{role}"] += 1
            if role in remove_roles:
                removed_file.write(
                    json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n"
                )
                stats["removed"] += 1
            else:
                kept_file.write(
                    json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n"
                )
                stats["kept"] += 1

            if progress_every and stats["records"] % progress_every == 0:
                print(
                    f"已处理 {stats['records']} 条：保留 {stats['kept']}，移出 {stats['removed']}",
                    file=sys.stderr,
                )

    if stats["records"] != stats["kept"] + stats["removed"]:
        raise RuntimeError("分类计数不一致")
    stats.setdefault("kept", 0)
    stats.setdefault("removed", 0)
    return stats


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)
    defaults = default_paths(args.input)
    kept_output = args.kept_output or defaults["kept"]
    removed_output = args.removed_output or defaults["removed"]
    summary_path = args.summary or defaults["summary"]
    try:
        remove_roles = parse_roles(args.remove_roles)
        if summary_path.resolve() in {
            args.input.resolve(),
            kept_output.resolve(),
            removed_output.resolve(),
        }:
            raise ValueError("摘要路径不能与输入或输出相同")
        stats = filter_file(
            args.input,
            kept_output,
            removed_output,
            remove_roles,
            progress_every=args.progress_every,
        )
        summary = {
            "input": str(args.input),
            "kept_output": str(kept_output),
            "removed_output": str(removed_output),
            "remove_roles": sorted(remove_roles),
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
