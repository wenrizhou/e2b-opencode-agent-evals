#!/usr/bin/env python3
"""Extract request fields from API log JSONL without interpreting messages.

Every non-empty source line produces exactly one output line. ``messages`` and
the other selected request fields are copied as-is: the script does not split
turns, identify a "current" user message, deduplicate, or assess quality.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Optional, Sequence


REQUEST_FIELDS = (
    "messages",
    "input",
    "tools",
    "tool_choice",
    "response_format",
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
        description=(
            "逐行解析 API 日志中的 request_content，并原样提取 messages、"
            "input、tools、tool_choice 和 response_format。"
        )
    )
    parser.add_argument("--input", required=True, type=Path, help="原始日志 JSONL")
    parser.add_argument(
        "--output",
        type=Path,
        help="输出 JSONL；默认在输入文件名后添加 .user_inputs.jsonl",
    )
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


def default_output_path(input_path: Path) -> Path:
    return input_path.with_name(f"{input_path.stem}.user_inputs.jsonl")


def parse_request_content(value: Any) -> dict[str, Any]:
    if not isinstance(value, str):
        raise TypeError("request_content 不是字符串")
    parsed = json.loads(value)
    if not isinstance(parsed, dict):
        raise TypeError("request_content 解析后不是 JSON 对象")
    return parsed


def extract_record(source: dict[str, Any]) -> tuple[dict[str, Any], Optional[str]]:
    """Build one output record and return an optional parse-error category."""
    output: dict[str, Any] = {
        "request_id": source.get("request_id"),
    }
    raw_request_content = source.get("request_content")

    try:
        request = parse_request_content(raw_request_content)
    except json.JSONDecodeError as exc:
        output.update(
            {
                "request": None,
                "request_content_raw": raw_request_content,
                "parse_error": {
                    "type": "invalid_json",
                    "message": str(exc),
                },
            }
        )
        return output, "invalid_json"
    except TypeError as exc:
        output.update(
            {
                "request": None,
                "request_content_raw": raw_request_content,
                "parse_error": {
                    "type": "invalid_request_content",
                    "message": str(exc),
                },
            }
        )
        return output, "invalid_request_content"

    output["request"] = {
        key: request[key]
        for key in REQUEST_FIELDS
        if key in request
    }
    return output, None


def extract_file(
    input_path: Path,
    output_path: Path,
    *,
    limit: Optional[int] = None,
    progress_every: int = 5000,
) -> Counter[str]:
    if not input_path.is_file():
        raise ValueError(f"输入文件不存在或不是文件：{input_path}")
    if input_path.resolve() == output_path.resolve():
        raise ValueError("输出文件不能与输入文件相同")

    output_path.parent.mkdir(parents=True, exist_ok=True)
    stats: Counter[str] = Counter()

    with (
        input_path.open("r", encoding="utf-8") as input_file,
        output_path.open("w", encoding="utf-8") as output_file,
    ):
        for source_line, line in enumerate(input_file, start=1):
            if not line.strip():
                stats["blank_lines"] += 1
                continue
            if limit is not None and stats["records"] >= limit:
                break

            stats["records"] += 1
            try:
                source = json.loads(line)
            except json.JSONDecodeError as exc:
                output = {
                    "request_id": None,
                    "request": None,
                    "source_content_raw": line.rstrip("\n"),
                    "parse_error": {
                        "type": "invalid_source_json",
                        "message": str(exc),
                        "source_line": source_line,
                    },
                }
                stats["invalid_source_json"] += 1
            else:
                if not isinstance(source, dict):
                    output = {
                        "request_id": None,
                        "request": None,
                        "source_content_raw": source,
                        "parse_error": {
                            "type": "invalid_source_record",
                            "message": "源记录不是 JSON 对象",
                            "source_line": source_line,
                        },
                    }
                    stats["invalid_source_record"] += 1
                else:
                    output, error_category = extract_record(source)
                    if error_category is None:
                        stats["parsed_requests"] += 1
                    else:
                        stats[error_category] += 1

            output_file.write(
                json.dumps(output, ensure_ascii=False, separators=(",", ":")) + "\n"
            )
            stats["written"] += 1

            if progress_every and stats["records"] % progress_every == 0:
                print(
                    f"已处理 {stats['records']} 条，已写入 {stats['written']} 条",
                    file=sys.stderr,
                )

    return stats


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)
    output_path = args.output or default_output_path(args.input)
    try:
        stats = extract_file(
            args.input,
            output_path,
            limit=args.limit,
            progress_every=args.progress_every,
        )
    except (OSError, ValueError) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1

    print(
        json.dumps(
            {
                "input": str(args.input),
                "output": str(output_path),
                **dict(stats),
            },
            ensure_ascii=False,
            indent=2,
        ),
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
