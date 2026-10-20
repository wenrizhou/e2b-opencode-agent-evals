"""Category coverage must take precedence over outcome and behavior themes."""
from contextlib import redirect_stdout
import copy
import io
import json
from pathlib import Path
import random
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import export_category_report as category_report
import test_add_model as admission_fixture


class CategorySelectionTests(unittest.TestCase):
    def battle(self, uid, categories, *, outcome='loss', task_id=None):
        reason = ' '.join(categories)
        return dict(uid=uid, task_id=task_id or uid, model_a='New', model_b='Old', opponent='Old',
                    outcome=outcome, decided_by='judge', reason_valid=True, reason=reason,
                    loser='New' if outcome == 'loss' else 'Old',
                    categories=[dict(category=category, quote=category) for category in categories])

    def test_all_16_categories_use_distinct_battles_despite_same_outcome_task_and_opponent(self):
        labels = {f'F{i:02d}': f'Category {i}' for i in range(1, 17)}
        entries = [self.battle(str(i), [key], task_id='same-task') for i, key in enumerate(labels)]
        cases, audit = category_report.select_category_cases(entries, 'New', labels)
        self.assertEqual(len(cases), 16)
        self.assertEqual(len({case['battle_uid'] for case in cases}), 16)
        self.assertEqual({case['target_category'] for case in cases}, set(labels))
        self.assertEqual(audit['outcomes'], {'loss': 16})
        self.assertFalse(audit['absent_categories'])
        self.assertFalse(audit['unmatched_categories'])

    def test_matching_reassigns_multi_label_battles_instead_of_greedily_missing_category(self):
        entries = [self.battle('a', ['A', 'B']), self.battle('b', ['A', 'C']), self.battle('c', ['C'])]
        labels = dict(A='A', B='B', C='C')
        cases, audit = category_report.select_category_cases(entries, 'New', labels)
        self.assertEqual(len(cases), 3)
        self.assertEqual(audit['assignments'], dict(A='b', B='a', C='c'))
        shuffled = copy.deepcopy(entries)
        random.Random(3).shuffle(shuffled)
        self.assertEqual(category_report.select_category_cases(shuffled, 'New', labels), (cases, audit))

    def test_absent_categories_not_filled_and_unallocatable_categories_are_distinct(self):
        labels = dict(A='A', B='B', C='C')
        cases, audit = category_report.select_category_cases([self.battle('a', ['A', 'B'])], 'New', labels)
        self.assertEqual(len(cases), 1)
        self.assertEqual(audit['absent_categories'], ['C'])
        self.assertEqual(audit['unmatched_categories'], ['B'])
        self.assertEqual(len(set(audit['assignments'].values())), 1)

    def test_no_candidates_does_not_fill_cases_from_behavior_or_unrelated_battles(self):
        cases, audit = category_report.select_category_cases([], 'New', dict(A='A', B='B'))
        self.assertEqual(cases, [])
        self.assertEqual(audit['absent_categories'], ['A', 'B'])
        self.assertEqual(audit['assignments'], {})

    def test_eligible_categories_only_and_opponent_loss_is_not_focus_loss(self):
        valid = self.battle('win', ['A'], outcome='win')
        excluded = [dict(self.battle('invalid', ['B']), reason_valid=False),
                    dict(self.battle('auto', ['B']), decided_by='failure_routing'),
                    dict(self.battle('tie', ['B']), outcome='both_bad'),
                    dict(self.battle('other', ['B']), model_a='Else', model_b='Another')]
        cases, audit = category_report.select_category_cases([valid, *excluded], 'New', dict(A='A', B='B'))
        self.assertEqual(len(cases), 1)
        self.assertEqual(audit['absent_categories'], ['B'])
        self.assertEqual(cases[0]['category_evidence']['loser'], 'Old')
        self.assertFalse(cases[0]['category_evidence']['loser_is_focus'])
        with self.assertRaisesRegex(ValueError, 'wrong loser'):
            category_report.select_category_cases([dict(valid, loser='New')], 'New', dict(A='A'))
        with self.assertRaisesRegex(ValueError, 'verbatim'):
            category_report.select_category_cases([dict(valid, reason='other')], 'New', dict(A='A'))

    def test_reassignment_finds_full_matching_when_all_candidate_counts_equal(self):
        entries = [self.battle('a', ['A', 'B']), self.battle('b', ['A', 'C']), self.battle('c', ['B', 'C'])]
        cases, audit = category_report.select_category_cases(entries, 'New', dict(A='A', B='B', C='C'))
        self.assertEqual(len(cases), 3)
        self.assertFalse(audit['unmatched_categories'])


class CategoryReportTests(unittest.TestCase):
    def test_live_cli_reuses_cases_then_analyzes_tracks_before_synthesis_and_resumes_offline(self):
        fixture = admission_fixture.AdmissionTests('test_current_reason_taxonomy_reaches_metrics_html_and_report')
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        post_path = fixture.root / 'post.json'
        post = json.loads(post_path.read_text())
        post['reason_taxonomy'] = str(Path(__file__).resolve().parents[1] / 'reason_taxonomy_v2.json')
        post_path.write_text(json.dumps(post))
        with fixture.mocks(), redirect_stdout(io.StringIO()):
            self.assertEqual(admission_fixture.admission.execute(fixture.plan(), True, 'html'), 0)
        before = {str(path): path.read_bytes() for path in fixture.out.rglob('*') if path.is_file()}
        output = fixture.root / 'live-report' / 'report.html'
        args = ['--admission-out', str(fixture.out), '--out', str(output)]
        stages = []
        def messages(prompt, **kwargs):
            packet = json.loads(prompt.split('\n\n')[-1])
            evidence = {item['id']: item['text'] for item in packet['evidence']}
            def claim(key):
                return dict(text='基于已记录证据的解读。', evidence=[dict(id=key, quote=evidence[key][:60])])
            if 'target_category' in packet['context']:
                stages.append('case')
                answer = dict(title='文件交付差异', boundary='未独立检查文件内容。', claims=[
                    claim(next(key for key in evidence if key.startswith(side + ':turn:') and key.endswith(':assistant')))
                    for side in ('focus', 'opponent')])
            elif '# 模型评测报告：综合分析' not in prompt:
                stages.append('track')
                answer = claim(next(key for key in evidence if key.startswith('dimension:')))
            else:
                stages.append('summary')
                answer = dict(sections={key: claim('reasons' if key == 'wins' else key)
                                        for key in ('ranking', 'opponents', 'behavior', 'reasons', 'wins')},
                              conclusions=[dict(title='结论', source=key, **claim(key)) for key in ('ranking', 'behavior')])
                if 'track_analysis' in evidence:
                    answer['dimension_summary'] = claim('track_analysis')
                    answer['dimension_summary']['evidence'].append(
                        claim(next(key for key in evidence if key.startswith('dimension:')))['evidence'][0])
            return dict(content=json.dumps(answer))
        with patch('category_report_writer.credentials', return_value='offline-test'), \
                patch('category_report_writer.call_messages', side_effect=messages) as caller, redirect_stdout(io.StringIO()):
            self.assertEqual(category_report.main([*args, '--run-analysis']), 0)
            self.assertEqual(caller.call_count, 2)
            self.assertEqual(category_report.main(args), 0)
            self.assertEqual(caller.call_count, 2)
        self.assertEqual(stages, ['case', 'summary'])
        data = json.loads(output.with_suffix('.json').read_text())
        self.assertEqual(data['analysis_generation']['status'], 'complete')
        self.assertEqual(data['analysis_generation']['new_analysis_jobs'], 0)
        self.assertNotIn('track_analysis', data)
        self.assertNotIn('dimension_summary', data['editorial'])
        self.assertIn('analysis_evidence', data['cases'][0])
        self.assertIn('editorial_evidence', data)
        self.assertIn('16 类标签', output.read_text())
        self.assertTrue(all(Path(path).read_bytes() == content for path, content in before.items()))
        classified = fixture.root / 'classified.jsonl'
        taxonomy = fixture.root / 'taxonomy.json'
        classified.write_text(''.join(json.dumps(dict(t, classification_version='review-v1', classification=dict(
            task_id=t['task_id'], primary_code='C1', scenario_domain='Office', task_direction='Writing'))) + '\n'
                                       for t in fixture.tasks))
        taxonomy.write_text(json.dumps([dict(code='C1', scenario_domain='Office', task_direction='Writing')]))
        dimensional = fixture.root / 'dimensional-report' / 'report.html'
        dim_args = ['--admission-out', str(fixture.out), '--out', str(dimensional),
                    '--classification-tasks', str(classified), '--reuse-analysis-cache', str(output.parent / 'analysis_cache')]
        source_cache = {p.name: p.read_bytes() for p in (output.parent / 'analysis_cache').iterdir() if p.is_file()}
        stale_dimension_cache = dimensional.parent / 'dimension_analysis_cache'
        stale_dimension_cache.mkdir(parents=True)
        stale_file = stale_dimension_cache / 'analyses.jsonl'
        stale_file.write_text('historical dimension analysis cache is not a report input\n')
        stale_bytes = stale_file.read_bytes()
        dim_output = io.StringIO()
        with patch('category_report_writer.credentials', return_value='offline-test'), \
                patch('category_report_writer.call_messages', side_effect=messages) as caller, \
                redirect_stdout(dim_output):
            self.assertEqual(category_report.main(dim_args), 3)
            self.assertEqual(caller.call_count, 0)
            pending = json.loads(dimensional.with_suffix('.json').read_text())
            self.assertEqual(pending['analysis_generation']['new_analysis_jobs'], 0)
            self.assertFalse(pending['analysis_generation']['summary_complete'])
            self.assertEqual(pending['track_analysis']['status'], 'pending')
            self.assertEqual(pending['cases'], data['cases'])
            self.assertEqual(category_report.main([*dim_args, '--run-analysis']), 0)
            self.assertEqual(caller.call_count, 2)
            self.assertEqual(category_report.main(dim_args), 0)
            self.assertEqual(caller.call_count, 2)
        self.assertEqual(stages, ['case', 'summary', 'track', 'summary'])
        dim_data = json.loads(dimensional.with_suffix('.json').read_text())
        self.assertIn('dimensions', dim_data)
        self.assertNotIn('dimension_analysis', dim_data)
        self.assertEqual(dim_data['track_analysis']['status'], 'complete')
        self.assertEqual(dim_data['analysis_generation']['status'], 'complete')
        self.assertEqual(dim_data['analysis_generation']['new_analysis_jobs'], 0)
        self.assertEqual(dim_data['cases'], data['cases'])
        self.assertIn('dimension_summary', dim_data['editorial'])
        self.assertIn('dimension_summary', dim_data['editorial_evidence'])
        self.assertTrue((dimensional.parent / 'track_analysis_cache').is_dir())
        self.assertNotIn('id="dim-focus"', dimensional.read_text())
        self.assertNotIn('id="dim-analysis"', dimensional.read_text())
        self.assertEqual(stale_file.read_bytes(), stale_bytes)
        source_names = {Path(source['path']).name for source in dim_data['report_sources']}
        self.assertNotIn('dimension_report_analysis.py', source_names)
        self.assertNotIn('model_report_dimensions_v1.md', source_names)
        results = [json.loads(line) for line in dim_output.getvalue().splitlines() if line.startswith('{')]
        self.assertEqual([result['status'] for result in results], ['pending', 'complete', 'complete'])
        for result in results:
            self.assertNotIn('dimension_analysis', result)
        self.assertEqual(source_cache, {p.name: p.read_bytes() for p in (output.parent / 'analysis_cache').iterdir() if p.is_file()})

    def test_completed_admission_exports_pending_category_report_without_requests_or_source_changes(self):
        fixture = admission_fixture.AdmissionTests('test_current_reason_taxonomy_reaches_metrics_html_and_report')
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        post_path = fixture.root / 'post.json'
        post = json.loads(post_path.read_text())
        post['reason_taxonomy'] = str(Path(__file__).resolve().parents[1] / 'reason_taxonomy_v2.json')
        post_path.write_text(json.dumps(post))
        with fixture.mocks(), redirect_stdout(io.StringIO()):
            self.assertEqual(admission_fixture.admission.execute(fixture.plan(), True, 'html'), 0)
        state = admission_fixture.admission.read(fixture.out / 'pipeline.json')
        before = {path: Path(path).read_bytes() for path in state['inputs']}
        for path in fixture.out.rglob('*'):
            if path.is_file():
                before[str(path)] = path.read_bytes()
        output = fixture.root / 'category-report' / 'report.html'
        with patch('postprocess_leaderboard.call_judge', side_effect=AssertionError('network call')), \
                patch('model_report_automation.call_judge', side_effect=AssertionError('network call')), redirect_stdout(io.StringIO()):
            self.assertEqual(category_report.main(['--admission-out', str(fixture.out), '--out', str(output)]), 3)
        data = json.loads(output.with_suffix('.json').read_text())
        self.assertEqual(data['case_selection']['available_categories'], ['F01'])
        self.assertEqual(len(data['cases']), 1)
        self.assertEqual(len(data['case_selection']['absent_categories']), 15)
        self.assertEqual(data['analysis_generation']['status'], 'pending')
        self.assertEqual(data['analysis_generation']['new_analysis_jobs'], 0)
        self.assertEqual(data['analysis_generation']['model'], 'claude-opus-5-5')
        self.assertEqual(data['source_audit']['schema_version'], 'agent_arena_report_sources.v1')
        plan = json.loads((output.parent / 'category_case_plan.json').read_text())
        prompt = plan['jobs'][0]['prompt']
        self.assertTrue(prompt.startswith('请围绕 category 证据中分配的败因类别进行分析'))
        self.assertIn('# 模型评测报告：案例分析', prompt)
        evidence = next(item for item in plan['jobs'][0]['evidence'] if item['id'] == 'category')
        category = json.loads(evidence['text'])
        self.assertEqual(category['category'], 'F01')
        self.assertIn('definition', category)
        self.assertIn('exclude', category)
        self.assertEqual(category['mentions'][0]['quote'], 'Missing file.')
        self.assertIn('分类案例：按败因比较双方表现', output.read_text())
        self.assertTrue(all(Path(path).read_bytes() == content for path, content in before.items()))
        with redirect_stdout(io.StringIO()), patch('sys.stderr', new=io.StringIO()):
            self.assertEqual(category_report.main(['--admission-out', str(fixture.out),
                                                  '--out', str(fixture.out / 'report.html')]), 2)
        self.assertFalse((fixture.out / 'report.html').exists())
        with self.assertRaisesRegex(ValueError, 'overwrite an input'):
            category_report.prepare_category_report(category_report.admission_spec(fixture.out),
                                                     Path(post['reason_taxonomy']), analysis_model='example')
        self.assertTrue(all(Path(path).read_bytes() == content for path, content in before.items()))


if __name__ == '__main__':
    unittest.main()
