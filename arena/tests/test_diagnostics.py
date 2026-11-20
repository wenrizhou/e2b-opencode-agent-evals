"""Task-based diagnostics: fair attempt selection, recovery, ranks and evidence binding."""
import importlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


class DiagnosticsTests(unittest.TestCase):
    def setUp(self):
        self.assertTrue((Path(__file__).resolve().parents[1] / 'build_diagnostics.py').exists(),
                        'diagnostics builder is not implemented')
        self.mod = importlib.import_module('build_diagnostics')
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def run_file(self, task, stamp, status='completed', error='', message='', budget=300, retry=False):
        suffix = '__retry1' if retry else ''
        stem = f'{task}__20260922_{stamp}{suffix}'
        p = self.root / (stem + ('.trajectory.json' if status == 'completed' else '.failure.json'))
        p.write_text(json.dumps(dict(task={'task_id': task}, run_status=status,
                                    captured_at=stamp, stage='turn_1',
                                    error={'type': error, 'message': message})))
        p.with_name(stem + '.run.log').write_text(f'model=A workdir=/workspace turn_wait_s={budget}\n')
        return p

    def test_first_attempt_cannot_be_replaced_by_success_or_longer_retry(self):
        first = self.run_file('t', '100000', 'failed', 'TurnTimeoutError')
        self.run_file('t', '101000', budget=600, retry=True)
        self.run_file('t', '110000')
        selected, retries, audit = self.mod.select_runs(self.root, {'t'})
        self.assertEqual(selected['t']['file'], first.name)
        self.assertEqual(retries['t']['status'], 'completed')
        self.assertEqual(selected['t']['category'], 'turn_timeout')

    def test_unknown_budget_never_silently_enters_main_sample(self):
        p = self.run_file('t', '100000')
        p.with_name(p.name.replace('.trajectory.json', '.run.log')).unlink()
        selected, retries, audit = self.mod.select_runs(self.root, {'t'})
        self.assertEqual(selected, {})
        self.assertEqual(len(audit['unverified_budget']), 1)

    def test_external_generation_attempts_keep_source_log_and_first_budget(self):
        published = self.root / 'Model'
        attempts = self.root / '.generation' / 'attempts' / 'Model' / 't'
        first = attempts / 'first'
        retry = attempts / 'retry'
        first.mkdir(parents=True)
        retry.mkdir(parents=True)
        for directory, stamp, budget, suffix, status in (
                (first, '100000', 300, '', 'failed'),
                (retry, '101000', 600, '__retry1', 'completed')):
            stem = f't__20260922_{stamp}{suffix}'
            path = directory / f'{stem}.failure.json' if status == 'failed' else directory / f'{stem}.trajectory.json'
            path.write_text(json.dumps(dict(task={'task_id': 't'}, run_status=status,
                                            stage='turn_1', error={'type': 'TurnTimeoutError'})))
            (directory / f'{stem}.run.log').write_text(f'turn_wait_s={budget}\n')
        selected, retries, audit = self.mod.select_runs(published, {'t'})
        self.assertEqual(selected['t']['budget'], 300)
        self.assertEqual(selected['t']['path'], str(next(first.glob('*.failure.json')).resolve()))
        self.assertEqual(retries['t']['budget'], 600)
        self.assertEqual(len(audit['unverified_budget']), 0)

    def test_terminal_errors_classified_without_counting_recovered_tool_errors(self):
        fixtures = [('completed', 'RuntimeError', 'Input length', None),
                    ('failed', 'TurnTimeoutError', '', 'turn_timeout'),
                    ('failed', 'RuntimeError', 'Input length (4 tokens) exceeds the maximum allowed length (3 tokens)', 'context_limit'),
                    ('failed', 'ReadTimeout', '', 'collection_timeout'),
                    ('failed', 'RuntimeError', 'UnknownError', 'other_error')]
        for status, error, message, expected in fixtures:
            with self.subTest(error=error, status=status):
                self.assertEqual(self.mod.classify({'run_status': status, 'stage': 'turn_1_workspace_scan',
                                                    'error': {'type': error, 'message': message}}), expected)
        self.assertEqual(self.mod.classify({'run_status': 'failed', 'stage': 'turn_1',
                                          'error': {'type': 'ReadTimeout'}}), 'other_error')

    def test_rates_denominators_median_ties_and_missing_are_task_based(self):
        r = lambda c: {'category': c, 'status': 'completed' if c is None else 'failed', 'file': 'f', 'stage': 'turn_1'}
        selected = {'A': {'1': r(None), '2': r('turn_timeout')},
                    'B': {'1': r(None), '2': r(None)}, 'C': {'1': r(None)}}
        data = self.mod.summarize(selected, {}, {'1','2','3'})
        a, b, c = (data['models'][n] for n in ['A','B','C'])
        self.assertEqual(a['metrics']['turn_timeout']['rate'], .5)
        self.assertEqual(a['metrics']['turn_timeout']['rank'], 3)
        self.assertEqual(b['metrics']['turn_timeout']['rank'], 1)
        self.assertEqual(c['metrics']['turn_timeout']['rank'], 1)
        self.assertEqual(c['missing'], 2)
        self.assertEqual(data['medians']['turn_timeout'], 0)
        self.assertTrue(b['metrics']['turn_timeout']['tied'])

    def test_no_sample_is_na_not_zero_and_retry_does_not_erase_failure(self):
        r = {'category':'turn_timeout', 'status':'failed', 'file':'first', 'stage':'turn_1'}
        retry = {'status':'completed', 'file':'retry', 'category':None, 'stage':''}
        d = self.mod.summarize({'A':{'t':r}, 'B':{}}, {'A':{'t':retry}}, {'t'})
        self.assertEqual(d['models']['A']['metrics']['turn_timeout']['rate'], 1)
        self.assertIsNone(d['models']['B']['metrics']['turn_timeout']['rate'])
        self.assertIsNone(d['models']['B']['metrics']['turn_timeout']['rank'])
        self.assertEqual(d['models']['A']['recovery']['completed'], 1)
        self.assertEqual(d['models']['A']['recovery']['attempted'], 1)

    def test_rebuild_cannot_reuse_judgment_of_retry_for_first_attempt(self):
        row = dict(uid='u',task_id='t',model_a='A',model_b='B',outcome='A比B好',decided_by='judge',
                   run_choice={'a':{'file':'retry'}, 'b':{'file':'b'}})
        selected = {'A':{'t':{'status':'failed','category':'turn_timeout','file':'first'}},
                    'B':{'t':{'status':'completed','category':None,'file':'b'}}}
        kept, audit = self.mod.rebuild_battles([row], selected, {'t'})
        self.assertEqual(kept[0]['outcome'], 'B比A好')
        self.assertEqual(kept[0]['decided_by'], 'failure_routing')
        self.assertEqual(kept[0]['run_choice']['a']['file'], 'first')
        selected['A']['t'].update(status='completed',category=None)
        kept, audit = self.mod.rebuild_battles([row], selected, {'t'})
        self.assertEqual(kept, [])
        self.assertEqual(audit['counts']['needs_judge'], 1)

    def test_rebuild_keeps_exact_judgment_and_excludes_removed_task(self):
        row=dict(uid='u',task_id='t',model_a='A',model_b='B',outcome='A比B好',decided_by='judge',
                 run_choice={'a':{'file':'a'},'b':{'file':'b'}})
        selected={m:{'t':dict(status='completed',category=None,file=m.lower())} for m in ['A','B']}
        kept,audit=self.mod.rebuild_battles([row],selected,{'t'})
        self.assertEqual(kept[0]['outcome'],'A比B好')
        self.assertEqual(self.mod.rebuild_battles([row],selected,set())[0],[])

    def test_html_attachment_rejects_diagnostics_for_different_pool(self):
        from export_html import attach_diagnostics
        data={'models':[{'model':'A'}], 'metadata':{'battle_pool_sha256':'correct'}}
        diag={'schema_version':'agent_arena_diagnostics.v1', 'models':{'A':{}},
              'battle_pool_sha256':'wrong'}
        with self.assertRaises(ValueError): attach_diagnostics(data,diag)
        diag['battle_pool_sha256']='correct'
        attach_diagnostics(data,diag)
        self.assertEqual(data['diagnostics'],diag)

if __name__ == '__main__': unittest.main()
