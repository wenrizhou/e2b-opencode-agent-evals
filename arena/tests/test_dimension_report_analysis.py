"""Dimension evidence, exact cache reuse, and safe failed attempts."""

import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from category_report_writer import writer_config
import dimension_report_analysis as analysis


class DimensionAnalysisTests(unittest.TestCase):
    def setUp(self):
        self.cfg = writer_config('claude-opus-5-5', 'https://example.test/v1/messages', 'TEST_API_KEY')

    def data(self):
        def row(model, *, empty=False):
            return dict(model=model, outcomes=[0 if empty else 1, 0, 0, 0],
                        total=0 if empty else 1, winrate=None if empty else 1,
                        decisive_winrate=None if empty else 1, rank_half=None if empty else 1,
                        rank_decisive=None if empty else 1, task_count=0 if empty else 1,
                        task_ids=[] if empty else ['001'], opponents=[] if empty else ['Other'],
                        source_counts=dict(judge=0 if empty else 1), battle_uids=[])
        return dict(focus_model='New', dimensions=dict(version='confirmed_r3', dimensions=[dict(
            code='NO01', scenario_domain='办公与知识工作', task_direction='软件开发',
            task_ids=['001'], task_count=1,
            rows=dict(all=[row('New'), row('Other')], judge=[row('New', empty=True), row('Other')]))]))

    def answer(self, data):
        evidence = analysis.dimension_evidence(data)
        return dict(text='目标模型在软件开发维度本次排除平局胜率为 100.0%，但仅覆盖一道题，不能推断稳定能力。',
                    evidence=[dict(id='dimension:NO01', quote='排除平局名次=1；排除平局胜率=100.0%')])

    def test_evidence_has_every_model_scope_and_correct_na_sample_limits(self):
        evidence = analysis.dimension_evidence(self.data())
        self.assertIn('1—2 道题', evidence[0]['text'])
        self.assertIn('每场对战等权', evidence[0]['text'])
        text = evidence[1]['text']
        self.assertEqual(text.count('模型=New'), 2)
        self.assertEqual(text.count('模型=Other'), 2)
        self.assertIn('排除平局名次=NA；排除平局胜率=NA', text)
        self.assertIn('题目覆盖=0/1；对手数=0', text)
        self.assertIn('范围=all（模型裁判与程序分流）', text)
        short_quotes = text.splitlines()[:3]
        self.assertEqual(short_quotes, [
            'NO01 软件开发：目标模型排除平局胜率100.0%，名次1。',
            'NO01 软件开发：共1道题，目标模型覆盖1题，参与1场，对手1个。',
            'NO01 软件开发：仅模型裁判范围下，目标模型排除平局胜率NA，名次NA。'])
        self.assertTrue(all(len(quote) <= 100 for quote in short_quotes))
        for candidate in analysis.dimension_quote_candidates(evidence):
            self.assertIn(candidate['quote'], next(item['text'] for item in evidence if item['id'] == candidate['id']))

    def test_online_then_offline_reuses_without_credentials_or_calls(self):
        calls = []
        def judge(prompt):
            calls.append(prompt)
            self.assertIn('# 模型评测报告：二级任务维度解读', prompt)
            return dict(content=json.dumps(self.answer(self.data())), usage=dict(input_tokens=5))
        with tempfile.TemporaryDirectory() as root:
            initial = self.data()
            self.assertTrue(analysis.write_dimension_analysis(initial, root, self.cfg, run=True, judge=judge))
            self.assertEqual(initial['dimension_analysis']['new_analysis_jobs'], 1)
            with patch.object(analysis, 'credentials', side_effect=AssertionError('offline credentials')):
                resumed = self.data()
                self.assertTrue(analysis.write_dimension_analysis(resumed, root, self.cfg))
                self.assertTrue(analysis.write_dimension_analysis(self.data(), root, self.cfg, run=True))
            self.assertEqual(resumed['dimension_analysis']['new_analysis_jobs'], 0)
            self.assertEqual(len(calls), 1)
            rows = [json.loads(line) for line in (Path(root) / 'analyses.jsonl').read_text().splitlines()]
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]['status'], 'ok')

    def test_changed_evidence_prompt_and_writer_cannot_reuse_results(self):
        with tempfile.TemporaryDirectory() as root:
            analysis.write_dimension_analysis(self.data(), root, self.cfg, run=True,
                judge=lambda prompt: dict(content=json.dumps(self.answer(self.data()))))
            changed = self.data()
            changed['dimensions']['dimensions'][0]['rows']['all'][0]['total'] = 2
            self.assertFalse(analysis.write_dimension_analysis(changed, root, self.cfg))
            self.assertEqual(changed['dimension_analysis']['new_analysis_jobs'], 0)
            for key, value in [('model', 'OtherWriter'), ('max_tokens', 4000),
                               ('endpoint', 'https://other.test/v1/messages')]:
                with self.assertRaisesRegex(ValueError, 'settings changed'):
                    analysis.write_dimension_analysis(self.data(), root, dict(self.cfg, **{key: value}))

    def test_prompt_change_does_not_reuse_cache(self):
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as prompts:
            prompt_path = Path(prompts) / 'prompt.md'
            prompt_path.write_text('原始中文规则', encoding='utf-8')
            with patch.object(analysis, 'PROMPT', prompt_path):
                analysis.write_dimension_analysis(self.data(), root, self.cfg, run=True,
                    judge=lambda prompt: dict(content=json.dumps(self.answer(self.data()))))
                prompt_path.write_text('更新中文规则', encoding='utf-8')
                changed = self.data()
                self.assertFalse(analysis.write_dimension_analysis(changed, root, self.cfg))

    def test_nonverbatim_quote_retries_then_succeeds_and_preserves_attempts(self):
        wrong = self.answer(self.data())
        wrong['evidence'][0]['quote'] = '虚构引用'
        calls = []
        def judge(prompt):
            calls.append(prompt)
            return dict(content=json.dumps(wrong if len(calls) == 1 else self.answer(self.data())))
        with tempfile.TemporaryDirectory() as root:
            data = self.data()
            self.assertTrue(analysis.write_dimension_analysis(data, root, self.cfg, run=True, judge=judge))
            self.assertIn('校验反馈', calls[1])
            self.assertIn('候选全部来自证据原文', calls[1])
            self.assertIn('NO01 软件开发：目标模型排除平局胜率100.0%，名次1。', calls[1])
            self.assertEqual(data['dimension_analysis']['new_analysis_jobs'], 2)
            rows = [json.loads(line) for line in (Path(root) / 'analyses.jsonl').read_text().splitlines()]
            self.assertEqual([row['status'] for row in rows], ['error', 'ok'])
            self.assertNotIn('虚构引用', json.dumps(rows[0], ensure_ascii=False))

    def test_failures_preserve_only_fixed_errors_and_never_publish_partial_text(self):
        def judge(prompt):
            raise ValueError('secret-service-body https://credential.example/?key=secret')
        with tempfile.TemporaryDirectory() as root:
            data = self.data()
            self.assertFalse(analysis.write_dimension_analysis(data, root, self.cfg, run=True, judge=judge))
            self.assertEqual(data['dimension_analysis']['status'], 'pending')
            self.assertEqual(data['dimension_analysis']['text'], '')
            text = (Path(root) / 'analyses.jsonl').read_text()
            self.assertNotIn('secret', text)
            self.assertNotIn('https://', text)
            self.assertEqual(len(text.splitlines()), 2)

    def test_schema_requires_literal_dimension_reference(self):
        evidence = analysis.dimension_evidence(self.data())
        for answer in [dict(text='', evidence=[]), dict(text='文字', evidence=[]),
                       dict(text='文字', evidence=[dict(id='dimension:NO01', quote='不存在')]),
                       dict(text='文字', evidence=[dict(id='dimension_rules', quote='每场对战等权')])]:
            with self.assertRaises(ValueError):
                analysis.validate_dimension_analysis(answer, evidence)


if __name__ == '__main__':
    unittest.main()
