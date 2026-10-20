"""Report automation must preserve evidence, attribution and resumability."""

import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from model_report_automation import analysis_job, case_evidence, run_analysis_jobs, select_cases, source_audit, summary_evidence, validate_analysis, write_analysis


class ReportAutomationTests(unittest.TestCase):
    def setUp(self):
        self.evidence = [dict(id='focus:turn:1:assistant', text='Focus saved a table.'),
                         dict(id='opponent:turn:1:assistant', text='Opponent refused to save.')]
        self.answer = dict(title='Different delivery', boundary='Contents were not inspected.', claims=[
            dict(text='Focus reports saving.', evidence=[dict(id=self.evidence[0]['id'], quote='saved a table')]),
            dict(text='Opponent refuses.', evidence=[dict(id=self.evidence[1]['id'], quote='refused to save')])])
        self.job = analysis_job('c1', 'case', self.evidence, {'focus_model': 'A'}, 180000)

    def test_fabricated_or_wrong_source_quotes_rejected(self):
        wrong = copy.deepcopy(self.answer)
        wrong['claims'][0]['evidence'][0]['quote'] = 'created a perfect file'
        with self.assertRaisesRegex(ValueError, 'verbatim'):
            validate_analysis(wrong, self.job)
        wrong = copy.deepcopy(self.answer)
        wrong['claims'][0]['evidence'][0]['id'] = self.evidence[1]['id']
        with self.assertRaisesRegex(ValueError, 'verbatim'):
            validate_analysis(wrong, self.job)

    def test_case_must_cite_both_models(self):
        wrong = copy.deepcopy(self.answer)
        wrong['claims'][1] = wrong['claims'][0]
        with self.assertRaisesRegex(ValueError, 'both trajectories'):
            validate_analysis(wrong, self.job)

    def test_case_packet_preserves_original_side_mapping(self):
        case = dict(original_sides={'A': 'Competitor', 'B': 'Focus'}, outcome='win', reason='B is better', sides=[])
        packet = case_evidence(case)
        self.assertEqual(json.loads(packet[0]['text'])['original_sides']['B'], 'Focus')
        self.assertEqual(packet[1]['text'], 'B is better')

    def test_writer_retries_missing_cases_before_synthesis(self):
        case = dict(id='c1', original_sides={'A':'A','B':'B'}, outcome='win', opponent='B',
                    task_id='t1', theme='delivery', reason='A wins', sides=[])
        sections = {k: dict(text='Supported interpretation', evidence=[]) for k in
                    ('ranking','opponents','behavior','reasons','wins')}
        summary = dict(sections=sections, conclusions=[dict(title='Title',text='Text',source='ranking')])
        data = dict(focus_model='A', cases=[case], editorial={k:'Numeric statement' for k in sections})
        with patch('model_report_automation.summary_evidence', return_value=[]), \
                patch('model_report_automation.run_analysis_jobs', side_effect=[
                    ({},1), ({'c1':self.answer},1), ({'summary':summary},1)]) as runner:
            self.assertTrue(write_analysis(data, '/unused', {'model':'example'}, run=True))
        self.assertEqual(runner.call_count, 3)
        self.assertEqual(data['analysis_generation']['new_analysis_jobs'], 3)
        self.assertEqual(data['analysis_generation']['status'], 'complete')

    def test_summary_input_uses_readable_metrics_without_behavior_ranks(self):
        data = dict(focus_model='A',models=[dict(model='A',rawRank_i=1,r_i=1000,
                    r_lower_i=990,r_upper_i=1010,rankSpread_i=[1,2])],opponents=[],cases=[],
                    diagnostics={'models':{'A':dict(n=1,completed=1,missing=0,
                      metrics={'turn_timeout':dict(count=0,denominator=1)},recovery=dict(completed=0,attempted=0))}},
                    behavior_metrics={'category_labels':{'artifact_problem':'交付物问题'},'models':{'A':dict(
                      metrics=dict(steerability=dict(count=1,denominator=1,rank=1,outcomes={'implemented':1}),
                                   bash_recovery=dict(count=0,denominator=0,median_retries=None),
                                   tool_hallucination=dict(count=0,denominator=1,expected=1,unassessable_tasks=0,rank=1)),
                      loss_reasons=dict(categories={'artifact_problem':dict(baseline=0)}))}})
        data['losses']=data['wins']=dict(total=1,valid=1,tasks=1,automatic=0,categories={})
        evidence = {e['id']:e['text'] for e in summary_evidence(data)}
        self.assertIn('轮次执行超时 0/1',evidence['behavior'])
        self.assertIn('交付物问题',evidence['reasons'])
        self.assertNotIn('rank',evidence['behavior'])
        self.assertNotIn('artifact_problem',evidence['reasons'])
        data['track_analysis'] = dict(status='complete', text='赛道分析第一阶段。')
        with patch('track_report_analysis.track_evidence',
                   return_value=[dict(id='dimension:O02', text='赛道原始统计。')]):
            updated = {e['id']: e['text'] for e in summary_evidence(data)}
        self.assertEqual(updated['track_analysis'], '赛道分析第一阶段。')
        self.assertEqual(updated['dimension:O02'], '赛道原始统计。')
        data['track_analysis']['status'] = 'pending'
        self.assertNotIn('track_analysis', {e['id'] for e in summary_evidence(data)})

    def test_oversized_evidence_not_silently_truncated(self):
        with self.assertRaisesRegex(ValueError, 'no silent truncation'):
            analysis_job('c1', 'case', self.evidence, {}, 10)

    def test_summary_track_overview_requires_both_analysis_and_raw_evidence(self):
        evidence = [dict(id='ranking', text='排名第一。'),
                    dict(id='track_analysis', text='办公赛道表现相对较好。'),
                    dict(id='dimension:O02', text='办公赛道排除平局胜率75.0%。')]
        claim = dict(text='总榜解读。', evidence=[dict(id='ranking', quote='排名第一。')])
        answer = dict(sections={key: copy.deepcopy(claim) for key in
                               ('ranking', 'opponents', 'behavior', 'reasons', 'wins')},
                      conclusions=[dict(title='结论', source='ranking', **claim)] * 2)
        job = dict(kind='summary', evidence=evidence)
        with self.assertRaisesRegex(ValueError, 'requires track overview'):
            validate_analysis(answer, job)
        answer['dimension_summary'] = dict(text='办公赛道表现较好。',
            evidence=[dict(id='track_analysis', quote='办公赛道表现相对较好。')])
        with self.assertRaisesRegex(ValueError, 'analysis and raw statistics'):
            validate_analysis(answer, job)
        answer['dimension_summary']['evidence'].append(dict(id='dimension:O02', quote='胜率75.0%'))
        result = validate_analysis(answer, job)
        self.assertEqual(len(result['dimension_summary']['evidence']), 2)
        answer['dimension_summary']['evidence'][1]['quote'] = '胜率95.0%'
        with self.assertRaisesRegex(ValueError, 'verbatim'):
            validate_analysis(answer, job)

    def test_selection_is_stable_diverse_and_excludes_invalid_reasons(self):
        metric = dict(models={'A': {'metrics': {}}})
        entries = [dict(uid=str(i), task_id='t'+str(i//2), opponent='B' if i%2 else 'C',
                        outcome='win' if i%2 else 'loss', decided_by='judge', reason_valid=True,
                        categories=[dict(category='file' if i<3 else 'format')]) for i in range(8)]
        entries.append(dict(entries[0], uid='invalid', task_id='invalid', reason_valid=False))
        first, audit = select_cases(entries, metric, 'A', {'file': 'File', 'format': 'Format'}, 4)
        second, _ = select_cases(list(reversed(entries)), metric, 'A', {'file': 'File', 'format': 'Format'}, 4)
        self.assertEqual(first, second)
        chosen = {c['battle_uid'] for c in first}
        self.assertNotIn('invalid', chosen)
        self.assertEqual(len({b['task_id'] for b in entries if b['uid'] in chosen}), 4)
        self.assertEqual(set(audit['outcomes']), {'win', 'loss'})

    def test_cache_reuses_exact_inputs_and_retries_failed_job_only(self):
        calls = []
        def judge(prompt):
            calls.append(prompt)
            return dict(content=json.dumps(self.answer))
        cfg = dict(model='example')
        with tempfile.TemporaryDirectory() as root:
            results, attempts = run_analysis_jobs([self.job], root, cfg, run=True, workers=1, judge=judge)
            self.assertEqual((len(results), attempts), (1, 1))
            _, attempts = run_analysis_jobs([self.job], root, cfg, run=True, workers=1, judge=judge)
            self.assertEqual(attempts, 0)
            changed = analysis_job('c1', 'case', self.evidence, {'focus_model': 'B'}, 180000)
            _, attempts = run_analysis_jobs([changed], root, cfg, run=True, workers=1, judge=judge)
            self.assertEqual(attempts, 1)
            _, attempts = run_analysis_jobs([changed], root, {'model': 'other'}, run=True, workers=1, judge=judge)
            self.assertEqual(attempts, 1)
            self.assertEqual(len(calls), 3)

    def test_invalid_response_is_not_cached_as_success(self):
        with tempfile.TemporaryDirectory() as root:
            cfg = dict(model='example')
            results, _ = run_analysis_jobs([self.job], root, cfg, run=True, workers=1,
                                           judge=lambda p: dict(content='not JSON'))
            self.assertEqual(results, {})
            results, _ = run_analysis_jobs([self.job], root, cfg, run=True, workers=1,
                                           judge=lambda p: dict(content=json.dumps(self.answer)))
            self.assertEqual(len(results), 1)
            rows = [json.loads(line) for line in (Path(root)/'analyses.jsonl').read_text().splitlines()]
            self.assertEqual([r['status'] for r in rows], ['error', 'ok'])

    def test_source_audit_counts_adopted_jobs_not_attempts(self):
        evidence = dict(task_id='t', run_file='r', result=dict(evaluable=True, call_ids=[], reason='none'))
        job = dict(id='tool_hallucination:A:t:', model='A', kind='tool_hallucination', task_id='t',
                   evidence=dict(run_file='r'), status='automatic', result=evidence['result'])
        metrics = dict(signature='s', battle_pool_sha256='p', models={'A': dict(
            metrics={'tool_hallucination': dict(evidence=[evidence])}, loss_reasons=dict(evidence=[]))})
        plan = dict(signature='s', battle_pool_sha256='p', jobs=[job], provenance=dict(judge_model='example'))
        diagnostics = dict(models={'A': dict(n=1, recovery=dict(attempted=0))})
        audit = source_audit(metrics, plan, [], [], diagnostics)
        self.assertEqual(audit['behavior']['tool_hallucination'], dict(total=1,rule=1,llm=0,unresolved=0))
        metrics['models']['A']['metrics']['tool_hallucination']['evidence'][0]['result'] = dict(evaluable=False)
        with self.assertRaisesRegex(ValueError, 'automatic result changed'):
            source_audit(metrics, plan, [], [], diagnostics)


if __name__ == '__main__':
    unittest.main()
