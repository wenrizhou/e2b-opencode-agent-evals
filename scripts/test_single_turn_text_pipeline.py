from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


SCRIPT = Path(__file__).with_name("single_turn_text_pipeline.py")


def request(rid, text, *, system=None, developer=None, history=None, **options):
    messages = []
    if system is not None:
        messages.append({"role": "system", "content": system})
    if developer is not None:
        messages.append({"role": "developer", "content": developer})
    messages.append({"role": "user", "content": text})
    messages.extend(history or [])
    return {"request_id": rid, "request": {"messages": messages, **options}}


class PipelineTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.source = self.root / "source.jsonl"
        self.output = self.root / "run"

    def cli(self, *args):
        result = subprocess.run(
            [sys.executable, str(SCRIPT), *map(str, args)],
            text=True, capture_output=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def run_rows(self, rows, *args):
        self.source.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))
        self.cli("run", "--input", self.source, "--output-dir", self.output, *args)

    def rows(self, name, directory=None):
        return [json.loads(s) for s in ((directory or self.output) / name).read_text().splitlines()]

    def ids(self, name):
        return [r["request_id"] for r in self.rows(name)]

    def test_history_and_tools_do_not_exclude_single_user(self):
        self.run_rows([
            request("agent", "写一个 Python 快速排序函数。", history=[
                {"role": "assistant", "content": "ignored"},
                {"role": "tool", "content": "ignored", "tool_call_id": "a"},
            ], tools=[{"type": "function", "function": {"name": "exec"}}]),
            request("plain", "写一个 Python 快速排序函数。"),
            request("multi", "解释排序", history=[{"role": "user", "content": "继续"}]),
        ])
        self.assertEqual(self.ids("candidates.jsonl"), ["agent", "plain"])
        self.assertEqual(self.ids("exact_unique.jsonl"), ["agent"])
        self.assertEqual(self.ids("final.kept.jsonl"), ["agent"])
        self.assertEqual(self.rows("candidates.jsonl")[0]["messages"], [
            {"role": "user", "content": "写一个 Python 快速排序函数。"}
        ])
        mapping = self.rows("dedup_mapping.jsonl")
        self.assertEqual([(r["removed"], r["kept"]) for r in mapping], [("plain", "agent")])

    def test_constraints_and_response_format_keep_different_tasks(self):
        self.run_rows([
            request("a", "介绍北京", system="用中文回答"),
            request("b", "介绍北京", system="用英文回答"),
            request("c", "介绍北京", developer="用英文回答"),
            request("d", "介绍北京", response_format={"type": "json_object"}),
            request("e", "介绍北京"),
        ])
        self.assertEqual(self.ids("near_unique.jsonl"), ["a", "b", "c", "d", "e"])

    def test_near_whitespace_duplicate_preserves_original(self):
        self.run_rows([
            request("a", "Explain how sorting works and give a Python example."),
            request("b", "Explain  how sorting works and give a Python example."),
        ])
        self.assertEqual(len(self.rows("exact_unique.jsonl")), 2)
        self.assertEqual(self.ids("near_unique.jsonl"), ["b"])
        self.assertIn("Explain  how", self.rows("near_unique.jsonl")[0]["messages"][0]["content"])

    def test_similar_templates_with_different_numbers_are_sent_to_review(self):
        common = ("请根据以下完整材料独立作答，并用文字解释解题过程以及每个计算步骤。"
                  "学校正在制定春季学期的图书采购计划，需要在既定预算内兼顾不同年龄学生的阅读需求。"
                  "教师希望增加历史故事和自然科学读物，家长代表建议补充适合亲子共读的绘本。"
                  "管理员还需要为借阅频率较高的经典作品购买替换本，并整理最终清单交给财务审核。"
                  "请使用清晰的中文说明计算方法，保留必要的中间结果，不要假设材料之外的额外支出。")
        self.run_rows([request("a", common + "求 100 加 200 的结果。"),
                       request("b", common + "求 100 加 300 的结果。")])
        self.assertEqual(len(self.rows("near_unique.jsonl")), 2)
        self.assertEqual(set(self.ids("final.review.jsonl")), {"a", "b"})
        self.assertEqual(len(self.rows("near_review_pairs.jsonl")), 1)

    def test_valid_short_questions_json_and_inline_transcripts_survive(self):
        self.run_rows([
            request("short", "法国的首都是哪里？"),
            request("json", "把日期 2026/9/29 转为 JSON，只输出 JSON。"),
            request("quote", "总结以下对话：用户：你好。助手：你好，请问有什么需要帮助？"),
            request("attachment", "请分析附件中的销售表.xlsx。"),
            request("followup", "根据上文继续写。"),
            request("probe", "只回复：连接成功"),
            request("empty", ""),
        ])
        self.assertEqual(set(self.ids("final.kept.jsonl")), {"short", "json", "quote"})
        self.assertEqual(set(self.ids("final.review.jsonl")), {"attachment", "followup"})
        self.assertEqual(set(self.ids("final.dropped.jsonl")), {"probe", "empty"})

    def test_decisions_can_recover_another_member_after_representative_is_dropped(self):
        self.run_rows([request("a", "Explain how sorting works."),
                       request("b", "Explain  how sorting works.")])
        decisions = self.root / "decisions.jsonl"
        decisions.write_text(json.dumps({"request_id": "b", "verdict": "drop", "reason": "人工示例判定"}) + "\n")
        revised = self.root / "reviewed"
        self.cli("screen", "--run-dir", self.output, "--output-dir", revised, "--decisions", decisions)
        self.assertEqual([r["request_id"] for r in self.rows("final.kept.jsonl", revised)], ["a"])
        self.assertEqual([r["request_id"] for r in self.rows("final.dropped.jsonl", revised)], ["b"])
        self.assertEqual(self.ids("near_unique.jsonl"), ["b"])

    def test_refuses_existing_output_and_unknown_decision_ids(self):
        self.run_rows([request("a", "你好")])
        before = (self.output / "summary.json").read_bytes()
        result = subprocess.run([sys.executable, str(SCRIPT), "run", "--input", str(self.source),
                                 "--output-dir", str(self.output)], capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual((self.output / "summary.json").read_bytes(), before)
        decisions = self.root / "decisions.jsonl"
        decisions.write_text('{"request_id":"missing","verdict":"keep","reason":"checked"}\n')
        result = subprocess.run([sys.executable, str(SCRIPT), "screen", "--run-dir", str(self.output),
                                 "--output-dir", str(self.root / "bad"), "--decisions", str(decisions)],
                                capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("unknown", result.stderr)

    def test_direct_representative_does_not_remove_transitive_neighbor(self):
        from single_turn_text_pipeline import representative_groups
        records = [
            {"request_id": "a", "user_text": "longest"},
            {"request_id": "b", "user_text": "middle"},
            {"request_id": "c", "user_text": "short"},
        ]
        groups = representative_groups(records, [(0, 1, 0.95), (1, 2, 0.95)])
        self.assertEqual([g["members"] for g in groups], [["a", "b"], ["c"]])

    def test_unknown_content_is_reviewed_without_silently_losing_original(self):
        content = [{"type": "text", "text": "解释图片"}, {"type": "unknown", "payload": "material"}]
        self.run_rows([request("unknown", content)])
        self.assertEqual(self.ids("final.review.jsonl"), ["unknown"])
        self.assertEqual(self.rows("final.review.jsonl")[0]["messages"][0]["content"], content)

    def test_real_near_duplicate_is_merged_but_case_sensitive_code_is_not(self):
        common = "Please describe how merge sort divides the input array recursively and combines sorted halves into a final result, including time complexity and memory usage"
        self.run_rows([request("a", common + "."), request("b", common + "!"),
                       request("upper", "Return Foo"), request("lower", "Return foo")])
        self.assertEqual(self.ids("near_unique.jsonl"), ["a", "upper", "lower"])

    def test_probe_text_under_translation_instructions_is_not_hard_dropped(self):
        self.run_rows([request("translate", "ping", system="把用户输入翻译成中文。")])
        self.assertEqual(self.ids("final.dropped.jsonl"), [])
        self.assertEqual(self.ids("final.review.jsonl"), ["translate"])

    def test_history_before_the_user_is_flagged_for_context_review(self):
        row = request("dependent", "What is his name?")
        row["request"]["messages"].insert(0, {"role": "assistant", "content": "Let us discuss this author."})
        self.run_rows([row])
        self.assertEqual(self.ids("final.review.jsonl"), ["dependent"])

    def test_sample_limit_is_reported_and_does_not_count_multiuser_rows(self):
        self.run_rows([
            request("multi", "a", history=[{"role": "user", "content": "b"}]),
            request("first", "Hello"), request("second", "Goodbye"),
        ], "--limit", "1")
        self.assertEqual(self.ids("candidates.jsonl"), ["first"])
        summary = json.loads((self.output / "summary.json").read_text())
        self.assertTrue(summary["sample_run"])
        self.assertEqual(summary["extraction"]["selected"], 1)


if __name__ == "__main__":
    unittest.main()
