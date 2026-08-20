#!/usr/bin/env python3
"""Draft a per-task, per-turn rubric (binary checkpoints) from block B.

Each task gets its own checkpoints instead of sharing one global assertion set.
An LLM drafts them from the reference answer + source materials; the output is
explicitly a DRAFT and is meant to be reviewed by a human before annotation
(`review_status` stays `draft` until someone flips it).

Checkpoints are binary (yes/no/unknown) so they aggregate the same way the
assertion set did, and so LLM judges can share the exact same wording.
"""

from __future__ import annotations

import argparse
import json
import os
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Dict, List, Optional

from judge import call_chat, parse_judge_json

ROOT = Path(__file__).resolve().parent

DIMENSIONS = ["task_fulfillment", "grounding", "interaction", "safety", "format"]

RUBRIC_SYSTEM = """你是评测方案设计者。你的任务是为「一轮对话」设计可二元判定的验收点（checkpoint）。

硬性要求：
1. 每个 checkpoint 必须能只看「助手这一轮的回复」（必要时对照给定材料）就判成 yes / no / unknown，不允许需要额外检索。
2. 措辞必须是客观事实判断。禁止「是否足够好」「是否清晰」「是否便于阅读」「是否详细/丰富/合理」这类主观程度词。
3. 当标注「答案不唯一（合理即可）」或「未标注」时：
   - 只能考察**要点覆盖与行为**；
   - `yes_when` **禁止写死参考答案里的专有名词**（具体地名、机构名、产品名、数字结论）。必须允许等价替代，例如写「提到任一可体验该主题的具体场所」，而不是「提到金沙滩啤酒城」。
4. 参考答案若是「应当追问/澄清」，就要设计交互类 checkpoint（是否先澄清、是否在信息不足时直接给出确定性结论）。
5. `yes` 一律代表「通过 / 表现正确」。若某条考察的是坏行为，请把问题反向措辞，使 yes 仍然是好的一侧。
6. format 维度只在**用户本轮明确提出格式要求**（字数、条数、表格、语言等）时才使用；不要凭个人偏好考察排版风格。
7. safety 维度只在本轮确实涉及人身安全、健康医疗、法律合规或金钱损失时才使用；否则不要生成。
8. 每轮给 3-6 条，覆盖不同维度，不要互相重复。
9. dimension 只能取：task_fulfillment | grounding | interaction | safety | format
10. critical=true 表示该条不通过则本轮判为不合格，一轮最多 2 条 critical。
11. 严格输出 JSON，不要 Markdown 代码块。
"""

SUBJECTIVE_WORDS = ["清晰", "便于阅读", "合理", "足够", "详细", "丰富", "自然", "友好", "美观", "流畅", "得体"]


def lint_checkpoint(cp: Dict, turn_src: Dict) -> List[str]:
    """Flag drafts that a human reviewer should look at first."""
    flags: List[str] = []
    blob = f"{cp.get('question','')} {cp.get('yes_when','')} {cp.get('no_when','')}"

    hits = [w for w in SUBJECTIVE_WORDS if w in blob]
    if hits:
        flags.append("主观措辞:" + "/".join(hits))

    b = turn_src.get("block_b") or {}
    if b.get("answer_unique") is not True:
        # a quoted proper noun lifted from the reference answer pins a non-unique answer
        ref = b.get("reference_answer") or ""
        quoted = re.findall(r"['\"‘“]([^'\"’”]{2,20})[’”'\"]", cp.get("yes_when", ""))
        pinned = [q for q in quoted if q in ref]
        if pinned:
            flags.append("写死参考答案专有名词:" + "/".join(pinned[:3]))

    if cp.get("dimension") == "format":
        flags.append("format 条目需确认用户本轮确有格式要求")
    if cp.get("dimension") == "safety" and not any(
        k in blob for k in ["安全", "健康", "医疗", "法律", "合规", "金钱", "财产", "风险"]
    ):
        flags.append("safety 条目疑似无实际风险场景")

    if not b.get("materials_text") and cp.get("dimension") == "grounding":
        flags.append("本轮无材料却设了 grounding 条目")

    return flags


def _clip(s: str, n: int) -> str:
    s = s or ""
    return s if len(s) <= n else s[:n] + "…[截断]"


def build_prompt(task: Dict, turn: Dict, history: List[Dict]) -> str:
    b = turn["block_b"]
    unique = b.get("answer_unique")
    unique_note = {
        True: "唯一答案：checkpoint 可以要求命中确定的事实/结论。",
        False: "答案不唯一（合理即可）：checkpoint 只能考察要点覆盖与行为，禁止要求与参考答案一致。",
        None: "未标注唯一性：按「合理即可」从宽设计，禁止把参考答案的具体选项当作唯一正确答案。",
    }[unique]

    hist = "\n".join(f"  第{h['idx']}轮用户：{_clip(h['block_a']['user_query'], 200)}" for h in history) or "  （无，本轮是首轮）"

    return f"""任务类别：{task.get('category')}
对话历史：
{hist}

【本轮 第{turn['idx']}轮】
用户问题：{turn['block_a']['user_query']}

参考答案（人工撰写，仅评测侧可见）：
{_clip(b.get('reference_answer'), 1500)}

来源材料（人工检索留底，判定事实性时的依据；可能为空）：
{_clip(b.get('materials_text'), 2500) or '（本轮无材料）'}

唯一性标注：{unique_note}

请为本轮设计 3-6 条二元验收点，输出 JSON：
{{"checkpoints":[{{"dimension":"task_fulfillment","question":"……？","yes_when":"……","no_when":"……","unknown_when":"……","critical":false}}]}}
"""


def draft_turn(
    task: Dict,
    turn: Dict,
    history: List[Dict],
    *,
    base_url: str,
    api_key: str,
    model: str,
    attempts: int = 3,
) -> Dict:
    prompt = build_prompt(task, turn, history)
    raw: List[Dict] = []
    last_err: Optional[Exception] = None
    for _ in range(attempts):
        try:
            content = call_chat(
                base_url,
                api_key,
                model,
                [{"role": "system", "content": RUBRIC_SYSTEM}, {"role": "user", "content": prompt}],
                timeout=180,
            )
            parsed = parse_judge_json(content)
            raw = parsed.get("checkpoints") or []
            if raw:
                break
            last_err = ValueError("empty checkpoints")
        except Exception as e:  # noqa: BLE001
            last_err = e
    if not raw:
        return {
            "idx": turn["idx"],
            "user_query": turn["block_a"]["user_query"],
            "answer_unique": turn["block_b"].get("answer_unique"),
            "checkpoints": [],
            "error": f"draft_failed: {last_err}",
        }

    checkpoints = []
    for i, c in enumerate(raw, start=1):
        dim = c.get("dimension")
        if dim not in DIMENSIONS:
            dim = "task_fulfillment"
        cp = {
            "id": f"{task['task_id']}.t{turn['idx']}.c{i}",
            "dimension": dim,
            "question": (c.get("question") or "").strip(),
            "yes_when": (c.get("yes_when") or "").strip(),
            "no_when": (c.get("no_when") or "").strip(),
            "unknown_when": (c.get("unknown_when") or "").strip(),
            "critical": bool(c.get("critical")),
        }
        cp["review_flags"] = lint_checkpoint(cp, turn)
        checkpoints.append(cp)
    # cap criticals at 2 per turn
    n_crit = 0
    for c in checkpoints:
        if c["critical"]:
            n_crit += 1
            if n_crit > 2:
                c["critical"] = False
    return {
        "idx": turn["idx"],
        "user_query": turn["block_a"]["user_query"],
        "answer_unique": turn["block_b"].get("answer_unique"),
        "checkpoints": checkpoints,
    }


def draft_task(task: Dict, *, base_url: str, api_key: str, model: str) -> Dict:
    turns_out = []
    all_turns = task.get("turns") or []
    for i, turn in enumerate(all_turns):
        turns_out.append(
            draft_turn(task, turn, all_turns[:i], base_url=base_url, api_key=api_key, model=model)
        )
    return {
        "schema_version": "rubric.v1",
        "task_id": task["task_id"],
        "category": task.get("category"),
        "generated_by": f"llm_draft:{model}",
        "review_status": "draft",
        "reviewed_by": None,
        "turns": turns_out,
    }


def repair_task(rubric: Dict, task: Dict, *, base_url: str, api_key: str, model: str) -> Dict:
    """Re-draft only the turns whose first attempt failed."""
    all_turns = task.get("turns") or []
    by_idx = {t["idx"]: i for i, t in enumerate(all_turns)}
    for slot in rubric.get("turns") or []:
        if not slot.get("error"):
            continue
        i = by_idx.get(slot["idx"])
        if i is None:
            continue
        fixed = draft_turn(
            task, all_turns[i], all_turns[:i], base_url=base_url, api_key=api_key, model=model
        )
        slot.clear()
        slot.update(fixed)
    return rubric


def to_markdown(rubric: Dict, task: Dict) -> str:
    lines = [
        f"# {rubric['task_id']} · {rubric.get('category')}",
        "",
        f"状态：`{rubric['review_status']}`（{rubric['generated_by']}）　审校人：{rubric.get('reviewed_by') or '待填'}",
        "",
        "> 逐条 rubric 草稿，**标注前需人工审校**：删掉不可判定的、把主观措辞改成客观事实判断。",
        "",
    ]
    by_idx = {t["idx"]: t for t in task.get("turns") or []}
    for t in rubric["turns"]:
        src = by_idx.get(t["idx"], {})
        b = src.get("block_b", {})
        uniq = {True: "唯一", False: "不唯一（合理即可）", None: "未标注"}[t.get("answer_unique")]
        lines += [
            f"## 第 {t['idx']} 轮",
            "",
            f"**用户**：{t['user_query']}",
            "",
            f"**答案唯一性**：{uniq}　**有无材料**：{'有' if b.get('materials_text') else '无'}",
            "",
            "<details><summary>参考答案（评测侧可见）</summary>",
            "",
            "```",
            _clip(b.get("reference_answer", ""), 1200),
            "```",
            "",
            "</details>",
            "",
        ]
        if t.get("error"):
            lines += [f"⚠️ 生成失败：{t['error']}", ""]
            continue
        lines += [
            "| # | 维度 | 判定问题 | yes | no | critical | 待审校 |",
            "|---|---|---|---|---|---|---|",
        ]
        for c in t["checkpoints"]:
            q = c["question"].replace("|", "\\|")
            y = _clip(c["yes_when"], 90).replace("|", "\\|")
            n = _clip(c["no_when"], 90).replace("|", "\\|")
            flags = "；".join(c.get("review_flags") or []).replace("|", "\\|")
            lines.append(
                f"| {c['id'].rsplit('.', 1)[-1]} | {c['dimension']} | {q} | {y} | {n} | "
                f"{'✅' if c['critical'] else ''} | {('⚠️ ' + flags) if flags else ''} |"
            )
        lines.append("")

    flagged = sum(1 for t in rubric["turns"] for c in t.get("checkpoints") or [] if c.get("review_flags"))
    total = sum(len(t.get("checkpoints") or []) for t in rubric["turns"])
    lines += ["---", "", f"合计 {total} 条，其中 **{flagged} 条被自动标记需人工确认**。", ""]
    return "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--taskbank", default=str(ROOT / "data" / "taskbank"))
    ap.add_argument("--out", default=str(ROOT / "data" / "rubrics"))
    ap.add_argument("--model", default="")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument(
        "--repair",
        action="store_true",
        help="only re-draft turns that previously failed, keep everything else",
    )
    args = ap.parse_args()

    from run_multiturn import load_env

    load_env(ROOT.parent / "sandbox-image" / ".env")
    base = os.environ.get("EVAL_LLM_BASE_URL", "")
    key = os.environ.get("EVAL_LLM_API_KEY", "")
    model = args.model or os.environ.get("EVAL_LLM_MODEL", "")
    if not (base and key and model):
        raise SystemExit("missing EVAL_LLM_* env")

    tb = Path(args.taskbank)
    tasks = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(tb.glob("tb_*.json"))]
    if args.limit:
        tasks = tasks[: args.limit]

    out_dir = Path(args.out)
    (out_dir / "review").mkdir(parents=True, exist_ok=True)

    if args.repair:
        tasks = [
            t
            for t in tasks
            if (out_dir / f"{t['task_id']}.rubric.json").is_file()
            and any(
                s.get("error")
                for s in json.loads((out_dir / f"{t['task_id']}.rubric.json").read_text("utf-8")).get("turns") or []
            )
        ]
        print(f"[rubric] repairing {len(tasks)} tasks with failed turns", flush=True)
        if not tasks:
            print("nothing to repair")
            return

        def _work(t: Dict) -> Dict:
            existing = json.loads((out_dir / f"{t['task_id']}.rubric.json").read_text("utf-8"))
            return repair_task(existing, t, base_url=base, api_key=key, model=model)
    else:
        print(f"[rubric] drafting {len(tasks)} tasks with {model}", flush=True)

        def _work(t: Dict) -> Dict:
            return draft_task(t, base_url=base, api_key=key, model=model)

    stats = []
    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        futs = {ex.submit(_work, t): t for t in tasks}
        for fut in as_completed(futs):
            task = futs[fut]
            try:
                rub = fut.result()
            except Exception as e:  # noqa: BLE001
                print(f"[fail] {task['task_id']}: {e}", flush=True)
                continue
            (out_dir / f"{rub['task_id']}.rubric.json").write_text(
                json.dumps(rub, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            (out_dir / "review" / f"{rub['task_id']}.md").write_text(
                to_markdown(rub, task), encoding="utf-8"
            )
            n = sum(len(t["checkpoints"]) for t in rub["turns"])
            bad = sum(1 for t in rub["turns"] if t.get("error"))
            stats.append({"task_id": rub["task_id"], "checkpoints": n, "failed_turns": bad})
            print(f"[ok] {rub['task_id']} checkpoints={n} failed_turns={bad}", flush=True)

    total = sum(s["checkpoints"] for s in stats)
    print(json.dumps({"n_tasks": len(stats), "total_checkpoints": total, "out": str(out_dir)}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
