#!/usr/bin/env python3
"""把 screening 产出的 JSONL 渲染成人眼可读的纯文本预览。

可按轮数类型和语言筛选，方便一次只看一类数据。

用法：
  # 只看中文多轮
  python3 scripts/make_preview.py \
    --input data/12_minicpm2b_return_data/screening/screen_zh.jsonl \
    --kind multi_turn \
    --output data/12_minicpm2b_return_data/screening/preview_multiturn_zh.txt

  # 只看英文多轮
  python3 scripts/make_preview.py \
    --input .../screen_en.jsonl --kind multi_turn \
    --output .../preview_multiturn_en.txt
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any, Optional, Sequence

sys.path.insert(0, str(Path(__file__).resolve().parent))
from minhash_dedup import _flatten_content  # noqa: E402

TURN_MARKS = "①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳"

# 这些不是用户说的话，是 harness 把工具返回 / 上下文摘要以 role=user 塞进了消息流，
# 会把单轮任务伪装成多轮。渲染时默认剥掉。
PLUMBING_PATTERNS = [
    re.compile(r"^TOOL_RESULT\s+name="),
    re.compile(r"^(命令输出|工具观察|Observation)\s*[:：]"),
    re.compile(r"^\[早期对话摘要\]"),
]


def is_plumbing(text: str) -> bool:
    return any(p.match(text) for p in PLUMBING_PATTERNS)


def turn_texts(record: dict[str, Any], strip_plumbing: bool = False) -> list[str]:
    if record.get("schema_version") == "sandbox_task.v1":
        # sandbox_task.v1：turns = [{idx, user_message, attachments}]
        turns = sorted(record.get("turns") or [], key=lambda x: x.get("idx", 0))
        out = [str(t.get("user_message", "")).strip() for t in turns]
    else:
        qs = sorted(record.get("user_questions") or [], key=lambda x: x.get("turn_index", 0))
        out = [_flatten_content(q.get("content", "")).strip() for q in qs]
    if strip_plumbing:
        out = [t for t in out if not is_plumbing(t)]
    return out


def record_label(record: dict[str, Any]) -> str:
    return record.get("task_id") or record.get("request_id") or "(no id)"


def mark(i: int) -> str:
    return TURN_MARKS[i] if i < len(TURN_MARKS) else f"({i+1})"


def render(records: Sequence[dict[str, Any]], max_turn_chars: int, strip: bool,
           verdict: bool = False) -> str:
    lines: list[str] = []
    total_turns = sum(len(turn_texts(r, strip)) for r in records)
    lines.append(f"共 {len(records)} 条对话，{total_turns} 轮用户发言")
    if verdict:
        lines.append("")
        lines.append("【怎么标】在每条的 '>>> 判定:' 后面填一个字母，备注可留空：")
        lines.append("    y = 保留（是真实、可用的需求）")
        lines.append("    n = 丢弃（benchmark / 模板 / 噪声 / 没价值）")
        lines.append("    ? = 拿不准，回头再看")
        lines.append("  标完存盘，告诉我文件路径，我按标记切分数据。")
    lines.append("")

    for n, r in enumerate(records, 1):
        ts = turn_texts(r, strip)
        src = r.get("_source") or {}
        total = sum(len(t) for t in ts)
        meta = f"{len(ts)} 轮   共 {total} 字"
        if src:
            meta += f"   key={src.get('api_key_name')}   user={str(src.get('user_id'))[:8]}"
        lines.append("═" * 90)
        lines.append(f"[{n}/{len(records)}]  {record_label(r)}   {meta}")
        if verdict:
            lines.append(">>> 判定:        备注:")
        lines.append("─" * 90)
        for i, t in enumerate(ts):
            body = t if len(t) <= max_turn_chars else t[:max_turn_chars] + f"\n     …（本轮共 {len(t)} 字，已截断）"
            indented = body.replace("\n", "\n     ")
            lines.append(f" {mark(i)} {indented}")
            lines.append("")
    return "\n".join(lines)


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="生成可读的纯文本预览")
    ap.add_argument("--input", required=True, type=Path)
    ap.add_argument("--output", required=True, type=Path)
    ap.add_argument("--kind", choices=["all", "single_turn", "multi_turn"], default="all")
    ap.add_argument("--lang", choices=["all", "zh", "mixed", "en", "other"], default="all")
    ap.add_argument("--min-turns", type=int, default=0, help="只保留轮数 >= 此值的记录")
    ap.add_argument("--max-turn-chars", type=int, default=900, help="单轮超过则截断")
    ap.add_argument("--sort", choices=["turns", "length", "none"], default="turns",
                    help="turns = 按轮数升序；length = 按总字数升序（最简单的排最前）")
    ap.add_argument("--keep-plumbing", action="store_true",
                    help="保留 TOOL_RESULT / 命令输出 等被塞成 user 轮的管道消息")
    ap.add_argument("--verdict", action="store_true",
                    help="每条加一行 '>>> 判定:' 供就地标记 y/n/?")
    args = ap.parse_args(argv)
    strip = not args.keep_plumbing

    records = []
    with open(args.input, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                records.append(json.loads(line))

    before = len(records)
    if args.kind == "multi_turn":
        # 剥掉管道消息后仍有 >= 2 轮，才算真正的多轮对话
        records = [r for r in records if len(turn_texts(r, strip)) >= 2]
        print(f"多轮筛选：{before} → {len(records)}（剔除管道消息后退化为单轮的已排除）")
    elif args.kind == "single_turn":
        records = [r for r in records if len(turn_texts(r, strip)) <= 1]
    if args.lang != "all":
        records = [r for r in records if r.get("_lang") == args.lang]
    if args.min_turns:
        records = [r for r in records if len(turn_texts(r, strip)) >= args.min_turns]
    if args.sort == "turns":
        records.sort(key=lambda r: len(turn_texts(r, strip)))
    elif args.sort == "length":
        records.sort(key=lambda r: sum(len(t) for t in turn_texts(r, strip)))

    args.output.parent.mkdir(parents=True, exist_ok=True)
    text = render(records, args.max_turn_chars, strip, args.verdict)
    args.output.write_text(text + "\n", encoding="utf-8")
    print(f"{len(records)} 条 → {args.output}  ({len(text)/1024:.1f} KB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
