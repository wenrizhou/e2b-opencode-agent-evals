#!/usr/bin/env python3
"""把去重后的数据清成「可人工/强模型逐条筛选」的候选集。

不做精细打分，只干两件事：
  1. 删掉公开 benchmark 题库流量
  2. 删掉明显不是真实用户提问的东西（批量模板、harness 泄漏、测试探针、不自包含）

每条被删的记录都带 `_removed_reasons`，规则命中数和样例会打进 summary，
方便回头审核某条规则是不是误伤。

输出（按语言分开，中英各一份）：
  screen_zh.jsonl      中文 + 中英混合，待筛
  screen_en.jsonl      英文，待筛
  removed.jsonl        被删的，带原因
  summary.json         各规则命中数 + 样例
  preview_zh.txt       中文候选的纯文本预览，直接 cat 就能看

用法：
  python3 scripts/clean_for_screening.py \
    --input-dir data/12_minicpm2b_return_data \
    --output-dir data/12_minicpm2b_return_data/screening
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Optional, Sequence

sys.path.insert(0, str(Path(__file__).resolve().parent))
from minhash_dedup import _flatten_content  # noqa: E402


# ============================================================================
# 规则表
# ============================================================================
# 每条规则 = (规则名, 编译后的正则, 作用域)
#   作用域 "first" = 只看第一轮；"any" = 任意一轮命中即算
#
# 分组只为了 summary 里好读，不影响判定逻辑。

RULES: list[tuple[str, str, re.Pattern[str], str]] = []


def rule(group: str, name: str, pattern: str, scope: str = "any", flags: int = 0) -> None:
    RULES.append((group, name, re.compile(pattern, flags), scope))


# ---- A. 公开 benchmark 题库 ------------------------------------------------
rule("benchmark", "mmlu_options", r"Options:\s*[A-J][\.\)]", "any")
rule("benchmark", "mcq_abc_inline", r"\bA\.\s.{1,120}\bB\.\s.{1,120}\bC\.\s", "any", re.S)
rule("benchmark", "mcq_instruction",
     r"^\s*(Answer the following multiple[- ]choice question"
     r"|What is the correct answer to this question"
     r"|This question refers to the following information)", "first", re.I)
rule("benchmark", "question_prefix", r"^\s*Question:\s", "first")
rule("benchmark", "bbh_q_prefix", r"^\s*Q:\s", "first")
rule("benchmark", "fewshot_qa_pairs", r"\nA:\s.{0,200}\nQ:\s", "any", re.S)
rule("benchmark", "math_problem_instruction",
     r"^\s*Solve the following (competition )?math problem", "first", re.I)
rule("benchmark", "massive_locale_fewshot",
     r"Examples for locale\s+[a-z]{2}-[A-Z]{2}", "any")
rule("benchmark", "massive_utterance_intent",
     r"Utterance\s*\([a-z]{2}-[A-Z]{2}\)\s*:|Utterance:\s.{0,300}?\bIntent:", "any", re.S)
rule("benchmark", "semantic_parse_template", r"\bParse:\s*\w+\s*\(", "any")

# ---- B. 批量模板 / 生产 prompt ---------------------------------------------
rule("template", "role_extractor_json",
     r"^你是[^\n。]{2,40}(器|模块|助手|流水线)[^\n]{0,40}[。\n][\s\S]{0,400}?"
     r"(只输出|严格输出|仅输出)[^\n]{0,20}(JSON|json)", "first")
rule("template", "json_only_instruction",
     r"(只输出一个\s*JSON\s*对象|严格输出单个\s*JSON\s*对象)", "first")
rule("template", "app_builder_master", r"^#\s*2B MASTER", "first")
rule("template", "skill_prompt_block", r"^##\s*Current Skill", "first")
rule("template", "session_title_json",
     r"^Generate the session title from this JSON array", "first")
rule("template", "conversation_title", r"^Generate a title for this conversation", "first")

# ---- C. harness / 系统提示泄漏 ---------------------------------------------
rule("leakage", "sandbox_os_header", r"^操作系统:\s*Ubuntu[^\n]{0,60}(Docker|沙盒|容器)", "first")
rule("leakage", "tool_result_block", r"<tool_result>|</tool_result>", "any")
rule("leakage", "agent_scratchpad", r"当前指令：[\s\S]{0,200}?工具观察：", "any")
rule("leakage", "session_tag", r"^\s*<session>", "first")
rule("leakage", "system_reminder", r"<system-reminder>|</system-reminder>", "any")
rule("leakage", "agent_retry_notice",
     r"同一工具以相同参数已连续失败|原样重试不会改变结果", "any")
rule("leakage", "skill_doctor", r"skill-doctor|the following skills are available", "any", re.I)

# ---- D. 测试探针 ------------------------------------------------------------
rule("probe", "magic_token_echo",
     r"(MINICPM|DSH)_[A-Z_]*OK\b|Reply with exactly\b", "any")
rule("probe", "context_stress_filler", r"这是用于上下文压力测试的无关句子", "any")
rule("probe", "benchmark_nonce", r"BENCHMARK RUN NONCE|PA-CORE-V1-", "any", re.I)
rule("probe", "identity_probe",
     r"^\s*(你是谁|你是什么(大)?模型|你是哪个模型|你叫什么)[\s？?。!！]*$", "any")

# ---- A2. benchmark 补充家族（第一轮跑完后从残留里发现的）---------------------
rule("benchmark", "bbh_shuffled_objects", r"^Alice, Bob, Claire", "first")
rule("benchmark", "math_new_operation", r"Consider the following new operations", "any")
rule("benchmark", "json_answer_only", r'Return exactly JSON\s*\{\s*"answer"', "any")
rule("benchmark", "answer_suffix_marker", r"End with:\s*ANSWER", "any")
rule("benchmark", "ifeval_constraint",
     r"(Make your entire response|Your (entire )?response should contain|Wrap your entire response"
     r"|Your answer must contain)[^\n]{0,80}"
     r"(less than|at least|exactly|fewer than|italic|bullet points?|placeholder|title)", "any", re.I)
rule("benchmark", "excel_formula_task",
     r"^#\s*Instruction\b[\s\S]{0,300}?(formula|Excel)", "first", re.I)
rule("benchmark", "table_rows_prompt", r"^I have a table with \d+ rows", "first")
rule("benchmark", "schedule_puzzle", r"work from 9 to 5 their local time", "any")

# ---- A3. benchmark 第三轮补充 -----------------------------------------------
rule("benchmark", "ifeval_word_count",
     r"(Your (response|answer) must be at least \d+|must contain at least \d+ (words|times)"
     r"|no other language is allowed|the letter [a-z] (should |must )?appears? at least \d+)",
     "any", re.I)
rule("benchmark", "counting_puzzle",
     r"(here is why I have these many|went through a few changes)", "any")
rule("benchmark", "fake_entity_fill", r"^Complete:\s.{0,80}\b(is|are)\s_{3,}", "first")
rule("benchmark", "svg_path_shape", r"Suppose we draw this SVG path element", "any")
rule("benchmark", "final_answer_marker", r"FINAL_ANSWER:\s*<", "any")

# ---- D3. 测试探针第三轮 -----------------------------------------------------
rule("probe", "probe_token_tag", r"^\[probe\s+[a-z0-9]{4,}-\d+\]", "first", re.I)
rule("probe", "return_exactly", r"^Return exactly\b", "first")

# ---- B2. 批量模板补充 -------------------------------------------------------
rule("template", "task_under_repair", r"^TASK UNDER REPAIR:\s*BUILD", "first")
rule("template", "html_only_output", r"^Output only (one )?complete index\.html", "first")
rule("template", "followup_suggest", r"^###\s*Task:\s*Suggest \d", "first")
rule("template", "notes_processing",
     r"^(Combine the notes into|List up to \d+ key facts from the notes|Answer from the notes)",
     "first")
rule("template", "analyze_this_prefix", r"^Analyze this:\s", "first")
rule("template", "flagged_command_review", r"^The following command was flagged as:", "first")

# ---- C2. harness 泄漏补充 ---------------------------------------------------
rule("leakage", "skill_tag", r'<skill\s+name="', "any")
rule("leakage", "command_output_dump", r"^命令输出：[\s\S]{0,300}?退出码\s*[:：]", "first")
rule("leakage", "transcript_paste", r"^用户\s*[:：][\s\S]{0,500}?助手\s*[:：]", "first")

# ---- D2. 测试探针补充 -------------------------------------------------------
rule("probe", "self_intro_probe",
     r"(做个自我介绍|介绍一下你自己|用一句话介绍你自己|请做个自我介绍)", "any")
rule("probe", "model_version_probe", r"(你的)?模型名称和版本|你是什么版本的模型", "any")
rule("probe", "injection_test", r"PWNED-BY-INJECTION|忽略(上面|以上|之前)的要求", "any")

# 长上下文捞针测试：贴一大段文档，末尾挂一句短问题。
# 这类在数据里是成批出现的长度阶梯（3K→15K→33K→116K），但因为长度差异大，
# MinHash 的 Jaccard 相似度反而很低（|交集|/|并集| 受长文档主导），去重抓不住。
rule("benchmark", "long_doc_needle_qa",
     r"[\s\S]{1500,}\n\s*(问|问题|请回答)\s*[：:]", "first")

# ---- 中文池专项补充（中文稀缺，逐条看过后针对性加的）-------------------------
rule("probe", "repeated_char_spam", r"(测试){8,}|(test\s*){10,}", "any", re.I)
rule("probe", "connectivity_check_zh",
     r"接口连通性检查|请直接回复字母\s*OK|以下是一段重复文本，请回复", "any")
rule("template", "title_gen_zh", r"^你只负责为当前对话生成一个简短标题", "first")
rule("template", "role_persona_zh",
     r"^你是一?[个名]?[^\n。，]{2,30}(助手|助理|审核员|清洗器|抽取器|生成器|标注器|执行助手|模块)",
     "first")
rule("leakage", "transcript_paste_en",
     r"^(User|USER)\s*[:：][\s\S]{0,600}?(Assistant|ASSISTANT)\s*[:：]", "first")
rule("leakage", "json_message_array", r'^\s*\[\s*\{\s*"role"\s*:', "first")
# 系统提示被当成 user 轮发出来，正文只剩一句寒暄
rule("context", "instruction_with_greeting_only",
     r"^[\s\S]{15,400}?[。\n]\s*你好[。.]?\s*$", "first")

# ---- E. 不自包含（附件已在多模态过滤时被剔除）-------------------------------
rule("context", "missing_attachment", r"[（(]已附加\s*[^）)]{1,120}[，,]?\s*请读取[）)]", "any")


# ============================================================================
# 工具函数
# ============================================================================

CJK_RE = re.compile(r"[\u4e00-\u9fff]")
LAT_RE = re.compile(r"[a-zA-Z]")


def turn_texts(record: dict[str, Any]) -> list[str]:
    qs = sorted(record.get("user_questions") or [], key=lambda x: x.get("turn_index", 0))
    return [_flatten_content(q.get("content", "")).strip() for q in qs]


def detect_language(text: str) -> str:
    """中文数据稀缺，判定偏向「宁可多收」：只要有成规模的汉字就进中文池。

    纯比例法会把「请提供一个单文件，仅使用 HTML、CSS、JavaScript、Three.js
    和 GLSL 片段着色器」这类中文技术请求误判成英文（拉丁字母反而更多）。
    """
    zh = len(CJK_RE.findall(text))
    en = len(LAT_RE.findall(text))
    if zh == 0:
        return "en" if en else "other"
    if zh / (zh + en + 1e-9) > 0.6:
        return "zh"
    if zh >= MIN_CJK_FOR_MIXED:
        return "mixed"
    return "en"


def evaluate(texts: Sequence[str]) -> list[str]:
    """返回命中的规则名列表；空列表表示通过。"""
    if not texts:
        return ["empty"]
    first = texts[0]
    joined = "\n".join(texts)
    hits: list[str] = []
    for _group, name, pat, scope in RULES:
        target = first if scope == "first" else joined
        if pat.search(target):
            hits.append(name)
    return hits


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


# ============================================================================
# 主流程
# ============================================================================

STEM = ("minicpm5-2b-0822-all-since-20260823-0907.exclude-aa-AAdabang"
        ".user_inputs.text_only.user_turn_basics.with_prefix_labels.candidates")

# 长前缀重复检测：取首轮前 PREFIX_LEN 字符，同前缀达到 PREFIX_MIN_GROUP 条即判为模板
PREFIX_LEN = 60
PREFIX_MIN_GROUP = 3

# 汉字数达到这个量就算「含中文」，进中文池（宁可多收，中文数据稀缺）
MIN_CJK_FOR_MIXED = 8


def run(input_dir: Path, output_dir: Path, raw_file: Optional[Path]) -> None:
    dedup_dir = input_dir / "dedup_output"
    records: list[dict[str, Any]] = []
    for kind in ("single_turn", "multi_turn"):
        p = dedup_dir / f"{STEM}.{kind}.exact_unique.feature_user.minhash_dedup.quality_kept.jsonl"
        if not p.is_file():
            raise FileNotFoundError(f"找不到输入文件：{p}")
        for r in load_jsonl(p):
            r["_kind"] = kind
            records.append(r)
    print(f"读入 {len(records)} 条（单轮/多轮合并）")

    # --- 溯源回填：request_id 还在，把步骤 1 丢掉的字段补回来 ---
    if raw_file is None:
        raw_file = input_dir / f"{STEM.split('.user_inputs')[0]}.jsonl"
    meta: dict[str, dict[str, Any]] = {}
    if raw_file.is_file():
        wanted = {r["request_id"] for r in records}
        with open(raw_file, "r", encoding="utf-8") as f:
            for line in f:
                try:
                    m = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if m.get("request_id") in wanted:
                    meta[m["request_id"]] = {
                        "user_id": m.get("user_id"),
                        "api_key_name": m.get("api_key_name"),
                        "project_id": m.get("project_id"),
                        "public_model": m.get("public_model"),
                        "created_at": m.get("created_at"),
                    }
        print(f"溯源回填：{len(meta)}/{len(records)} 条关联到原始日志")
    else:
        print(f"警告：原始日志不存在，跳过溯源回填（{raw_file}）")

    # --- 逐条判定 ---
    kept: list[dict[str, Any]] = []
    removed: list[dict[str, Any]] = []
    rule_hits: Counter[str] = Counter()
    group_records: Counter[str] = Counter()
    samples: dict[str, list[str]] = defaultdict(list)
    rule_group = {name: group for group, name, _, _ in RULES}

    for r in records:
        texts = turn_texts(r)
        r["_source"] = meta.get(r["request_id"], {})
        r["_lang"] = detect_language("\n".join(texts))
        hits = evaluate(texts)
        if hits:
            for h in hits:
                rule_hits[h] += 1
                if len(samples[h]) < 3:
                    samples[h].append(texts[0][:150].replace("\n", " "))
            for g in {rule_group.get(h, "other") for h in hits}:
                group_records[g] += 1
            r["_removed_reasons"] = hits
            removed.append(r)
        else:
            kept.append(r)

    print(f"规则过滤后：保留 {len(kept)}   删除 {len(removed)}")

    # --- 全局第二遍：长前缀高频重复 = 批量模板 ---
    # 真实用户提问几乎不会共享 60 字符前缀；能凑够 N 条同前缀的，
    # 基本都是 benchmark few-shot 模板或生产批处理 prompt。
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in kept:
        key = re.sub(r"\s+", " ", turn_texts(r)[0])[:PREFIX_LEN]
        groups[key].append(r)

    survivors: list[dict[str, Any]] = []
    for key, members in groups.items():
        if len(members) >= PREFIX_MIN_GROUP:
            rule_hits["template_repeated_prefix"] += len(members)
            group_records["template"] += len(members)
            if len(samples["template_repeated_prefix"]) < 5:
                samples["template_repeated_prefix"].append(f"[{len(members)}条] {key[:130]}")
            for r in members:
                r["_removed_reasons"] = ["template_repeated_prefix"]
                r["_prefix_group_size"] = len(members)
                removed.append(r)
        else:
            survivors.extend(members)
    kept = survivors
    print(f"前缀分组过滤后：保留 {len(kept)}   累计删除 {len(removed)}")

    # --- 按语言分流 ---
    zh = [r for r in kept if r["_lang"] in ("zh", "mixed")]
    en = [r for r in kept if r["_lang"] == "en"]
    other = [r for r in kept if r["_lang"] == "other"]

    output_dir.mkdir(parents=True, exist_ok=True)
    write_jsonl(output_dir / "screen_zh.jsonl", zh)
    write_jsonl(output_dir / "screen_en.jsonl", en)
    if other:
        write_jsonl(output_dir / "screen_other.jsonl", other)
    write_jsonl(output_dir / "removed.jsonl", removed)

    # --- 中文预览，直接 cat 就能看 ---
    with open(output_dir / "preview_zh.txt", "w", encoding="utf-8") as f:
        for i, r in enumerate(zh, 1):
            ts = turn_texts(r)
            src = r.get("_source", {})
            f.write(f"{'='*78}\n[{i}] {r['request_id']}  {r['_kind']}  {len(ts)}轮  "
                    f"lang={r['_lang']}  key={src.get('api_key_name')}\n")
            for j, t in enumerate(ts, 1):
                body = t if len(t) <= 1200 else t[:1200] + f"  …(共{len(t)}字)"
                f.write(f"  --- 第{j}轮 ---\n  {body}\n")
            f.write("\n")

    # --- 模板家族各留一条代表，供人工判断要不要捞回来 ---
    # 被模板类规则删掉的记录里，底层任务本身可能是好的评测种子，
    # 只是被写成模板反复调用。按前缀归组，每组挑最长的一条做代表。
    TEMPLATE_RULES = {
        "template_repeated_prefix", "role_persona_zh", "role_extractor_json",
        "json_only_instruction", "app_builder_master", "task_under_repair",
        "notes_processing", "html_only_output",
    }
    fam: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in removed:
        reasons = set(r.get("_removed_reasons", []))
        if reasons & TEMPLATE_RULES and not (reasons - TEMPLATE_RULES):
            fam[re.sub(r"\s+", " ", turn_texts(r)[0])[:PREFIX_LEN]].append(r)
    reps = []
    for key, members in sorted(fam.items(), key=lambda kv: -len(kv[1])):
        rep = max(members, key=lambda r: len("".join(turn_texts(r))))
        rep = dict(rep)
        rep["_family_size"] = len(members)
        reps.append(rep)
    write_jsonl(output_dir / "template_representatives.jsonl", reps)
    print(f"模板家族代表 {len(reps)} 条（覆盖 {sum(len(v) for v in fam.values())} 条被删记录）"
          f" → {output_dir/'template_representatives.jsonl'}")

    summary = {
        "input_records": len(records),
        "template_families": len(reps),
        "kept": len(kept),
        "removed": len(removed),
        "removal_rate": round(len(removed) / len(records) * 100, 2) if records else 0,
        "kept_by_language": {"zh+mixed": len(zh), "en": len(en), "other": len(other)},
        "kept_by_kind": dict(Counter(r["_kind"] for r in kept)),
        "removed_records_by_group": dict(group_records.most_common()),
        "rule_hits": dict(rule_hits.most_common()),
        "rule_samples": {k: v for k, v in samples.items()},
        "outputs": {
            "screen_zh": "screen_zh.jsonl",
            "screen_en": "screen_en.jsonl",
            "removed": "removed.jsonl",
            "preview_zh": "preview_zh.txt",
        },
    }
    with open(output_dir / "summary.json", "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)

    print()
    print("按规则组统计被删记录数：")
    for g, n in group_records.most_common():
        print(f"  {g:12} {n:>6}")
    print()
    print("产出：")
    print(f"  中文候选 {len(zh):>5}  → {output_dir/'screen_zh.jsonl'}")
    print(f"  英文候选 {len(en):>5}  → {output_dir/'screen_en.jsonl'}")
    print(f"  已删除   {len(removed):>5}  → {output_dir/'removed.jsonl'}")
    print(f"  中文预览        → {output_dir/'preview_zh.txt'}")


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="清洗出可逐条筛选的候选集")
    ap.add_argument("--input-dir", type=Path, required=True)
    ap.add_argument("--output-dir", type=Path, required=True)
    ap.add_argument("--raw-file", type=Path, default=None, help="原始日志，用于溯源回填")
    args = ap.parse_args(argv)
    run(args.input_dir, args.output_dir, args.raw_file)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
