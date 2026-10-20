import importlib.util
import json
import sys
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
spec = importlib.util.spec_from_file_location('extract_valid_judge_reasons', ROOT / 'extract_valid_judge_reasons.py')
module = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = module


class FilterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # The implementation is intentionally loaded after the tests are defined
        # only to keep this fixture independent of the repository's large data files.
        spec.loader.exec_module(module)

    def selected(self):
        return {'A': {'t': {'file': 'a.trajectory.json', 'sha256': 'a' * 64, 'attempt': 0, 'budget': 300}},
                'B': {'t': {'file': 'b.trajectory.json', 'sha256': 'b' * 64, 'attempt': 0, 'budget': 300}}}

    def battle(self, **updates):
        row = {'uid': 'u', 'task_id': 't', 'model_a': 'A', 'model_b': 'B',
               'outcome': 'A比B好', 'decided_by': 'judge', 'rubric_draft': False,
               'judge_model': 'j', 'prompt_sha256': 'c' * 64, 'criteria_mode': 'task_rubric'}
        row.update(updates)
        return row

    def full(self, **updates):
        row = self.battle(reason='A completed; B did not.',
                          run_choice={'a': {'file': 'a.trajectory.json', 'sha256': 'a' * 64},
                                      'b': {'file': 'b.trajectory.json', 'sha256': 'b' * 64}})
        row.update(updates)
        return row

    def test_excludes_ties_automatic_and_first_run_mismatch(self):
        battles = [self.battle(uid='tie', outcome='A和B都好'),
                   self.battle(uid='auto', decided_by='failure_routing'),
                   self.battle(uid='mismatch')]
        full = [self.full(uid='mismatch', run_choice={'a': {'file': 'retry.trajectory.json'},
                                                      'b': {'file': 'b.trajectory.json'}})]
        rows, counts = module.filter_records(battles, full, self.selected())
        self.assertEqual(rows, [])
        self.assertEqual(counts['tie'], 1)
        self.assertEqual(counts['automatic_or_nonjudge'], 1)
        self.assertEqual(counts['first_300s_mismatch'], 1)

    def test_keeps_decisive_reason_with_loser_metadata(self):
        rows, counts = module.filter_records([self.battle()], [self.full()], self.selected())
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['loser_side'], 'b')
        self.assertEqual(rows[0]['loser_model'], 'B')
        self.assertEqual(rows[0]['reason'], 'A completed; B did not.')
        self.assertEqual(counts['included'], 1)

    def test_rejects_conflicting_duplicate_full_reasons(self):
        with self.assertRaisesRegex(ValueError, 'conflicting'):
            module.filter_records([self.battle()], [self.full(), self.full(reason='different')], self.selected())
