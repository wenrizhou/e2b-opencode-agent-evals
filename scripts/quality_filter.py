#!/usr/bin/env python3
"""
质量过滤脚本 — 对精确去重 + MinHash 近似去重之后的单轮/多轮候选数据做规则过滤。

只实现两类规则（其余规则如结构质量过滤、语言过滤暂不实现，留待后续）：

  一、硬过滤（确定性噪声）
    - empty_user_text        用户文本展开后为空
    - too_short_single_turn  单轮：展开后长度 < --min-single-turn-len
    - first_turn_too_short   多轮：第一轮展开后长度 < --min-first-turn-len
    - benchmark_marker       命中 benchmark 标记（如 BENCHMARK RUN NONCE / PA-CORE-V1-）
    - system_leakage         命中系统提示泄漏标记（如 <system-reminder>、skill-doctor）
    - connection_test_probe  某一轮内容精确等于连接/配置测试探针短语（如 ping、只回复：连接成功）

  二、长度过滤
    - too_long_single_turn        单轮：展开后长度 > --max-single-turn-len
    - too_short_multi_turn_total  多轮：所有轮拼接后总长度 < --min-multi-turn-total-len
    - turn_too_long_multi_turn    多轮：任意一轮展开后长度 > --max-multi-turn-turn-len

一条记录是否为"单轮"还是"多轮"，按其自身 user_questions 的轮数判断（而非依赖
snapshot_role 字段），所以本脚本可以同时处理 single_turn / multi_turn 两种候选文件。

命中任意一条规则即被排除；排除记录会在 removed 输出里附加
`_quality_filter_reasons` 字段，列出其命中的全部规则名。

用法：
  # 单轮候选（minhash 去重后的文件）
  python3 quality_filter.py \
    --input data/.../single_turn.exact_unique.feature_user.minhash_dedup.jsonl \
    --output-dir data/.../dedup_output/

  # 多轮候选
  python3 quality_filter.py \
    --input data/.../multi_turn.exact_unique.feature_user.minhash_dedup.jsonl \
    --output-dir data/.../dedup_output/
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

# 复用 minhash_dedup.py 里已经写好、跑过验证的 content 拍平逻辑，
# 保证"展开后长度"的口径和之前 minhash 去重时完全一致。
sys.path.insert(0, str(Path(__file__).resolve().parent))
from minhash_dedup import _flatten_content  # noqa: E402


# ============================================================================
# 规则标记词表
# ============================================================================

# benchmark 场景注入的固定标记片段，大小写不敏感匹配。
BENCHMARK_MARKERS: List[str] = [
    "benchmark run nonce",
    "pa-core-v1-",
]

# 系统提示 / harness 基础设施文本意外泄漏进 user 轮次内容的标记，大小写不敏感匹配。
SYSTEM_LEAKAGE_MARKERS: List[str] = [
    "<system-reminder>",
    "</system-reminder>",
    "skill-doctor",
    "the following skills are available",
]

# 连接/配置探针短语：整轮内容（去首尾空白、转小写、去掉尾部标点后）与其中一个
# 完全相等才算命中，避免误伤正常的简短提问。
CONNECTION_PROBE_PHRASES: List[str] = [
    "ping",
    "say ok",
    "只回复：连接成功",
    "只回复:连接成功",
    "只回复：配置成功",
    "只回复:配置成功",
]

_TRAILING_PUNCT_RE = re.compile(r"[。！？!?.,，、\s]+$")


def _normalize_probe(text: str) -> str:
    """把一轮文本归一化到探针短语可比较的形式。"""
    t = text.strip().lower()
    t = _TRAILING_PUNCT_RE.sub("", t)
    return t


# ============================================================================
# 单条记录的轮次文本抽取
# ============================================================================


def extract_turn_texts(record: dict) -> List[str]:
    """按 turn_index 排序，返回每一轮 user 问题展开后的纯文本（未做归一化）。"""
    uqs = record.get("user_questions") or []
    sorted_uqs = sorted(uqs, key=lambda x: x.get("turn_index", 0))
    return [_flatten_content(uq.get("content", "")).strip() for uq in sorted_uqs]


# ============================================================================
# 规则判定
# ============================================================================


def evaluate_record(
    record: dict,
    turn_texts: List[str],
    *,
    min_single_turn_len: int,
    max_single_turn_len: int,
    min_multi_turn_total_len: int,
    min_first_turn_len: int,
    max_multi_turn_turn_len: int,
) -> List[str]:
    """返回该记录命中的规则名列表；空列表表示通过质量过滤。"""
    reasons: List[str] = []

    turn_lens = [len(t) for t in turn_texts]
    total_len = sum(turn_lens)
    is_multi_turn = len(turn_texts) > 1

    # ---- 硬过滤：空文本 ----
    if total_len == 0:
        reasons.append("empty_user_text")
        # 空文本没有内容可供后续规则判定，直接返回。
        return reasons

    # ---- 长度类规则（单轮 / 多轮分别判定） ----
    if is_multi_turn:
        if turn_lens[0] < min_first_turn_len:
            reasons.append("first_turn_too_short")
        if total_len < min_multi_turn_total_len:
            reasons.append("too_short_multi_turn_total")
        if max(turn_lens) > max_multi_turn_turn_len:
            reasons.append("turn_too_long_multi_turn")
    else:
        if turn_lens[0] < min_single_turn_len:
            reasons.append("too_short_single_turn")
        if turn_lens[0] > max_single_turn_len:
            reasons.append("too_long_single_turn")

    # ---- 标记词类规则（任意一轮命中即算命中） ----
    lowered_texts = [t.lower() for t in turn_texts]

    if any(marker in t for t in lowered_texts for marker in BENCHMARK_MARKERS):
        reasons.append("benchmark_marker")

    if any(marker in t for t in lowered_texts for marker in SYSTEM_LEAKAGE_MARKERS):
        reasons.append("system_leakage")

    normalized_texts = [_normalize_probe(t) for t in turn_texts]
    if any(t in CONNECTION_PROBE_PHRASES for t in normalized_texts):
        reasons.append("connection_test_probe")

    return reasons


# ============================================================================
# 主流程
# ============================================================================


def run_filter(
    input_path: str,
    output_dir: str,
    *,
    min_single_turn_len: int = 20,
    max_single_turn_len: int = 50_000,
    min_multi_turn_total_len: int = 100,
    min_first_turn_len: int = 5,
    max_multi_turn_turn_len: int = 30_000,
) -> None:
    print("=" * 60)
    print("阶段 1/3：读取 JSONL 数据")
    print("=" * 60)

    input_file = Path(input_path)
    if not input_file.is_file():
        raise FileNotFoundError(f"输入文件不存在: {input_path}")

    records: List[dict] = []
    with open(input_file, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                records.append(json.loads(line))
            except json.JSONDecodeError:
                print("  警告：跳过无法解析的行", file=sys.stderr)

    print(f"  读取记录数: {len(records)}")
    print(f"  文件大小: {input_file.stat().st_size / 1024 / 1024:.2f} MB")

    print()
    print("=" * 60)
    print("阶段 2/3：逐条判定质量规则")
    print(
        f"  参数: min_single_turn_len={min_single_turn_len}, "
        f"max_single_turn_len={max_single_turn_len}, "
        f"min_multi_turn_total_len={min_multi_turn_total_len}, "
        f"min_first_turn_len={min_first_turn_len}, "
        f"max_multi_turn_turn_len={max_multi_turn_turn_len}"
    )
    print("=" * 60)

    kept_records: List[dict] = []
    removed_records: List[dict] = []
    reason_counter: Counter[str] = Counter()
    single_turn_total = 0
    multi_turn_total = 0
    single_turn_removed = 0
    multi_turn_removed = 0

    for record in records:
        turn_texts = extract_turn_texts(record)
        is_multi_turn = len(turn_texts) > 1
        if is_multi_turn:
            multi_turn_total += 1
        else:
            single_turn_total += 1

        reasons = evaluate_record(
            record,
            turn_texts,
            min_single_turn_len=min_single_turn_len,
            max_single_turn_len=max_single_turn_len,
            min_multi_turn_total_len=min_multi_turn_total_len,
            min_first_turn_len=min_first_turn_len,
            max_multi_turn_turn_len=max_multi_turn_turn_len,
        )

        if reasons:
            for r in reasons:
                reason_counter[r] += 1
            if is_multi_turn:
                multi_turn_removed += 1
            else:
                single_turn_removed += 1
            record_with_reasons = dict(record)
            record_with_reasons["_quality_filter_reasons"] = reasons
            removed_records.append(record_with_reasons)
        else:
            kept_records.append(record)

    print(f"  保留: {len(kept_records)}")
    print(f"  排除: {len(removed_records)}")
    print("  排除原因分布:")
    for reason, count in reason_counter.most_common():
        print(f"    {reason}: {count}")

    print()
    print("=" * 60)
    print("阶段 3/3：输出结果")
    print("=" * 60)

    output_path = Path(output_dir)
    output_path.mkdir(parents=True, exist_ok=True)

    kept_path = output_path / f"{input_file.stem}.quality_kept.jsonl"
    with open(kept_path, "w", encoding="utf-8") as f:
        for rec in kept_records:
            f.write(json.dumps(rec, ensure_ascii=False, separators=(",", ":")) + "\n")

    removed_path = output_path / f"{input_file.stem}.quality_removed.jsonl"
    with open(removed_path, "w", encoding="utf-8") as f:
        for rec in removed_records:
            f.write(json.dumps(rec, ensure_ascii=False, separators=(",", ":")) + "\n")

    summary = {
        "input_file": str(input_file.resolve()),
        "output_dir": str(output_path.resolve()),
        "config": {
            "min_single_turn_len": min_single_turn_len,
            "max_single_turn_len": max_single_turn_len,
            "min_multi_turn_total_len": min_multi_turn_total_len,
            "min_first_turn_len": min_first_turn_len,
            "max_multi_turn_turn_len": max_multi_turn_turn_len,
            "benchmark_markers": BENCHMARK_MARKERS,
            "system_leakage_markers": SYSTEM_LEAKAGE_MARKERS,
            "connection_probe_phrases": CONNECTION_PROBE_PHRASES,
        },
        "total_input": len(records),
        "total_kept": len(kept_records),
        "total_removed": len(removed_records),
        "removal_rate": round(len(removed_records) / len(records) * 100, 2) if records else 0,
        "single_turn_total": single_turn_total,
        "single_turn_removed": single_turn_removed,
        "multi_turn_total": multi_turn_total,
        "multi_turn_removed": multi_turn_removed,
        "removed_reason_counts": dict(reason_counter.most_common()),
        "output_files": {
            "kept": kept_path.name,
            "removed": removed_path.name,
            "summary": f"{input_file.stem}.quality_filter.summary.json",
        },
    }

    summary_path = output_path / f"{input_file.stem}.quality_filter.summary.json"
    with open(summary_path, "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)

    print(f"  保留 {len(kept_records)} 条 → {kept_path}")
    print(f"  排除 {len(removed_records)} 条 → {removed_path}")
    print(f"  统计摘要 → {summary_path}")
    print(f"  排除率: {summary['removal_rate']}%")


# ============================================================================
# 命令行接口
# ============================================================================


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="质量过滤 — 硬过滤（确定性噪声）+ 长度过滤",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--input", "-i", required=True, type=str, help="输入 JSONL 文件路径")
    parser.add_argument("--output-dir", "-o", required=True, type=str, help="输出目录")
    parser.add_argument(
        "--min-single-turn-len",
        type=int,
        default=20,
        help="单轮：用户问题展开后最短长度（默认: 20）",
    )
    parser.add_argument(
        "--max-single-turn-len",
        type=int,
        default=50_000,
        help="单轮：用户问题展开后最长长度（默认: 50000）",
    )
    parser.add_argument(
        "--min-multi-turn-total-len",
        type=int,
        default=100,
        help="多轮：所有轮拼接后最短总长度（默认: 100）",
    )
    parser.add_argument(
        "--min-first-turn-len",
        type=int,
        default=5,
        help="多轮：第一轮展开后最短长度（默认: 5）",
    )
    parser.add_argument(
        "--max-multi-turn-turn-len",
        type=int,
        default=30_000,
        help="多轮：单轮展开后最长长度（默认: 30000）",
    )

    args = parser.parse_args(argv)

    try:
        run_filter(
            input_path=args.input,
            output_dir=args.output_dir,
            min_single_turn_len=args.min_single_turn_len,
            max_single_turn_len=args.max_single_turn_len,
            min_multi_turn_total_len=args.min_multi_turn_total_len,
            min_first_turn_len=args.min_first_turn_len,
            max_multi_turn_turn_len=args.max_multi_turn_turn_len,
        )
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"错误: {exc}", file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
