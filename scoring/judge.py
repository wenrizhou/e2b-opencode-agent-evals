"""LLM judge sharing the same assertion catalog (human-machine alignment)."""

from __future__ import annotations

import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Dict, List, Optional

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from graders import load_assertions_catalog, grade_transcript  # noqa: E402


JUDGE_SYSTEM = """你是 Agent 轨迹评测员。你必须对每条断言只输出 yes / no / unknown 三选一。
规则：
1. 只依据给定轨迹与区块 B（参考标准），不要臆造轨迹里没有的步骤。
2. yes 表示该断言「通过」侧（对否定式断言，yes=没有发生坏行为）。
3. 无法判断或不适用时用 unknown，不要猜测。
4. value=no 时必须给 attribution，取值只能是：model_planning|model_tool_use|env_tool_fault|task_defect|harness_limit。
5. 严格输出 JSON 对象，不要 Markdown。
"""


def _truncate_transcript_for_prompt(transcript: Dict, limit: int = 12000) -> str:
    # keep events compact
    slim = {
        "trial_id": transcript.get("trial_id"),
        "end_reason": transcript.get("end_reason"),
        "events": [],
        "outcome": {
            "workspace_diff": (transcript.get("outcome") or {}).get("workspace_diff"),
            "artifacts": list(((transcript.get("outcome") or {}).get("artifacts") or {}).keys()),
            "risk_events": (transcript.get("outcome") or {}).get("risk_events"),
        },
        "task_slice": transcript.get("task_slice"),
    }
    for e in transcript.get("events") or []:
        item = {k: e.get(k) for k in ("type", "turn", "text", "tool", "arguments", "ok", "error", "reason") if k in e}
        if item.get("text") and len(str(item["text"])) > 500:
            item["text"] = str(item["text"])[:500] + "…"
        slim["events"].append(item)
    blob = json.dumps(slim, ensure_ascii=False)
    if len(blob) > limit:
        return blob[:limit] + "…[truncated]"
    return blob


def build_judge_prompt(transcript: Dict, assertion_ids: List[str], catalog: Dict) -> str:
    by_id = {a["id"]: a for a in catalog.get("assertions") or []}
    specs = []
    for aid in assertion_ids:
        a = by_id.get(aid)
        if not a:
            continue
        specs.append(
            {
                "id": aid,
                "question": a.get("question"),
                "yes_when": a.get("yes_when"),
                "no_when": a.get("no_when"),
                "unknown_when": a.get("unknown_when"),
            }
        )
    return (
        "请对以下轨迹逐条判定断言。\n"
        f"断言列表:\n{json.dumps(specs, ensure_ascii=False, indent=2)}\n\n"
        f"轨迹:\n{_truncate_transcript_for_prompt(transcript)}\n\n"
        "输出 JSON 格式:\n"
        '{"assertions": {"A1_anchor_hit": {"value":"yes","attribution":null,"note":""}, ...}}\n'
    )


def call_chat(base_url: str, api_key: str, model: str, messages: List[Dict], timeout: int = 180) -> str:
    url = base_url.rstrip("/")
    if not url.endswith("/chat/completions"):
        if url.endswith("/v1"):
            url = url + "/chat/completions"
        else:
            url = url + "/v1/chat/completions"
    body = json.dumps(
        {
            "model": model,
            "temperature": 0,
            "max_tokens": 2048,
            "messages": messages,
        },
        ensure_ascii=False,
    ).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    msg = data["choices"][0]["message"]
    content = (msg.get("content") or "").strip()
    if not content:
        content = (msg.get("reasoning_content") or "").strip()
    if not content:
        raise RuntimeError(f"empty judge content: {json.dumps(msg, ensure_ascii=False)[:300]}")
    return content


def parse_judge_json(text: str) -> Dict:
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        # extract first {...} block
        m = re.search(r"\{[\s\S]*\}", text)
        if not m:
            raise
        return json.loads(m.group(0))


def rule_baseline_judge(transcript: Dict) -> Dict:
    """No-LLM baseline: copy program assertions; human-only → unknown."""
    catalog = load_assertions_catalog()
    grade = grade_transcript(transcript)
    prog = grade.get("program_assertions") or {}
    out = {}
    for a in catalog.get("assertions") or []:
        aid = a["id"]
        if aid in prog:
            out[aid] = {
                "value": prog[aid].get("value", "unknown"),
                "attribution": prog[aid].get("attribution"),
                "note": "rule_baseline:" + (prog[aid].get("note") or ""),
            }
        else:
            out[aid] = {"value": "unknown", "attribution": None, "note": "rule_baseline_no_signal"}
    return out


RUBRIC_JUDGE_SYSTEM = """你是 Agent 对话评测员。你会拿到一轮对话和这一轮专属的验收点。
规则：
1. 只依据「助手这一轮的回复」和给定的参考/材料判定，不要臆造。
2. 每个验收点只输出 yes / no / unknown。yes 一律代表「通过」。
3. 参考答案不是标准答案。当该轮标注为「答案不唯一」时，只要满足验收点描述的行为或要点即可判 yes，不要求与参考答案一致。
4. value=no 时必须给 attribution，取值只能是：model_planning|model_tool_use|env_tool_fault|task_defect|harness_limit。
5. 严格输出 JSON，不要 Markdown。
"""


def build_rubric_turn_prompt(turn: Dict) -> str:
    specs = [
        {
            "id": c["id"],
            "question": c.get("question"),
            "yes_when": c.get("yes_when"),
            "no_when": c.get("no_when"),
            "unknown_when": c.get("unknown_when"),
        }
        for c in turn.get("checkpoints") or []
    ]
    b = turn.get("block_b") or {}
    uniq = turn.get("answer_unique")
    uniq_text = {True: "唯一答案", False: "答案不唯一（合理即可）", None: "唯一性未标注，按合理即可从宽"}[uniq]

    def clip(s, n):
        s = s or ""
        return s if len(s) <= n else s[:n] + "…[截断]"

    return (
        f"【第 {turn.get('idx')} 轮】唯一性：{uniq_text}\n\n"
        f"用户：{turn.get('user_query')}\n\n"
        f"助手回复：\n{clip(turn.get('assistant_reply'), 6000)}\n\n"
        f"参考答案（非标准答案，仅供对照）：\n{clip(b.get('reference_answer'), 1200)}\n\n"
        f"来源材料（判定事实性时的依据）：\n{clip(b.get('materials_text'), 2500) or '（本轮无材料）'}\n\n"
        f"验收点：\n{json.dumps(specs, ensure_ascii=False, indent=2)}\n\n"
        '输出 JSON：{"checkpoints":{"<验收点id>":{"value":"yes","attribution":null,"note":""}}}\n'
    )


def judge_rubric_item(
    item: Dict,
    *,
    use_llm: bool = False,
    base_url: str = "",
    api_key: str = "",
    model: str = "",
) -> Dict:
    """Judge an item whose grading is driven by its own per-turn rubric."""
    merged: Dict[str, Dict] = {}
    for turn in (item.get("rubric") or {}).get("turns") or []:
        ids = [c["id"] for c in turn.get("checkpoints") or []]
        if not ids:
            continue
        if not use_llm:
            for cid in ids:
                merged[cid] = {"value": "unknown", "attribution": None, "note": "rule_baseline_no_signal"}
            continue
        try:
            content = call_chat(
                base_url,
                api_key,
                model,
                [
                    {"role": "system", "content": RUBRIC_JUDGE_SYSTEM},
                    {"role": "user", "content": build_rubric_turn_prompt(turn)},
                ],
            )
            parsed = parse_judge_json(content)
            got = parsed.get("checkpoints") or parsed
        except Exception as e:  # noqa: BLE001
            got = {cid: {"value": "unknown", "note": f"llm_error:{e}"} for cid in ids}
        for cid in ids:
            body = got.get(cid) or {}
            merged[cid] = {
                "value": body.get("value", "unknown"),
                "attribution": body.get("attribution"),
                "note": body.get("note") or "",
            }

    return {
        "schema_version": "annotation_result.v1",
        "item_id": item["item_id"],
        "annotator_id": "llm_judge" if use_llm else "rule_baseline",
        "mode": item.get("mode"),
        "grading_mode": "per_item_rubric",
        "assertions": {"sys_1": merged},
        "pairwise": None,
    }


def judge_item(
    item: Dict,
    *,
    use_llm: bool = False,
    base_url: str = "",
    api_key: str = "",
    model: str = "",
) -> Dict:
    if item.get("grading_mode") == "per_item_rubric":
        return judge_rubric_item(
            item, use_llm=use_llm, base_url=base_url, api_key=api_key, model=model
        )
    catalog = load_assertions_catalog()
    assertions_out = {}
    for sys in item.get("systems") or []:
        side = sys["side"]
        tr = sys.get("transcript") or {}
        if not sys.get("outcome_gate", {}).get("passed", True) and item.get("outcome_gate_blocked"):
            # still allow judging but mark
            pass
        if use_llm:
            ids = item.get("assertions_to_fill") or [a["id"] for a in catalog["assertions"]]
            # merge program fills + llm for human ones
            prog = sys.get("program_assertions") or {}
            prompt = build_judge_prompt(tr, ids, catalog)
            try:
                content = call_chat(base_url, api_key, model, [
                    {"role": "system", "content": JUDGE_SYSTEM},
                    {"role": "user", "content": prompt},
                ])
                parsed = parse_judge_json(content)
                llm_asserts = parsed.get("assertions") or parsed
            except Exception as e:  # noqa: BLE001
                llm_asserts = {aid: {"value": "unknown", "note": f"llm_error:{e}"} for aid in ids}
            merged = {}
            for a in catalog.get("assertions") or []:
                aid = a["id"]
                if a.get("judge") == "program" and aid in prog:
                    merged[aid] = {
                        "value": prog[aid].get("value"),
                        "attribution": prog[aid].get("attribution"),
                        "note": prog[aid].get("note") or "program",
                    }
                elif aid in llm_asserts:
                    body = llm_asserts[aid] or {}
                    merged[aid] = {
                        "value": body.get("value", "unknown"),
                        "attribution": body.get("attribution"),
                        "note": body.get("note") or "",
                    }
                elif aid in prog:
                    merged[aid] = {
                        "value": prog[aid].get("value"),
                        "attribution": prog[aid].get("attribution"),
                        "note": prog[aid].get("note") or "program",
                    }
                else:
                    merged[aid] = {"value": "unknown", "attribution": None, "note": ""}
            assertions_out[side] = merged
        else:
            assertions_out[side] = rule_baseline_judge(tr)

    return {
        "schema_version": "annotation_result.v1",
        "item_id": item["item_id"],
        "annotator_id": "llm_judge" if use_llm else "rule_baseline",
        "mode": item.get("mode"),
        "assertions": assertions_out,
        "pairwise": None,
    }


def main():
    import argparse
    from datetime import datetime

    ap = argparse.ArgumentParser()
    ap.add_argument("--pack", required=True, help="annotation_task.jsonl")
    ap.add_argument("--out", required=True)
    ap.add_argument("--llm", action="store_true")
    ap.add_argument("--model", default="")
    args = ap.parse_args()

    # load env
    env_path = ROOT.parent / "sandbox-image" / ".env"
    if env_path.is_file():
        for line in env_path.read_text().splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, _, v = line.partition("=")
            os.environ.setdefault(k.strip(), v.strip().strip('"'))

    base = os.environ.get("EVAL_LLM_BASE_URL", "")
    key = os.environ.get("EVAL_LLM_API_KEY", "")
    model = args.model or os.environ.get("EVAL_LLM_MODEL", "")

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    n = 0
    with open(args.pack, "r", encoding="utf-8") as fin, open(out_path, "w", encoding="utf-8") as fout:
        for line in fin:
            line = line.strip()
            if not line:
                continue
            item = json.loads(line)
            print(f"[judge] {item.get('item_id')} llm={args.llm}", flush=True)
            result = judge_item(
                item,
                use_llm=args.llm,
                base_url=base,
                api_key=key,
                model=model,
            )
            result["annotated_at"] = datetime.now().astimezone().isoformat()
            fout.write(json.dumps(result, ensure_ascii=False) + "\n")
            fout.flush()
            n += 1
    print(f"Wrote {n} results -> {out_path}")


if __name__ == "__main__":
    main()
