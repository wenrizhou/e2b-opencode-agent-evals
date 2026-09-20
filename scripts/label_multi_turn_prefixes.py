#!/usr/bin/env python3
"""Label early snapshots of explicit multi-turn conversations.

Reads the one-to-one output of ``extract_user_turn_basics.py``. Records are
copied unchanged and annotated with ``snapshot_role``. This step does not drop
rows or judge question quality.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Iterable, Optional, Sequence


MULTI_TURN_PREFIX = "multi_turn_prefix"
EXPLICIT_MULTI_TURN = "explicit_multi_turn"
UNVERIFIED_SINGLE_TURN = "unverified_single_turn"
AMBIGUOUS_FIRST_TURN = "ambiguous_first_turn"
NO_USER = "no_user"
EXTRACTION_ERROR = "extraction_error"
SNAPSHOT_ROLES = (
    MULTI_TURN_PREFIX,
    EXPLICIT_MULTI_TURN,
    UNVERIFIED_SINGLE_TURN,
    AMBIGUOUS_FIRST_TURN,
    NO_USER,
    EXTRACTION_ERROR,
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
        description="用历史前缀哈希和消息标识，把明确多轮的早期快照标成 multi_turn_prefix。"
    )
    parser.add_argument("--input", required=True, type=Path, help="user_turn_basics JSONL")
    parser.add_argument(
        "--output",
        type=Path,
        help="输出 JSONL；默认在输入文件名后添加 .with_prefix_labels.jsonl",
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
    return input_path.with_name(f"{input_path.stem}.with_prefix_labels.jsonl")


def default_summary_path(output_path: Path) -> Path:
    return output_path.with_name(f"{output_path.stem}.summary.json")


def ensure_distinct_paths(input_path: Path, output_paths: Sequence[Path]) -> None:
    resolved = [input_path.resolve(), *(path.resolve() for path in output_paths)]
    if len(set(resolved)) != len(resolved):
        raise ValueError("输入、输出和摘要路径必须彼此不同")


def identifier_set(values: Any) -> set[str]:
    if not isinstance(values, list):
        return set()
    return {value for value in values if isinstance(value, str) and value}


def user_contents(record: dict[str, Any]) -> list[Any]:
    questions = record.get("user_questions")
    if not isinstance(questions, list):
        return []
    return [
        question.get("content")
        for question in questions
        if isinstance(question, dict)
    ]


def is_user_prefix(short_users: Sequence[Any], long_users: Sequence[Any]) -> bool:
    if not short_users or len(short_users) >= len(long_users):
        return False
    return list(long_users[: len(short_users)]) == list(short_users)


def ids_overlap(left: dict[str, set[str]], right: dict[str, set[str]]) -> bool:
    return bool(
        left["conversation_request_ids"] & right["conversation_request_ids"]
        or left["message_ids"] & right["message_ids"]
        or left["trace_ids"] & right["trace_ids"]
        or left["tool_call_ids"] & right["tool_call_ids"]
    )


def compact_parent(record: dict[str, Any]) -> Optional[dict[str, Any]]:
    if record.get("extraction_error"):
        return None
    user_turn_count = record.get("user_turn_count")
    if not isinstance(user_turn_count, int) or user_turn_count < 2:
        return None
    linkage = record.get("linkage")
    if not isinstance(linkage, dict):
        return None
    prefixes = linkage.get("history_prefix_hashes")
    full_message_count = linkage.get("full_message_count")
    if not isinstance(prefixes, list) or not isinstance(full_message_count, int):
        return None
    if full_message_count <= 0 or len(prefixes) != full_message_count:
        return None
    return {
        "request_id": record.get("request_id"),
        "user_turn_count": user_turn_count,
        "full_message_count": full_message_count,
        "user_contents": user_contents(record),
        "history_prefix_hashes": prefixes,
        "conversation_request_ids": identifier_set(linkage.get("conversation_request_ids")),
        "message_ids": identifier_set(linkage.get("message_ids")),
        "trace_ids": identifier_set(linkage.get("trace_ids")),
        "tool_call_ids": identifier_set(linkage.get("tool_call_ids")),
    }


def iter_jsonl_records(
    input_path: Path,
    *,
    limit: Optional[int] = None,
) -> Iterable[tuple[int, str, Optional[dict[str, Any]], Optional[str]]]:
    with input_path.open("r", encoding="utf-8") as input_file:
        seen = 0
        for source_line, line in enumerate(input_file, start=1):
            if not line.strip():
                continue
            if limit is not None and seen >= limit:
                break
            seen += 1
            try:
                record = json.loads(line)
            except json.JSONDecodeError as exc:
                yield source_line, line, None, str(exc)
                continue
            if not isinstance(record, dict):
                yield source_line, line, None, "源记录不是 JSON 对象"
                continue
            yield source_line, line, record, None


def build_parent_index(
    input_path: Path,
    *,
    limit: Optional[int] = None,
) -> tuple[dict[str, list[tuple[str, int]]], dict[str, dict[str, Any]]]:
    prefix_index: dict[str, list[tuple[str, int]]] = defaultdict(list)
    parents: dict[str, dict[str, Any]] = {}
    for _source_line, _line, record, error in iter_jsonl_records(input_path, limit=limit):
        if error or record is None:
            continue
        parent = compact_parent(record)
        if parent is None:
            continue
        request_id = parent["request_id"]
        if not isinstance(request_id, str) or not request_id:
            continue
        parents[request_id] = parent
        for index, prefix_hash in enumerate(parent["history_prefix_hashes"]):
            if isinstance(prefix_hash, str) and prefix_hash:
                prefix_index[prefix_hash].append((request_id, index))
    return prefix_index, parents


def candidate_ids(record: dict[str, Any]) -> dict[str, set[str]]:
    linkage = record.get("linkage")
    if not isinstance(linkage, dict):
        return {
            "conversation_request_ids": set(),
            "message_ids": set(),
            "trace_ids": set(),
            "tool_call_ids": set(),
        }
    return {
        "conversation_request_ids": identifier_set(linkage.get("conversation_request_ids")),
        "message_ids": identifier_set(linkage.get("message_ids")),
        "trace_ids": identifier_set(linkage.get("trace_ids")),
        "tool_call_ids": identifier_set(linkage.get("tool_call_ids")),
    }


def find_prefix_parents(
    record: dict[str, Any],
    prefix_index: dict[str, list[tuple[str, int]]],
    parents: dict[str, dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    linkage = record.get("linkage")
    if not isinstance(linkage, dict):
        return [], []
    full_hash = linkage.get("full_history_hash")
    full_message_count = linkage.get("full_message_count")
    if not isinstance(full_hash, str) or not isinstance(full_message_count, int):
        return [], []
    if full_message_count <= 0:
        return [], []

    short_users = user_contents(record)
    short_ids = candidate_ids(record)
    request_id = record.get("request_id")
    expected_index = full_message_count - 1
    strong: list[dict[str, Any]] = []
    weak: list[dict[str, Any]] = []
    seen_parents: set[str] = set()

    for parent_id, prefix_index_value in prefix_index.get(full_hash, []):
        if parent_id == request_id or parent_id in seen_parents:
            continue
        if prefix_index_value != expected_index:
            continue
        parent = parents.get(parent_id)
        if parent is None or parent["full_message_count"] <= full_message_count:
            continue
        if not is_user_prefix(short_users, parent["user_contents"]):
            continue
        seen_parents.add(parent_id)
        evidence = ["history_prefix", "user_prefix"]
        overlap = ids_overlap(short_ids, parent)
        if full_message_count >= 2:
            evidence.append("message_count_ge_2")
        if overlap:
            evidence.append("id_overlap")
        match = {
            "request_id": parent_id,
            "user_turn_count": parent["user_turn_count"],
            "full_message_count": parent["full_message_count"],
            "evidence": evidence,
        }
        if full_message_count >= 2 or overlap:
            strong.append(match)
        else:
            weak.append(match)

    strong.sort(
        key=lambda item: (
            -item["user_turn_count"],
            -item["full_message_count"],
            str(item["request_id"]),
        )
    )
    weak.sort(
        key=lambda item: (
            -item["user_turn_count"],
            -item["full_message_count"],
            str(item["request_id"]),
        )
    )
    return strong, weak


def classify_record(
    record: Optional[dict[str, Any]],
    parse_error: Optional[str],
    prefix_index: dict[str, list[tuple[str, int]]],
    parents: dict[str, dict[str, Any]],
) -> tuple[str, dict[str, Any]]:
    if parse_error or record is None:
        return EXTRACTION_ERROR, {}
    if record.get("extraction_error"):
        return EXTRACTION_ERROR, {}

    user_turn_count = record.get("user_turn_count")
    if not isinstance(user_turn_count, int) or user_turn_count <= 0:
        return NO_USER, {}

    strong, weak = find_prefix_parents(record, prefix_index, parents)
    if strong:
        primary = strong[0]
        return MULTI_TURN_PREFIX, {
            "parent_request_ids": [item["request_id"] for item in strong],
            "primary_parent_request_id": primary["request_id"],
            "evidence": primary["evidence"],
        }
    if weak:
        primary = weak[0]
        return AMBIGUOUS_FIRST_TURN, {
            "parent_request_ids": [item["request_id"] for item in weak],
            "primary_parent_request_id": primary["request_id"],
            "evidence": primary["evidence"],
        }
    if user_turn_count >= 2:
        return EXPLICIT_MULTI_TURN, {}
    return UNVERIFIED_SINGLE_TURN, {}


def annotate_record(
    record: Optional[dict[str, Any]],
    parse_error: Optional[str],
    source_line: int,
    raw_line: str,
    role: str,
    prefix_info: dict[str, Any],
) -> dict[str, Any]:
    if record is None:
        output: dict[str, Any] = {
            "request_id": None,
            "snapshot_role": role,
            "extraction_error": {
                "type": "invalid_source_json",
                "message": parse_error,
                "source_line": source_line,
            },
            "source_content_raw": raw_line.rstrip("\n"),
        }
    else:
        output = dict(record)
        output["snapshot_role"] = role

    if role == MULTI_TURN_PREFIX:
        output["prefix_of"] = prefix_info
        output.pop("ambiguous_prefix_of", None)
    elif role == AMBIGUOUS_FIRST_TURN:
        output["ambiguous_prefix_of"] = prefix_info
        output.pop("prefix_of", None)
    else:
        output.pop("prefix_of", None)
        output.pop("ambiguous_prefix_of", None)
    return output


def label_file(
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
    prefix_index, parents = build_parent_index(input_path, limit=limit)
    stats: Counter[str] = Counter()
    stats["indexed_multi_turn_parents"] = len(parents)

    with output_path.open("w", encoding="utf-8") as output_file:
        for source_line, raw_line, record, parse_error in iter_jsonl_records(
            input_path, limit=limit
        ):
            stats["records"] += 1
            role, prefix_info = classify_record(
                record, parse_error, prefix_index, parents
            )
            output = annotate_record(
                record, parse_error, source_line, raw_line, role, prefix_info
            )
            output_file.write(
                json.dumps(output, ensure_ascii=False, separators=(",", ":")) + "\n"
            )
            stats["written"] += 1
            stats[role] += 1

            if progress_every and stats["records"] % progress_every == 0:
                print(
                    (
                        f"已处理 {stats['records']} 条："
                        f"多轮前缀 {stats[MULTI_TURN_PREFIX]}，"
                        f"明确多轮 {stats[EXPLICIT_MULTI_TURN]}，"
                        f"未验证单轮 {stats[UNVERIFIED_SINGLE_TURN]}，"
                        f"模糊首轮 {stats[AMBIGUOUS_FIRST_TURN]}"
                    ),
                    file=sys.stderr,
                )

    if stats["records"] != stats["written"]:
        raise RuntimeError("写入计数不一致")
    for key in SNAPSHOT_ROLES:
        stats.setdefault(key, 0)
    return stats


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)
    output_path = args.output or default_output_path(args.input)
    summary_path = args.summary or default_summary_path(output_path)
    try:
        ensure_distinct_paths(args.input, (output_path, summary_path))
        stats = label_file(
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


if __name__ == "__main__":
    raise SystemExit(main())
