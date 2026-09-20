#!/usr/bin/env python3
"""Split extracted request JSONL into text-only, multimodal, and unknown rows.

The input is the one-to-one output of ``extract_user_prompts.py``. Records are
copied unchanged to exactly one output file. Tool definitions and tool names
are intentionally ignored: only actual values in ``request.messages`` and
``request.input`` determine whether a request is multimodal.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Optional, Sequence


TEXT_ONLY = "text_only"
MULTIMODAL = "multimodal"
UNKNOWN = "unknown"

TEXT_PART_TYPES = {
    "text",
    "input_text",
    "output_text",
}
MULTIMODAL_PART_TYPES = {
    "image",
    "image_url",
    "input_image",
    "output_image",
    "file",
    "file_url",
    "input_file",
    "video",
    "video_url",
    "input_video",
    "audio",
    "audio_url",
    "input_audio",
    "output_audio",
}
MULTIMODAL_KEYS = {
    "image",
    "image_url",
    "file",
    "file_data",
    "file_url",
    "video",
    "video_url",
    "audio",
    "audio_url",
}
MULTIMODAL_DATA_URL_RE = re.compile(
    r"data:(?:image|video|audio|application/pdf)/?[^,]*,",
    re.IGNORECASE,
)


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
        description="将提取后的请求分为纯文本、多模态和无法判断三类。"
    )
    parser.add_argument("--input", required=True, type=Path, help="待过滤 JSONL")
    parser.add_argument("--text-output", type=Path, help="纯文本记录输出路径")
    parser.add_argument("--multimodal-output", type=Path, help="多模态记录输出路径")
    parser.add_argument("--unknown-output", type=Path, help="无法判断记录输出路径")
    parser.add_argument("--summary", type=Path, help="过滤统计 JSON 输出路径")
    parser.add_argument(
        "--limit",
        type=positive_integer,
        help="只处理前 N 条非空记录，适合抽样验证",
    )
    parser.add_argument(
        "--progress-every",
        type=positive_integer,
        default=5000,
        help="每处理 N 条记录输出一次进度；默认 5000",
    )
    return parser.parse_args(argv)


def default_paths(input_path: Path) -> dict[str, Path]:
    base = input_path.with_suffix("")
    return {
        TEXT_ONLY: base.with_name(f"{base.name}.text_only.jsonl"),
        MULTIMODAL: base.with_name(f"{base.name}.multimodal.jsonl"),
        UNKNOWN: base.with_name(f"{base.name}.unknown_or_invalid.jsonl"),
        "summary": base.with_name(f"{base.name}.multimodal_filter.summary.json"),
    }


def merge_status(
    current: tuple[str, Optional[str]],
    new: tuple[str, Optional[str]],
) -> tuple[str, Optional[str]]:
    """Prefer multimodal over unknown, and unknown over text-only."""
    priority = {TEXT_ONLY: 0, UNKNOWN: 1, MULTIMODAL: 2}
    return new if priority[new[0]] > priority[current[0]] else current


def inspect_content(value: Any) -> tuple[str, Optional[str]]:
    """Inspect message/input content without looking at tools or tool arguments."""
    if value is None:
        return TEXT_ONLY, None
    if isinstance(value, str):
        if MULTIMODAL_DATA_URL_RE.search(value):
            return MULTIMODAL, "multimodal_data_url"
        return TEXT_ONLY, None
    if isinstance(value, list):
        status: tuple[str, Optional[str]] = (TEXT_ONLY, None)
        for item in value:
            status = merge_status(status, inspect_content_item(item))
            if status[0] == MULTIMODAL:
                return status
        return status
    if isinstance(value, dict):
        return inspect_content_item(value)
    return UNKNOWN, f"unsupported_content_type:{type(value).__name__}"


def inspect_content_item(item: Any) -> tuple[str, Optional[str]]:
    if not isinstance(item, dict):
        return UNKNOWN, f"non_object_content_part:{type(item).__name__}"

    keys = {str(key).lower() for key in item}
    multimodal_keys = keys & MULTIMODAL_KEYS
    if multimodal_keys:
        key = sorted(multimodal_keys)[0]
        return MULTIMODAL, f"multimodal_key:{key}"

    part_type_value = item.get("type")
    if isinstance(part_type_value, str):
        part_type = part_type_value.lower()
        if part_type in MULTIMODAL_PART_TYPES:
            return MULTIMODAL, f"multimodal_type:{part_type}"
        if part_type in TEXT_PART_TYPES:
            text_value = item.get("text")
            if text_value is None or isinstance(text_value, str):
                return inspect_content(text_value)
            return UNKNOWN, f"invalid_text_part:{type(text_value).__name__}"
        return UNKNOWN, f"unknown_content_part_type:{part_type}"

    # Responses-style inputs can contain nested message objects.
    if "content" in item and isinstance(item.get("role"), str):
        return inspect_content(item["content"])

    return UNKNOWN, "unrecognized_content_object"


def inspect_messages(value: Any) -> tuple[str, Optional[str]]:
    if not isinstance(value, list):
        return UNKNOWN, f"messages_not_array:{type(value).__name__}"
    if not value:
        return UNKNOWN, "messages_empty"

    status: tuple[str, Optional[str]] = (TEXT_ONLY, None)
    for message in value:
        if not isinstance(message, dict):
            status = merge_status(
                status,
                (UNKNOWN, f"message_not_object:{type(message).__name__}"),
            )
            continue
        if "content" not in message:
            # An assistant tool-call message may legitimately omit content.
            if message.get("tool_calls"):
                continue
            status = merge_status(status, (UNKNOWN, "message_content_missing"))
            continue
        status = merge_status(status, inspect_content(message["content"]))
        if status[0] == MULTIMODAL:
            return status
    return status


def classify_record(record: Any) -> tuple[str, str]:
    if not isinstance(record, dict):
        return UNKNOWN, f"record_not_object:{type(record).__name__}"
    request = record.get("request")
    if not isinstance(request, dict):
        return UNKNOWN, "request_unavailable"

    inspected_any_input = False
    status: tuple[str, Optional[str]] = (TEXT_ONLY, None)

    if "messages" in request:
        inspected_any_input = True
        status = merge_status(status, inspect_messages(request["messages"]))
    if "input" in request:
        inspected_any_input = True
        status = merge_status(status, inspect_content(request["input"]))

    if not inspected_any_input:
        return UNKNOWN, "no_messages_or_input"
    return status[0], status[1] or "text_content_only"


def ensure_distinct_paths(input_path: Path, output_paths: Sequence[Path]) -> None:
    resolved = [input_path.resolve(), *(path.resolve() for path in output_paths)]
    if len(set(resolved)) != len(resolved):
        raise ValueError("输入、输出和摘要路径必须彼此不同")


def filter_file(
    input_path: Path,
    text_output: Path,
    multimodal_output: Path,
    unknown_output: Path,
    *,
    limit: Optional[int] = None,
    progress_every: int = 5000,
) -> Counter[str]:
    if not input_path.is_file():
        raise ValueError(f"输入文件不存在或不是文件：{input_path}")
    ensure_distinct_paths(
        input_path,
        (text_output, multimodal_output, unknown_output),
    )
    for path in (text_output, multimodal_output, unknown_output):
        path.parent.mkdir(parents=True, exist_ok=True)

    stats: Counter[str] = Counter()
    with (
        input_path.open("r", encoding="utf-8") as input_file,
        text_output.open("w", encoding="utf-8") as text_file,
        multimodal_output.open("w", encoding="utf-8") as multimodal_file,
        unknown_output.open("w", encoding="utf-8") as unknown_file,
    ):
        outputs = {
            TEXT_ONLY: text_file,
            MULTIMODAL: multimodal_file,
            UNKNOWN: unknown_file,
        }
        for source_line, line in enumerate(input_file, start=1):
            if not line.strip():
                stats["blank_lines"] += 1
                continue
            if limit is not None and stats["records"] >= limit:
                break
            stats["records"] += 1

            try:
                record = json.loads(line)
            except json.JSONDecodeError as exc:
                record = {
                    "request_id": None,
                    "request": None,
                    "source_content_raw": line.rstrip("\n"),
                    "filter_error": {
                        "type": "invalid_source_json",
                        "message": str(exc),
                        "source_line": source_line,
                    },
                }
                category, reason = UNKNOWN, "invalid_source_json"
            else:
                category, reason = classify_record(record)

            outputs[category].write(
                json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n"
            )
            stats[category] += 1
            stats[f"reason:{reason}"] += 1

            if progress_every and stats["records"] % progress_every == 0:
                print(
                    (
                        f"已处理 {stats['records']} 条："
                        f"纯文本 {stats[TEXT_ONLY]}，"
                        f"多模态 {stats[MULTIMODAL]}，"
                        f"无法判断 {stats[UNKNOWN]}"
                    ),
                    file=sys.stderr,
                )

    if stats["records"] != (
        stats[TEXT_ONLY] + stats[MULTIMODAL] + stats[UNKNOWN]
    ):
        raise RuntimeError("分类计数不一致")
    return stats


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)
    defaults = default_paths(args.input)
    text_output = args.text_output or defaults[TEXT_ONLY]
    multimodal_output = args.multimodal_output or defaults[MULTIMODAL]
    unknown_output = args.unknown_output or defaults[UNKNOWN]
    summary_path = args.summary or defaults["summary"]

    try:
        ensure_distinct_paths(
            args.input,
            (text_output, multimodal_output, unknown_output, summary_path),
        )
        stats = filter_file(
            args.input,
            text_output,
            multimodal_output,
            unknown_output,
            limit=args.limit,
            progress_every=args.progress_every,
        )
        summary_path.parent.mkdir(parents=True, exist_ok=True)
        summary = {
            "input": str(args.input),
            "text_output": str(text_output),
            "multimodal_output": str(multimodal_output),
            "unknown_output": str(unknown_output),
            **dict(stats),
        }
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
