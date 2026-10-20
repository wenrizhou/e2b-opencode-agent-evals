"""Messages transport, fixed evidence, and resumable report interpretation."""

import copy
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import category_report_writer as writer
from export_category_report import analysis_job
import track_report_analysis as tracks


class CategoryWriterTests(unittest.TestCase):
    def setUp(self):
        self.cfg = writer.writer_config('claude-opus-5-5', 'https://example.test/v1/messages', 'TEST_REPORT_API_KEY')
        self.evidence = [dict(id='focus:turn:1:assistant', text='已交付文件。'),
                         dict(id='opponent:turn:1:assistant', text='未交付文件。')]
        self.job = analysis_job('case-one', 'case', self.evidence, {}, 180000)
        self.answer = dict(title='交付差异', boundary='未检查文件正文。', claims=[
            dict(text='模型报告已交付。', evidence=[dict(id=self.evidence[0]['id'], quote='已交付文件。')]),
            dict(text='对手未交付。', evidence=[dict(id=self.evidence[1]['id'], quote='未交付文件。')])])

    def response(self, **changes):
        payload = dict(type='message', stop_reason='end_turn',
                       content=[dict(type='thinking', thinking='not public'), dict(type='text', text='{"ok":true}')],
                       usage=dict(input_tokens=12, output_tokens=7))
        payload.update(changes)
        return io.BytesIO(json.dumps(payload).encode())

    def track_data(self):
        dimensions = []
        # The first group has an extreme one-task result and four broader tracks.
        for code, wins, losses, tasks in [('A', 1, 0, 1), ('B', 12, 8, 8),
                                         ('C', 8, 2, 6), ('D', 7, 3, 5),
                                         ('E', 6, 4, 4), ('W', 4, 6, 4),
                                         ('T', 5, 5, 3), ('N', 0, 0, 0)]:
            total = wins + losses
            row = dict(model='New', outcomes=[wins, losses, 0, 0], total=total,
                       task_count=tasks, opponents=['Other'] if total else [],
                       rank_decisive=1 if total else None,
                       source_counts=dict(judge=max(0, total - 1), failure_routing=int(total > 0)))
            dimensions.append(dict(code=code, task_direction='方向' + code,
                                   scenario_domain='生活', task_count=max(1, tasks),
                                   task_ids=[f'{code}-{i}' for i in range(max(1, tasks))],
                                   rows=dict(all=[row], judge=[dict(row, outcomes=[0, 0, 0, 0])])))
        return dict(focus_model='New', cases=[dict(id='case-one', sides=[dict(), dict()])],
                    dimensions=dict(version='r3', dimensions=dimensions),
                    editorial={key: '统计结果。' for key in ('ranking', 'opponents', 'behavior', 'reasons', 'wins')})

    def track_answer(self, data):
        job = tracks.track_analysis_job(data)
        return dict(text='优势与待提升均结合题目覆盖，只有一两题时仅描述本次观察。', evidence=[
            dict(id=key, quote=next(item['text'].splitlines()[0]
                                   for item in job['evidence'] if item['id'] == key))
            for key in ('dimension:B', 'dimension:W')])

    def test_messages_request_uses_anthropic_headers_and_only_text_response(self):
        with patch.object(writer.urllib.request, 'urlopen', return_value=self.response()) as send:
            result = writer.call_messages('中文证据', cfg=self.cfg, api_key='dummy-local-secret')
        request = send.call_args.args[0]
        self.assertEqual(request.full_url, self.cfg['endpoint'])
        self.assertEqual(request.get_header('X-api-key'), 'dummy-local-secret')
        self.assertEqual(request.get_header('Anthropic-version'), '2023-06-01')
        body = json.loads(request.data)
        self.assertEqual(body['model'], 'claude-opus-5-5')
        self.assertEqual(body['max_tokens'], 8192)
        self.assertEqual(body['messages'], [dict(role='user', content='中文证据')])
        self.assertEqual(result, dict(content='{"ok":true}', usage=dict(input_tokens=12, output_tokens=7)))

    def test_http_error_hides_body_and_does_not_retry_authentication(self):
        error = HTTPError(self.cfg['endpoint'], 401, 'dummy-local-secret', {}, io.BytesIO(b'dummy-local-secret'))
        with patch.object(writer.urllib.request, 'urlopen', side_effect=error) as send:
            with self.assertRaisesRegex(ValueError, '^report HTTP status 401$'):
                writer.call_messages('prompt', cfg=self.cfg, api_key='dummy-local-secret')
        self.assertEqual(send.call_count, 1)

    def test_transient_failure_retries_and_truncated_content_is_rejected(self):
        error = HTTPError(self.cfg['endpoint'], 429, 'busy', {}, io.BytesIO())
        with patch.object(writer.urllib.request, 'urlopen', side_effect=[error, self.response()]) as send, \
                patch.object(writer.time, 'sleep'):
            writer.call_messages('prompt', cfg=self.cfg, api_key='dummy-local-secret')
        self.assertEqual(send.call_count, 2)
        with patch.object(writer.urllib.request, 'urlopen', return_value=self.response(stop_reason='max_tokens')):
            with self.assertRaisesRegex(ValueError, 'reached max_tokens'):
                writer.call_messages('prompt', cfg=self.cfg, api_key='dummy-local-secret')

    def test_cases_then_chinese_synthesis_and_offline_cache_reuse(self):
        def data():
            return dict(focus_model='New', cases=[dict(id='case-one', sides=[dict(), dict()])],
                        editorial={key: '统计结果。' for key in ('ranking', 'opponents', 'behavior', 'reasons', 'wins')})
        calls = []
        def judge(prompt):
            calls.append(prompt)
            if '# 模型评测报告：案例分析' in prompt:
                answer = self.answer
            else:
                self.assertIn('# 模型评测报告：综合分析', prompt)
                claim = dict(text='有证据支持的解读。', evidence=[dict(id='ranking', quote='排名证据。')])
                answer = dict(sections={key: claim for key in data()['editorial']},
                              conclusions=[dict(title='结论', source='ranking', **claim)] * 2)
            return dict(content=json.dumps(answer))
        with tempfile.TemporaryDirectory() as root, patch.object(writer, 'summary_evidence',
                return_value=[dict(id='ranking', text='排名证据。')]):
            initial = data()
            self.assertTrue(writer.write_category_analysis(initial, [self.job], root, self.cfg,
                            analysis_job, run=True, judge=judge))
            self.assertEqual(initial['analysis_generation']['new_analysis_jobs'], 2)
            self.assertEqual(len(initial['cases'][0]['analysis_evidence']), 2)
            with patch.object(writer, 'credentials', side_effect=AssertionError('loaded credentials')):
                offline = data()
                self.assertTrue(writer.write_category_analysis(offline, [self.job], root, self.cfg, analysis_job))
            self.assertEqual(offline['analysis_generation']['new_analysis_jobs'], 0)
            self.assertEqual(len(calls), 2)
            with self.assertRaisesRegex(ValueError, 'settings changed'):
                writer.write_category_analysis(data(), [self.job], root, dict(self.cfg, endpoint='https://other.test/v1/messages'), analysis_job)

    def test_invalid_quotes_retry_in_chinese_and_block_synthesis_if_still_invalid(self):
        wrong = copy.deepcopy(self.answer)
        wrong['claims'][0]['evidence'][0]['quote'] = '不存在的引用'
        calls = []
        def judge(prompt):
            calls.append(prompt)
            return dict(content=json.dumps(wrong))
        with tempfile.TemporaryDirectory() as root, patch.object(writer, 'summary_evidence',
                side_effect=AssertionError('summary before valid cases')):
            data = dict(focus_model='New', cases=[dict(id='case-one', sides=[])])
            self.assertFalse(writer.write_category_analysis(data, [self.job], root, self.cfg,
                             analysis_job, run=True, judge=judge))
            self.assertEqual(data['analysis_generation']['case_results'], 0)
            self.assertIn('引用校验反馈', calls[1])
            self.assertNotIn('Validation feedback', calls[1])

    def test_track_evidence_uses_all_and_prioritizes_task_coverage(self):
        data = self.track_data()
        context = tracks.track_context(data)
        self.assertEqual([item['code'] for item in context['groups']['strengths']],
                         ['B', 'C', 'D', 'E', 'A'])
        self.assertEqual([item['code'] for item in context['groups']['weaknesses']], ['W', 'T'])
        self.assertEqual([item['code'] for item in context['groups']['unavailable']], ['N'])
        evidence = tracks.track_evidence(data)
        self.assertIn('目标模型排除平局胜率60.0%', evidence[3]['text'])
        self.assertIn('超时失败分流1场', evidence[3]['text'])
        self.assertNotIn('仅模型裁判', evidence[3]['text'])
        job = tracks.track_analysis_job(data)
        self.assertEqual(job['kind'], 'track')
        self.assertIn('各选2—3个', job['prompt'])
        self.assertEqual(tracks.validate_track_analysis(self.track_answer(data), job)['text'],
                         self.track_answer(data)['text'])
        wrong = self.track_answer(data)
        wrong['evidence'] = wrong['evidence'][:1]
        with self.assertRaisesRegex(ValueError, 'each available ability group'):
            tracks.validate_track_analysis(wrong, job)
        wrong = self.track_answer(data)
        wrong['evidence'][0]['quote'] = '不在原文'
        with self.assertRaisesRegex(ValueError, 'not verbatim'):
            tracks.validate_track_analysis(wrong, job)
        with self.assertRaisesRegex(ValueError, 'no silent truncation'):
            tracks.track_analysis_job(data, max_chars=10)

    def test_all_na_track_analysis_accepts_rules_and_overview(self):
        data = self.track_data()
        data['dimensions']['dimensions'] = [data['dimensions']['dimensions'][-1]]
        job = tracks.track_analysis_job(data)
        evidence = next(item for item in job['evidence'] if item['id'] == 'track_overview')
        answer = dict(text='没有有效胜负，不能判断优势或短板。',
                      evidence=[dict(id=evidence['id'], quote=evidence['text'].splitlines()[1])])
        self.assertEqual(tracks.validate_track_analysis(answer, job), answer)

    def test_track_stage_after_cases_before_synthesis_and_separate_offline_cache(self):
        data = self.track_data()
        stages = []
        def judge(prompt):
            if '# 模型评测报告：案例分析' in prompt:
                stages.append('case')
                answer = self.answer
            elif '# 模型评测报告：赛道能力分析' in prompt:
                stages.append('track')
                answer = self.track_answer(data)
            else:
                stages.append('summary')
                claim = dict(text='有证据支持的解读。', evidence=[dict(id='ranking', quote='排名证据。')])
                answer = dict(sections={key: claim for key in data['editorial']},
                              conclusions=[dict(title='结论', source='ranking', **claim)] * 2)
            return dict(content=json.dumps(answer))
        with tempfile.TemporaryDirectory() as root, patch.object(writer, 'summary_evidence',
                return_value=[dict(id='ranking', text='排名证据。')]):
            cache = Path(root) / 'analysis_cache'
            self.assertTrue(writer.write_category_analysis(data, [self.job], cache, self.cfg,
                                                           analysis_job, run=True, judge=judge))
            self.assertEqual(stages, ['case', 'track', 'summary'])
            self.assertEqual(data['track_analysis']['status'], 'complete')
            self.assertEqual(data['analysis_generation']['new_analysis_jobs'], 3)
            self.assertEqual(data['analysis_generation']['track_analysis_jobs'], 1)
            track_cache = Path(root) / 'track_analysis_cache'
            self.assertEqual(json.loads((track_cache / 'writer.json').read_text())['model'], self.cfg['model'])
            archived = [json.loads(line) for line in (track_cache / 'analyses.jsonl').read_text().splitlines()]
            self.assertEqual([row['job_id'] for row in archived], ['track'])
            original = (track_cache / 'analyses.jsonl').read_bytes()
            with patch.object(writer, 'credentials', side_effect=AssertionError('offline credential load')):
                offline = self.track_data()
                self.assertTrue(writer.write_category_analysis(offline, [self.job], cache, self.cfg, analysis_job))
            self.assertEqual(offline['analysis_generation']['new_analysis_jobs'], 0)
            self.assertEqual((track_cache / 'analyses.jsonl').read_bytes(), original)

    def test_invalid_track_quotes_block_synthesis_and_retry_without_raw_errors(self):
        data = self.track_data()
        calls = []
        def judge(prompt):
            calls.append(prompt)
            if '# 模型评测报告：案例分析' in prompt:
                answer = self.answer
            else:
                answer = self.track_answer(data)
                answer['evidence'][0]['quote'] = '不是证据原文'
            return dict(content=json.dumps(answer))
        with tempfile.TemporaryDirectory() as root, patch.object(writer, 'summary_evidence',
                side_effect=AssertionError('synthesis before validated track analysis')):
            self.assertFalse(writer.write_category_analysis(data, [self.job], Path(root) / 'analysis_cache',
                                                            self.cfg, analysis_job, run=True, judge=judge))
            self.assertEqual(len(calls), 3)
            self.assertIn('引用校验反馈', calls[-1])
            self.assertEqual(data['analysis_generation']['case_results'], 1)
            self.assertFalse(data['analysis_generation']['track_complete'])
            self.assertFalse(data['analysis_generation']['summary_complete'])
            self.assertEqual(data['track_analysis']['status'], 'pending')

    def test_synthesis_uses_independent_output_budget_without_changing_case_or_track_writer(self):
        data = self.track_data()
        budgets = []
        def messages(prompt, *, cfg, api_key):
            budgets.append(cfg['max_tokens'])
            if '# 模型评测报告：案例分析' in prompt:
                answer = self.answer
            elif '# 模型评测报告：赛道能力分析' in prompt:
                answer = self.track_answer(data)
            else:
                claim = dict(text='有证据支持的解读。', evidence=[dict(id='ranking', quote='排名证据。')])
                answer = dict(sections={key: claim for key in data['editorial']},
                              conclusions=[dict(title='结论', source='ranking', **claim)] * 2)
            return dict(content=json.dumps(answer))
        with tempfile.TemporaryDirectory() as root, patch.object(writer, 'summary_evidence',
                return_value=[dict(id='ranking', text='排名证据。')]), \
                patch.object(writer, 'credentials', return_value='dummy-local-secret'), \
                patch.object(writer, 'call_messages', side_effect=messages):
            cache = Path(root) / 'analysis_cache'
            self.assertTrue(writer.write_category_analysis(data, [self.job], cache, self.cfg,
                                                           analysis_job, run=True))
            self.assertEqual(budgets, [8192, 8192, 16384])
            for name, budget in [('analysis_cache', 8192), ('track_analysis_cache', 8192),
                                 ('summary_analysis_cache', 16384)]:
                identity = json.loads((Path(root) / name / 'writer.json').read_text())
                self.assertEqual(identity['max_tokens'], budget)

    def test_failed_synthesis_resumes_without_rerunning_valid_cases_or_track_analysis(self):
        calls = []
        initial = self.track_data()
        def first_judge(prompt):
            if '# 模型评测报告：案例分析' in prompt:
                calls.append('case')
                answer = self.answer
            elif '# 模型评测报告：赛道能力分析' in prompt:
                calls.append('track')
                answer = self.track_answer(initial)
            else:
                calls.append('summary')
                raise RuntimeError('private service failure')
            return dict(content=json.dumps(answer))
        with tempfile.TemporaryDirectory() as root, patch.object(writer, 'summary_evidence',
                return_value=[dict(id='ranking', text='排名证据。')]):
            cache = Path(root) / 'analysis_cache'
            self.assertFalse(writer.write_category_analysis(initial, [self.job], cache, self.cfg,
                                                            analysis_job, run=True, judge=first_judge))
            self.assertEqual(calls, ['case', 'track', 'summary', 'summary'])
            self.assertEqual(initial['track_analysis']['status'], 'complete')
            track_archive = Path(root) / 'track_analysis_cache' / 'analyses.jsonl'
            original = track_archive.read_bytes()
            summary_cache = Path(root) / 'summary_analysis_cache'
            self.assertNotIn('private service failure', (summary_cache / 'analyses.jsonl').read_text())
            self.assertEqual(json.loads((summary_cache / 'writer.json').read_text())['max_tokens'], 16384)
            calls.clear()
            def resumed_judge(prompt):
                self.assertIn('# 模型评测报告：综合分析', prompt)
                calls.append('summary')
                claim = dict(text='有证据支持的解读。', evidence=[dict(id='ranking', quote='排名证据。')])
                answer = dict(sections={key: claim for key in initial['editorial']},
                              conclusions=[dict(title='结论', source='ranking', **claim)] * 2)
                return dict(content=json.dumps(answer))
            resumed = self.track_data()
            self.assertTrue(writer.write_category_analysis(resumed, [self.job], cache, self.cfg,
                                                           analysis_job, run=True, judge=resumed_judge))
            self.assertEqual(calls, ['summary'])
            self.assertEqual(resumed['track_analysis']['new_analysis_jobs'], 0)
            self.assertEqual(resumed['analysis_generation']['new_analysis_jobs'], 1)
            self.assertEqual(track_archive.read_bytes(), original)

    def test_missing_track_cache_offline_blocks_synthesis_without_loading_credentials(self):
        data = self.track_data()
        with tempfile.TemporaryDirectory() as root:
            cache = Path(root) / 'analysis_cache'
            identity = writer._bind_writer_cache(cache, self.cfg)
            record = dict(job_id=self.job['id'], prompt_sha256=self.job['prompt_sha256'],
                          model=self.cfg['model'], status='ok', result=self.answer)
            (cache / 'analyses.jsonl').write_text(json.dumps(record) + '\n')
            with patch.object(writer, 'credentials', side_effect=AssertionError('offline credential load')), \
                    patch.object(writer, 'summary_evidence', side_effect=AssertionError('summary before track cache')):
                self.assertFalse(writer.write_category_analysis(data, [self.job], cache, self.cfg, analysis_job))
            self.assertEqual(data['analysis_generation']['case_results'], 1)
            self.assertEqual(data['analysis_generation']['new_analysis_jobs'], 0)
            self.assertEqual(data['track_analysis']['status'], 'pending')
            track_cache = Path(root) / 'track_analysis_cache'
            self.assertFalse((track_cache / 'analyses.jsonl').exists())
            self.assertTrue((track_cache / 'track_plan.json').exists())
            self.assertEqual(data['track_analysis']['endpoint_sha256'], identity['endpoint_sha256'])

    def test_pending_cases_prevent_track_stage(self):
        data = self.track_data()
        with tempfile.TemporaryDirectory() as root, \
                patch.object(writer, 'track_analysis_job', side_effect=AssertionError('track before cases')):
            self.assertFalse(writer.write_category_analysis(data, [self.job], Path(root) / 'analysis_cache',
                                                            self.cfg, analysis_job))
            self.assertEqual(data['track_analysis']['status'], 'pending')
            self.assertFalse((Path(root) / 'track_analysis_cache').exists())


if __name__ == '__main__':
    unittest.main()
