#!/usr/bin/env python3
"""Local single-user text extraction, deduplication and conservative screening.

See docs/single_turn_text_pipeline.md. No model calls or dependency downloads.
Passing rules is not a guarantee of semantic completeness.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

from extract_user_turn_basics import hash_value
from filter_single_turn_quality import filter_file
from minhash_dedup import MinHashCalculator, generate_ngrams, normalize_string
from quality_filter import CONNECTION_PROBE_PHRASES, _normalize_probe


VERSION = "single_turn_text.v1"
DEFAULT_INPUT = (Path(__file__).resolve().parents[1] / "data/12_minicpm2b_return_data" /
                 "minicpm5-2b-0822-all-since-20260823-0907.exclude-aa-AAdabang.user_inputs.text_only.jsonl")


def log(message):
    print(message, file=sys.stderr, flush=True)


def read_jsonl(path):
    with Path(path).open(encoding="utf-8") as handle:
        for line_number, line in enumerate(handle, 1):
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                raise ValueError(f"invalid JSON: {path}, line {line_number}") from None
            if not isinstance(row, dict):
                raise ValueError(f"expected object: {path}, line {line_number}")
            yield row


def write_jsonl(path, rows):
    with Path(path).open("w", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")


def write_json(path, obj):
    Path(path).write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def text_content(value):
    """Return text and whether all blocks were understood; keep originals too."""
    if isinstance(value, str):
        return value, True
    if isinstance(value, list):
        parts = [text_content(v) for v in value]
        return "\n".join(t for t, _ in parts), all(ok for _, ok in parts)
    if isinstance(value, dict):
        if value.get("type") not in (None, "text", "input_text", "output_text"):
            return "", False
        if "text" in value:
            return text_content(value["text"])
        if "content" in value:
            return text_content(value["content"])
    return "", False


def extract_candidate(row, source_line):
    req = row.get("request")
    if not isinstance(req, dict):
        return None, "invalid_request"
    messages = req.get("messages")
    if not isinstance(messages, list) or any(not isinstance(m, dict) for m in messages):
        return None, "invalid_messages"
    if sum(m.get("role") == "user" for m in messages) != 1:
        return None, "not_one_user"
    rid = row.get("request_id")
    if not isinstance(rid, str) or not rid:
        raise ValueError(f"missing request_id at source line {source_line}")
    projected = [{k: m[k] for k in ("role", "content", "name") if k in m}
                 for m in messages if m.get("role") in ("system", "developer", "user")]
    user = next(m for m in projected if m["role"] == "user")
    user_text, understood = text_content(user.get("content"))
    constraints = []
    for m in projected:
        part = dict(m)
        if part["role"] == "user":
            part["content"] = None
        else:
            understood = understood and text_content(m.get("content"))[1]
        constraints.append(part)
    response_format = req.get("response_format")
    flags = [] if understood else ["unsupported_content"]
    user_position = next(i for i, m in enumerate(messages) if m.get("role") == "user")
    if any(m.get("role") in ("assistant", "tool", "function") for m in messages[:user_position]):
        flags.append("history_before_user")
    if any(m.get("role") not in ("system", "developer", "user", "assistant", "tool", "function") for m in messages):
        flags.append("unknown_message_role")
    return {
        "schema_version": VERSION, "request_id": rid, "messages": projected,
        "user_questions": [{"turn_index": 1, "content": user.get("content")}],
        "user_turn_count": 1, "user_text": user_text, "response_format": response_format,
        "exact_hash": hash_value({"messages": projected, "response_format": response_format}),
        "constraint_hash": hash_value({"messages": constraints, "response_format": response_format}),
        "source": {"line": source_line,
                   "has_tools": bool(req.get("tools") or req.get("functions")),
                   "has_assistant_history": any(m.get("role") == "assistant" for m in messages),
                   "has_tool_history": any(m.get("role") in ("tool", "function") for m in messages)},
        "review_flags": flags,
    }, "selected"


def extract(input_path, output_path, limit):
    counts = Counter()
    digest = hashlib.sha256()
    seen = set()
    with input_path.open("rb") as source, output_path.open("w", encoding="utf-8") as target:
        for line_number, raw in enumerate(source, 1):
            digest.update(raw)
            if not raw.strip():
                continue
            try:
                row = json.loads(raw)
            except (ValueError, UnicodeDecodeError):
                raise ValueError(f"invalid JSON at source line {line_number}") from None
            if not isinstance(row, dict):
                raise ValueError(f"expected object at source line {line_number}")
            counts["read"] += 1
            candidate, reason = extract_candidate(row, line_number)
            counts[reason] += 1
            if candidate:
                if candidate["request_id"] in seen:
                    raise ValueError(f"duplicate request_id at source line {line_number}")
                seen.add(candidate["request_id"])
                target.write(json.dumps(candidate, ensure_ascii=False, separators=(",", ":")) + "\n")
                if limit is not None and counts["selected"] >= limit:
                    break
            if counts["read"] % 5000 == 0:
                log(f"提取: 已读 {counts['read']}, 单 user 候选 {counts['selected']}")
    return {**counts, "selected": counts["selected"], "scanned_bytes_sha256": digest.hexdigest()}


def number_tokens(text):
    return re.findall(r"[+-]?\d+(?:[.,]\d+)*", text)


def representative_groups(records, pairs):
    """Greedy stars: each removed member has a direct edge to the kept member."""
    neighbors = defaultdict(dict)
    for a, b, score in pairs:
        neighbors[a][b] = score
        neighbors[b][a] = score
    active = set(range(len(records)))
    groups = []
    for leader in sorted(active, key=lambda i: (-len(records[i]["user_text"]), i)):
        if leader not in active:
            continue
        members = [leader] + sorted(i for i in neighbors[leader] if i in active)
        active.difference_update(members)
        groups.append({"kept": records[leader]["request_id"],
                       "members": [records[i]["request_id"] for i in members],
                       "similarities": {records[i]["request_id"]: neighbors[leader][i] for i in members[1:]}})
    return groups


def near_dedup(records, output_dir, *, threshold, num_perm, seed, max_chars):
    calculator = MinHashCalculator(num_perm=num_perm, ngram_size=6, seed=seed)
    # The old pairwise signature scan is expensive without numpy. Use LSH for
    # candidate retrieval and true Jaccard for decisions; record this new method.
    buckets = defaultdict(list)
    normalized_groups = defaultdict(list)
    normalized, grams, pairs, review_pairs = [], [], [], []
    checks = skipped = 0
    for i, record in enumerate(records):
        text = normalize_string(record["user_text"], lowercase=False)
        normalized.append(text)
        grams.append(None)
        if not text or record["review_flags"]:
            continue
        if len(text) > max_chars:
            record["review_flags"].append("near_length_limit")
            skipped += 1
            continue
        key = (record["constraint_hash"], text)
        same = normalized_groups[key]
        if same:
            pairs.extend((j, i, 1.0) for j in same)
            same.append(i)
            continue
        grams[i] = set(generate_ngrams(text, 6))
        signature = calculator._compute_minhash(text)
        keys = [(record["constraint_hash"], b, tuple(signature[b:b + 8]))
                for b in range(0, num_perm, 8)]
        candidates = set(j for k in keys for j in buckets[k])
        for j in sorted(candidates):
            left, right = grams[j], grams[i]
            if min(len(left), len(right)) < threshold * max(len(left), len(right)):
                continue
            checks += 1
            intersection = len(left & right)
            score = intersection / (len(left) + len(right) - intersection)
            if score < threshold:
                continue
            members = normalized_groups[(record["constraint_hash"], normalized[j])]
            if number_tokens(text) != number_tokens(normalized[j]):
                record["review_flags"].append("near_numeric_difference")
                for k in members:
                    records[k]["review_flags"].append("near_numeric_difference")
                review_pairs.append({"left": records[j]["request_id"], "right": record["request_id"],
                                     "similarity": score, "reason": "near_numeric_difference"})
            else:
                pairs.extend((k, i, score) for k in members)
        for k in keys:
            buckets[k].append(i)
        same.append(i)
        if (i + 1) % 100 == 0:
            log(f"近似去重: {i + 1}/{len(records)}, 候选核对 {checks}, 重复边 {len(pairs)}")
    groups = representative_groups(records, pairs)
    kept = {g["kept"] for g in groups}
    mapping = [{"removed": rid, "kept": g["kept"], "stage": "near", "similarity": g["similarities"][rid]}
               for g in groups for rid in g["members"][1:]]
    removed_map = {m["removed"]: m for m in mapping}
    write_jsonl(output_dir / "near_unique.jsonl", (r for r in records if r["request_id"] in kept))
    write_jsonl(output_dir / "near_removed.jsonl", ({**r, "_dedup": removed_map[r["request_id"]]}
                for r in records if r["request_id"] not in kept))
    write_jsonl(output_dir / "near_groups.jsonl", groups)
    write_jsonl(output_dir / "near_review_pairs.jsonl", review_pairs)
    write_jsonl(output_dir / "near_screening_records.jsonl", records)
    return mapping, {"input": len(records), "kept": len(kept), "removed": len(mapping),
                     "candidate_checks": checks, "review_pairs": len(review_pairs), "length_skipped": skipped}


REVIEW_RULES = [
    ("possible_missing_material", r"附件|附图|如图|图片中|桌面上|工作目录|attached|attachment|screenshot|https?://|\b\S+\.(?:xlsx?|pdf|docx?|png|jpe?g|csv)\b"),
    ("possible_missing_context", r"根据上文|接着上面|上一个回答|刚才的|继续写|继续上次|as (?:above|before)|previous (?:answer|response)|\A\s*(?:继续|continue)[。.!！\s]*\Z"),
    ("possible_external_action", r"实时|最新|今天.*(?:天气|股价)|联网|搜索网页|浏览器|发送邮件|创建.*workspace|读取.*文件|运行.*(?:测试|命令)|current weather|send (?:an? )?email|browse the web"),
    ("agent_protocol", r"<tool_call|<tool_result|<system-reminder|skill-doctor|the following skills are available|you are (?:an? )?(?:AI )?coding agent|你是.*(?:编码|编程)\s*agent|Docker.*沙盒|同一工具以相同参数已连续失败"),
]


def screen_record(record):
    text = record["user_text"]
    flags = list(record.get("review_flags", []))
    if not text.strip():
        return ("review", flags) if flags else ("drop", ["empty_user_text"])
    has_constraints = any(m["role"] != "user" for m in record["messages"]) or bool(record["response_format"])
    if _normalize_probe(text) in CONNECTION_PROBE_PHRASES:
        if has_constraints or flags:
            flags.append("possible_connection_probe")
        else:
            return "drop", ["connection_test_probe"]
    if re.fullmatch(r"(?:测试\s*){8,}|(?:test\s*){10,}", text.strip(), flags=re.I):
        if has_constraints or flags:
            flags.append("possible_repeated_test_noise")
        else:
            return "drop", ["repeated_test_noise"]
    context = "\n".join(text_content(m.get("content"))[0] for m in record["messages"])
    for reason, pattern in REVIEW_RULES:
        if re.search(pattern, context, re.I):
            flags.append(reason)
    if record["source"]["has_tools"] and re.search(r"调用|工具|函数参数|function.call|tool.call", text, re.I):
        flags.append("possible_tool_schema_dependency")
    if re.search(r"^\s*(?:用户|user)\s*[:：].*(?:助手|assistant)\s*[:：]|^\s*\[\s*\{\s*\"role\"", text, re.I | re.S):
        flags.append("embedded_conversation")
    if len(text) > 50000:
        flags.append("long_text")
    return ("review", sorted(set(flags))) if flags else ("keep", ["rules_passed"])


def screen(run_dir, output_dir, decisions_path=None):
    records = list(read_jsonl(run_dir / "near_screening_records.jsonl"))
    by_id = {r["request_id"]: r for r in records}
    decisions = {}
    if decisions_path:
        for decision in read_jsonl(decisions_path):
            rid = decision.get("request_id")
            if rid not in by_id:
                raise ValueError("unknown request_id in decisions")
            if rid in decisions:
                raise ValueError("duplicate request_id in decisions")
            if decision.get("verdict") not in ("keep", "drop", "review") or not isinstance(decision.get("reason"), str) or not decision["reason"].strip():
                raise ValueError("each decision needs verdict=keep/drop/review and a nonempty reason")
            decisions[rid] = decision
    results = defaultdict(list)
    mapping = []
    for group in read_jsonl(run_dir / "near_groups.jsonl"):
        classified = []
        for rid in group["members"]:
            record = by_id[rid]
            if rid in decisions:
                verdict, reasons = decisions[rid]["verdict"], [decisions[rid]["reason"]]
                method = "review_decision"
            else:
                verdict, reasons = screen_record(record)
                method = "rules"
            classified.append(({**record, "screening": {"verdict": verdict, "reasons": reasons, "method": method}}, verdict))
        leader, verdict = classified[0]
        if verdict == "keep":
            results["kept"].append(leader)
            for row, state in classified[1:]:
                if row["request_id"] in decisions or state != "keep":
                    results[{"keep": "kept", "drop": "dropped", "review": "review"}[state]].append(row)
                else:
                    mapping.append({"removed": row["request_id"], "kept": leader["request_id"], "stage": "screen_near"})
        else:
            # Failed representatives must not discard other useful members.
            # Those members may not be similar to each other; keep them separately.
            for row, state in classified:
                results[{"keep": "kept", "drop": "dropped", "review": "review"}[state]].append(row)
    for kind in ("kept", "dropped", "review"):
        write_jsonl(output_dir / f"final.{kind}.jsonl", results[kind])
    write_jsonl(output_dir / "final.dedup_mapping.jsonl", mapping)
    summary = {"input": len(records), **{kind: len(results[kind]) for kind in ("kept", "dropped", "review")},
               "dedup_suppressed": len(mapping), "manual_decisions": len(decisions),
               "method": "conservative_rules_with_optional_review_decisions", "semantic_review_complete": False,
               "reasons": dict(Counter(reason for rows in results.values() for row in rows for reason in row["screening"]["reasons"]))}
    assert sum(summary[k] for k in ("kept", "dropped", "review", "dedup_suppressed")) == len(records)
    write_json(output_dir / "screening.summary.json", summary)
    return summary


def run(args):
    if not args.input.is_file():
        raise ValueError("input file does not exist")
    args.output_dir.mkdir(parents=True, exist_ok=False)
    config = {"threshold": args.threshold, "ngram_size": 6, "num_perm": args.num_perm,
              "seed": args.seed, "max_near_chars": args.max_near_chars,
              "lowercase": False, "remove_punctuation": False,
              "candidate_method": "minhash_lsh_8_rows_per_band", "verify": "exact_ngram_jaccard",
              "constraint_grouped": True, "keep_strategy": "longest_direct_representative"}
    summary = {"schema_version": VERSION, "status": "running", "input": str(args.input.resolve()),
               "created_at": datetime.now(timezone.utc).isoformat(), "sample_run": args.limit is not None,
               "limit": args.limit, "config": config}
    write_json(args.output_dir / "summary.json", summary)
    log("1/4 提取只有一条 user 的请求")
    summary["extraction"] = extract(args.input, args.output_dir / "candidates.jsonl", args.limit)
    write_json(args.output_dir / "summary.json", summary)
    log(f"2/4 精确去重: {summary['extraction']['selected']} 条候选")
    stats = filter_file(args.output_dir / "candidates.jsonl", args.output_dir / "exact_unique.jsonl",
                        source_role=None, key_field="exact_hash", removed_output=args.output_dir / "exact_removed.jsonl",
                        progress_every=0)
    summary["exact"] = dict(stats)
    write_json(args.output_dir / "summary.json", summary)
    exact_mapping = [{"removed": r["request_id"], "kept": r["_dedup"]["kept"], "stage": "exact"}
                     for r in read_jsonl(args.output_dir / "exact_removed.jsonl")]
    log(f"3/4 近似去重: {stats['exact_unique']} 条；分桶检索并核对真实 Jaccard")
    near_mapping, summary["near"] = near_dedup(list(read_jsonl(args.output_dir / "exact_unique.jsonl")),
                                              args.output_dir, threshold=args.threshold, num_perm=args.num_perm,
                                              seed=args.seed, max_chars=args.max_near_chars)
    write_jsonl(args.output_dir / "dedup_mapping.jsonl", exact_mapping + near_mapping)
    write_json(args.output_dir / "summary.json", summary)
    log("4/4 内容规则筛选；不确定的内容送入 review")
    summary["screening"] = screen(args.output_dir, args.output_dir)
    assert summary["extraction"]["selected"] == stats["exact_unique"] + stats["exact_duplicates_dropped"]
    assert summary["near"]["input"] == summary["near"]["kept"] + summary["near"]["removed"]
    summary["status"] = "complete"
    write_json(args.output_dir / "summary.json", summary)
    log(f"已完成规则流水线: kept={summary['screening']['kept']}, review={summary['screening']['review']}, dropped={summary['screening']['dropped']}")


def positive_int(value):
    number = int(value)
    if number <= 0:
        raise argparse.ArgumentTypeError("must be positive")
    return number


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    runner = commands.add_parser("run", help="extract, exact/near dedup, and rule screen")
    runner.add_argument("--input", type=Path, default=DEFAULT_INPUT)
    runner.add_argument("--output-dir", type=Path, required=True, help="new directory; refuses to overwrite")
    runner.add_argument("--limit", type=positive_int, help="first N selected candidates, for a smoke run")
    runner.add_argument("--threshold", type=float, default=0.90)
    runner.add_argument("--num-perm", type=positive_int, default=512)
    runner.add_argument("--seed", type=int, default=42)
    runner.add_argument("--max-near-chars", type=positive_int, default=50000)
    screener = commands.add_parser("screen", help="re-screen a completed run with optional review decisions")
    screener.add_argument("--run-dir", type=Path, required=True)
    screener.add_argument("--output-dir", type=Path, required=True, help="new directory")
    screener.add_argument("--decisions", type=Path, help="JSONL: request_id, verdict=keep/drop/review, reason")
    args = parser.parse_args(argv)
    try:
        if args.command == "run":
            if not 0 < args.threshold <= 1 or args.num_perm % 8:
                raise ValueError("threshold must be in (0,1]; num-perm must be a multiple of 8")
            run(args)
        else:
            summary = json.loads((args.run_dir / "summary.json").read_text(encoding="utf-8"))
            if summary.get("status") != "complete":
                raise ValueError("run is incomplete")
            args.output_dir.mkdir(parents=True, exist_ok=False)
            result = screen(args.run_dir, args.output_dir, args.decisions)
            log(f"筛选完成: kept={result['kept']}, review={result['review']}, dropped={result['dropped']}")
    except (OSError, ValueError) as exc:
        log(f"错误: {exc}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
