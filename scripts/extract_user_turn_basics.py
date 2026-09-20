#!/usr/bin/env python3
"""Extract per-record system/user basics and linkage hashes from text-only logs.

Each non-empty input line produces exactly one output line. This step does not
deduplicate snapshots, merge conversations, or judge quality.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Optional, Sequence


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
        description="从纯文本请求快照中逐行提取 system/user 基础信息和关联哈希。"
    )
    parser.add_argument("--input", required=True, type=Path, help="纯文本 JSONL")
    parser.add_argument(
        "--output",
        type=Path,
        help="输出 JSONL；默认在输入文件名后添加 .user_turn_basics.jsonl",
    )
    parser.add_argument("--summary", type=Path, help="统计摘要 JSON 输出路径")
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
    return input_path.with_name(f"{input_path.stem}.user_turn_basics.jsonl")


def default_summary_path(output_path: Path) -> Path:
    return output_path.with_name(f"{output_path.stem}.summary.json")


def canonical_json(value: Any) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def hash_value(value: Any) -> str:
    return sha256_text(canonical_json(value))


def empty_linkage() -> dict[str, Any]:
    return {
        "full_message_count": 0,
        "full_history_hash": None,
        "history_prefix_hashes": [],
        "conversation_request_ids": [],
        "message_ids": [],
        "trace_ids": [],
        "tool_call_ids": [],
    }


def append_unique(values: list[str], value: Any) -> None:
    if isinstance(value, str) and value and value not in values:
        values.append(value)


def collect_identifiers(message: dict[str, Any], linkage: dict[str, Any]) -> None:
    append_unique(linkage["conversation_request_ids"], message.get("conversationRequestId"))
    append_unique(linkage["message_ids"], message.get("messageId"))
    append_unique(linkage["trace_ids"], message.get("traceId"))
    append_unique(linkage["tool_call_ids"], message.get("tool_call_id"))
    tool_calls = message.get("tool_calls")
    if not isinstance(tool_calls, list):
        return
    for call in tool_calls:
        if isinstance(call, dict):
            append_unique(linkage["tool_call_ids"], call.get("id"))


def history_prefix_hashes(messages: Sequence[Any]) -> list[str]:
    prefixes: list[str] = []
    previous: Optional[str] = None
    for message in messages:
        current = hash_value(message)
        chained = current if previous is None else sha256_text(previous + current)
        prefixes.append(chained)
        previous = chained
    return prefixes


def error_record(
    request_id: Any,
    error_type: str,
    message: str,
    *,
    source_line: Optional[int] = None,
) -> dict[str, Any]:
    error: dict[str, Any] = {"type": error_type, "message": message}
    if source_line is not None:
        error["source_line"] = source_line
    return {
        "request_id": request_id,
        "system_messages": [],
        "user_questions": [],
        "user_turn_count": 0,
        "first_user_hash": None,
        "system_first_user_hash": None,
        "user_sequence_hash": None,
        "linkage": empty_linkage(),
        "extraction_error": error,
    }


def extract_record(source: Any) -> tuple[dict[str, Any], str]:
    if not isinstance(source, dict):
        return (
            error_record(
                None,
                "invalid_source_record",
                "源记录不是 JSON 对象",
            ),
            "invalid_source_record",
        )

    request_id = source.get("request_id")
    request = source.get("request")
    if not isinstance(request, dict):
        return (
            error_record(request_id, "request_unavailable", "request 不是对象或不存在"),
            "request_unavailable",
        )
    if "messages" not in request:
        return (
            error_record(request_id, "messages_missing", "request 缺少 messages"),
            "messages_missing",
        )

    messages = request["messages"]
    if not isinstance(messages, list):
        return (
            error_record(
                request_id,
                "messages_not_array",
                f"messages 不是数组：{type(messages).__name__}",
            ),
            "messages_not_array",
        )

    system_messages: list[dict[str, Any]] = []
    systems_before_first_user: list[Any] = []
    user_questions: list[dict[str, Any]] = []
    first_user_seen = False
    linkage = empty_linkage()

    for message in messages:
        if isinstance(message, dict):
            collect_identifiers(message, linkage)
            role = message.get("role")
            if role == "system":
                system_messages.append({"content": message.get("content")})
                if not first_user_seen:
                    systems_before_first_user.append(message.get("content"))
            elif role == "user":
                user_questions.append(
                    {
                        "turn_index": len(user_questions) + 1,
                        "content": message.get("content"),
                    }
                )
                first_user_seen = True

    prefix_hashes = history_prefix_hashes(messages)
    linkage["full_message_count"] = len(messages)
    linkage["history_prefix_hashes"] = prefix_hashes
    linkage["full_history_hash"] = prefix_hashes[-1] if prefix_hashes else None

    first_user_hash = None
    system_first_user_hash = None
    user_sequence_hash = None
    if user_questions:
        first_user_content = user_questions[0]["content"]
        first_user_hash = hash_value(first_user_content)
        system_first_user_hash = hash_value(
            {
                "system_messages": systems_before_first_user,
                "user": first_user_content,
            }
        )
        user_sequence_hash = hash_value(
            [question["content"] for question in user_questions]
        )

    output = {
        "request_id": request_id,
        "system_messages": system_messages,
        "user_questions": user_questions,
        "user_turn_count": len(user_questions),
        "first_user_hash": first_user_hash,
        "system_first_user_hash": system_first_user_hash,
        "user_sequence_hash": user_sequence_hash,
        "linkage": linkage,
    }
    if not user_questions:
        return output, "no_user"
    if len(user_questions) == 1:
        return output, "single_turn"
    return output, "multi_turn"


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
                output = error_record(
                    None,
                    "invalid_source_json",
                    str(exc),
                    source_line=source_line,
                )
                category = "invalid_source_json"
            else:
                output, category = extract_record(source)

            output_file.write(
                json.dumps(output, ensure_ascii=False, separators=(",", ":")) + "\n"
            )
            stats["written"] += 1
            stats[category] += 1
            if output.get("extraction_error"):
                stats["extraction_errors"] += 1

            if progress_every and stats["records"] % progress_every == 0:
                print(
                    (
                        f"已处理 {stats['records']} 条："
                        f"单轮 {stats['single_turn']}，"
                        f"多轮 {stats['multi_turn']}，"
                        f"无用户 {stats['no_user']}，"
                        f"提取失败 {stats['extraction_errors']}"
                    ),
                    file=sys.stderr,
                )

    if stats["records"] != stats["written"]:
        raise RuntimeError("写入计数不一致")
    for key in ("single_turn", "multi_turn", "no_user", "extraction_errors"):
        stats.setdefault(key, 0)
    return stats


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)
    output_path = args.output or default_output_path(args.input)
    summary_path = args.summary or default_summary_path(output_path)
    if input_path_conflicts(args.input, output_path, summary_path):
        print("错误：输入、输出和摘要路径必须彼此不同", file=sys.stderr)
        return 1

    try:
        stats = extract_file(
            args.input,
            output_path,
            limit=args.limit,
            progress_every=args.progress_every,
        )
        summary = {
            "input": str(args.input),
            "output": str(output_path),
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


def input_path_conflicts(input_path: Path, *output_paths: Path) -> bool:
    resolved = [input_path.resolve(), *(path.resolve() for path in output_paths)]
    return len(set(resolved)) != len(resolved)


if __name__ == "__main__":
    raise SystemExit(main())
