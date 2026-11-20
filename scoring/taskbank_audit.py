#!/usr/bin/env python3
"""Audit a task bank for agent-evaluation fitness.

Produces the numbers behind docs/题库诊断报告-文本agent多轮202608.md so the
diagnosis stays reproducible and can be re-run against the next bank.

The keyword probes are deliberately coarse: they are meant to establish an order
of magnitude ("是 76% 还是 8%"), not to classify any individual turn correctly.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path
from typing import Dict, List

from taskbank_import import build_tasks, read_sheet

ROOT = Path(__file__).resolve().parent

# --- probes -----------------------------------------------------------------

AGENT_SIGNALS = {
    "产出交付物": ["文件", "文档", "表格", "excel", "xlsx", "word", "docx", "ppt",
                "导出", "保存", "生成一份", "写一份", "写个", "做一个", "附件", "下载"],
    "外部副作用": ["发送", "发给", "发邮件", "邮件", "提醒", "日历", "日程", "预订",
                "订票", "下单", "购买", "报名", "提交", "转账"],
    "实时检索": ["最新", "今天", "现在", "实时", "当前", "近期", "明天", "本周",
               "最近", "价格", "多少钱", "股价", "天气"],
    "多步执行": ["然后", "再", "接着", "先", "之后", "分别", "逐个", "批量", "整理成", "汇总"],
}

# 引用了用户侧的东西（附件/文件/上下文），若无材料留底则该轮不可判定
PRESUPPOSITION = ["我的", "这个", "这份", "这些", "这张", "这批", "我这",
                  "上传", "附件", "截图", "文件夹", "聊天记录"]

# 参考答案写成了给标注员的元指令，而不是一段可对照的回复
META_REFERENCE = ["理想回复", "应追问", "需要追问", "的追问", "应该反问",
                  "问题信息少", "理想答案", "参考思路"]

# 后续轮是否真的依赖上文
ANAPHORA = ["这", "那", "它", "上面", "刚才", "前面", "之前", "你说", "以上", "其中", "该"]

CATEGORY_BUCKETS = {
    "写作与表达": ["写作", "表达", "内容创作", "翻译", "演示", "汇报", "沟通", "材料"],
    "学习与教研": ["教学", "课程", "学习", "论文", "文献", "实验", "研究", "教育"],
    "生活与消费": ["生活", "消费", "出行", "健身", "饮食", "兴趣", "公共事务"],
    "办公与协作": ["办公", "会议", "项目", "招聘", "数据", "表格", "文档", "管理", "决策", "流程"],
}


def audit(xlsx_path: Path) -> Dict:
    rows = read_sheet(xlsx_path)
    tasks = build_tasks(rows)
    turns = [(t, tn) for t in tasks for tn in t["turns"]]
    n = len(turns)

    # 1. agent 能力信号
    sig_hits = Counter()
    turns_with_any = 0
    for _, tn in turns:
        q = tn["block_a"]["user_query"]
        matched = [c for c, kws in AGENT_SIGNALS.items() if any(k in q for k in kws)]
        for c in matched:
            sig_hits[c] += 1
        if matched:
            turns_with_any += 1

    # 2. 参考答案形态与成色
    ref_lens: List[int] = []
    prose = structured = meta = empty_ref = short_ref = 0
    meta_examples = []
    for t, tn in turns:
        r = (tn["block_b"]["reference_answer"] or "").strip()
        if not r:
            empty_ref += 1
            continue
        ref_lens.append(len(r))
        if any(m in r for m in ("|", "---", "\t")):
            structured += 1
        else:
            prose += 1
        if len(r) < 40:
            short_ref += 1
        if any(m in r for m in META_REFERENCE):
            meta += 1
            if len(meta_examples) < 6:
                meta_examples.append(
                    {"task_id": t["task_id"], "turn": tn["idx"], "text": r[:60].replace("\n", " / ")}
                )
    ref_lens.sort()

    # 3. 多轮依赖
    follow = dep = 0
    for t in tasks:
        for tn in t["turns"]:
            if tn["idx"] == 1:
                continue
            follow += 1
            if any(d in tn["block_a"]["user_query"] for d in ANAPHORA):
                dep += 1

    # 4. 预设了不存在的上下文
    presup = []
    for t, tn in turns:
        q = tn["block_a"]["user_query"]
        if any(p in q for p in PRESUPPOSITION) and not tn["block_b"]["materials_text"]:
            presup.append({"task_id": t["task_id"], "turn": tn["idx"], "query": q[:70]})

    # 5. 完整度
    ids_in_sheet = defaultdict(set)
    for r in rows:
        if r["题库id"]:
            ids_in_sheet[r["题库id"]].add(bool(r["user问题"]))
    shells = sum(1 for v in ids_in_sheet.values() if v == {False})

    # 6. 材料 / 唯一性
    with_materials = sum(1 for _, tn in turns if tn["block_b"]["materials_text"])
    uniqueness = Counter(str(tn["block_b"]["answer_unique"]) for _, tn in turns)

    # 7. 类目
    cat_counts = Counter(t["category"] for t in tasks)
    buckets = Counter()
    for cat, cnt in cat_counts.items():
        for b, kws in CATEGORY_BUCKETS.items():
            if any(k in cat for k in kws):
                buckets[b] += cnt
                break
        else:
            buckets["其他"] += cnt

    return {
        "source": xlsx_path.name,
        "scale": {
            "ids_in_sheet": len(ids_in_sheet),
            "tasks_with_content": len(tasks),
            "empty_shell_tasks": shells,
            "valid_turns": n,
            "turn_completeness": dict(sorted(Counter(t["n_turns"] for t in tasks).items())),
        },
        "agent_signals": {
            "per_signal": dict(sig_hits),
            "any_signal": turns_with_any,
            "no_signal": n - turns_with_any,
            "no_signal_rate": round((n - turns_with_any) / n, 4) if n else 0,
        },
        "reference_answers": {
            "prose": prose,
            "structured": structured,
            "empty": empty_ref,
            "shorter_than_40": short_ref,
            "meta_instruction_not_answer": meta,
            "meta_examples": meta_examples,
            "length_p50": ref_lens[len(ref_lens) // 2] if ref_lens else 0,
            "length_p90": ref_lens[int(len(ref_lens) * 0.9)] if ref_lens else 0,
            "length_max": ref_lens[-1] if ref_lens else 0,
        },
        "multiturn_dependency": {
            "follow_up_turns": follow,
            "with_anaphora": dep,
            "rate": round(dep / follow, 4) if follow else 0,
        },
        "unverifiable_turns": {
            "presupposes_missing_context": len(presup),
            "rate": round(len(presup) / n, 4) if n else 0,
            "examples": presup[:8],
        },
        "grounding": {
            "with_materials": with_materials,
            "without_materials": n - with_materials,
            "rate_without": round((n - with_materials) / n, 4) if n else 0,
        },
        "uniqueness_labels": dict(uniqueness),
        "categories": {
            "with_content": len(cat_counts),
            "tasks_per_category": dict(Counter(cat_counts.values())),
            "buckets": dict(buckets),
        },
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--xlsx", default=str(ROOT.parent / "fixtures" / "题库扩充-文本agent多轮体感评测202608.xlsx"))
    ap.add_argument("-o", "--output", default="")
    args = ap.parse_args()

    report = audit(Path(args.xlsx))
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.output:
        Path(args.output).write_text(text, encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
