#!/usr/bin/env python3
"""读取人工标注过的 review_*.txt，按判定把源 JSONL 切成 保留/丢弃/待定 三份。

review 文件里每条记录形如：
    [12/164]  req_xxxx   1 轮   lang=zh   key=测试   user=3d7e4361
    >>> 判定: y       备注: 这条不错

判定取值：y=保留, n=丢弃, ?=待定, 空=待定。大小写不敏感，中文「是/否」也认。

用法：
  python3 scripts/apply_verdicts.py \
    --verdict-file data/.../screening/review_singleturn_zh.txt \
    --source       data/.../screening/screen_zh.jsonl \
    --output-prefix data/.../screening/zh_singleturn
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Optional, Sequence

HEADER_RE = re.compile(r"\[(\d+)/\d+\]\s+(\S+)")
VERDICT_RE = re.compile(r"^>>> 判定:\s*(.*?)\s*(?:备注:\s*(.*))?$")

KEEP = {"y", "yes", "是", "保留", "1"}
DROP = {"n", "no", "否", "丢弃", "0"}


def normalize(value: str) -> str:
    v = value.strip().lower()
    if v in KEEP:
        return "keep"
    if v in DROP:
        return "drop"
    if v in ("", "?", "？"):
        return "undecided"
    return "undecided"


def parse_verdicts(path: Path) -> dict[str, dict[str, Any]]:
    """返回 {request_id: {"index", "verdict", "note", "raw"}}"""
    out: dict[str, dict[str, Any]] = {}
    pending: Optional[tuple[int, str]] = None
    unknown: list[str] = []

    for line in path.read_text(encoding="utf-8").splitlines():
        m = HEADER_RE.match(line)
        if m:
            pending = (int(m.group(1)), m.group(2))
            continue
        if line.startswith(">>> 判定") and pending is not None:
            mm = VERDICT_RE.match(line)
            raw = (mm.group(1) or "").strip() if mm else ""
            note = (mm.group(2) or "").strip() if mm else ""
            verdict = normalize(raw)
            if raw and verdict == "undecided" and raw not in ("?", "？"):
                unknown.append(f"[{pending[0]}] {raw!r}")
            out[pending[1]] = {
                "index": pending[0],
                "verdict": verdict,
                "note": note,
                "raw": raw,
            }
            pending = None

    if unknown:
        print(f"  警告：{len(unknown)} 条判定值无法识别，已按「待定」处理：", file=sys.stderr)
        for u in unknown[:10]:
            print(f"    {u}", file=sys.stderr)
    return out


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    out = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                out.append(json.loads(line))
    return out


def write_jsonl(path: Path, records: Sequence[dict[str, Any]]) -> None:
    with open(path, "w", encoding="utf-8") as f:
        for r in records:
            f.write(json.dumps(r, ensure_ascii=False, separators=(",", ":")) + "\n")


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="按人工判定切分数据")
    ap.add_argument("--verdict-file", required=True, type=Path)
    ap.add_argument("--source", required=True, type=Path, help="被标注数据的源 JSONL")
    ap.add_argument("--output-prefix", required=True, type=Path)
    args = ap.parse_args(argv)

    verdicts = parse_verdicts(args.verdict_file)
    print(f"判定文件解析到 {len(verdicts)} 条标注")

    records = load_jsonl(args.source)
    # review 文件的表头 id 可能是 request_id（筛选池）或 task_id（sandbox_task.v1），自动识别
    by_id: dict[str, dict[str, Any]] = {}
    for r in records:
        for key in ("request_id", "task_id"):
            if r.get(key):
                by_id[r[key]] = r
    id_field = "task_id" if records and records[0].get("task_id") else "request_id"
    print(f"源文件 {len(records)} 条（按 {id_field} 匹配）")

    buckets: dict[str, list[dict[str, Any]]] = {"keep": [], "drop": [], "undecided": []}
    missing = []
    for rid, info in verdicts.items():
        rec = by_id.get(rid)
        if rec is None:
            missing.append(rid)
            continue
        rec = dict(rec)
        if rec.get("schema_version") == "sandbox_task.v1":
            # 任务文件的 schema 是固定 5 字段，不往里塞评审字段
            buckets[info["verdict"]].append(rec)
        else:
            rec["_verdict"] = info["verdict"]
            rec["_review_index"] = info["index"]
            if info["note"]:
                rec["_review_note"] = info["note"]
            buckets[info["verdict"]].append(rec)

    if missing:
        print(f"  警告：{len(missing)} 个 request_id 在源文件里找不到（源文件可能已被重跑覆盖）",
              file=sys.stderr)
        for m in missing[:5]:
            print(f"    {m}", file=sys.stderr)

    args.output_prefix.parent.mkdir(parents=True, exist_ok=True)
    paths = {}
    for name, suffix in (("keep", "kept"), ("drop", "dropped"), ("undecided", "undecided")):
        p = args.output_prefix.with_name(f"{args.output_prefix.name}.{suffix}.jsonl")
        write_jsonl(p, buckets[name])
        paths[name] = p

    total = sum(len(v) for v in buckets.values())
    print()
    for name, suffix in (("keep", "保留"), ("drop", "丢弃"), ("undecided", "待定")):
        n = len(buckets[name])
        pct = n / total * 100 if total else 0
        print(f"  {suffix}  {n:>4}  ({pct:>5.1f}%)  → {paths[name]}")

    summary = {
        "verdict_file": str(args.verdict_file),
        "source": str(args.source),
        "annotated": len(verdicts),
        "kept": len(buckets["keep"]),
        "dropped": len(buckets["drop"]),
        "undecided": len(buckets["undecided"]),
        "keep_rate": round(len(buckets["keep"]) / total * 100, 2) if total else 0,
        "missing_ids": missing,
        "undecided_ids": [
            r.get("task_id") or r.get("request_id") for r in buckets["undecided"]
        ],
    }
    sp = args.output_prefix.with_name(f"{args.output_prefix.name}.verdict_summary.json")
    sp.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"  统计   → {sp}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
