"""Integrity regressions for the offline, manually authored taxonomy ledger."""
import copy
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

spec = importlib.util.spec_from_file_location(
    'offline_taxonomy', Path(__file__).resolve().parents[1] / 'revise_reason_taxonomy.py')
revision = importlib.util.module_from_spec(spec)
spec.loader.exec_module(revision)


class OfflineRevisionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        labels = [
            {'id': 'L0001', 'label': '分析简略', 'original_labels': ['步骤不具体']},
            {'id': 'L0002', 'label': '未交付或表达混乱',
             'original_labels': ['未交付结果', '文字混乱']}]
        old = {'items': [
            {'id': 'L0001', 'status': 'fit', 'category_id': 'P05'},
            {'id': 'L0002', 'status': 'compound', 'category_id': None}]}
        evidence = [
            {'uid': 'b1', 'label': '步骤不具体', 'canonical_label': '分析简略', 'quote': '步骤不具体'},
            {'uid': 'b2', 'label': '未交付结果', 'canonical_label': '未交付或表达混乱', 'quote': '没有结果'},
            {'uid': 'b3', 'label': '文字混乱', 'canonical_label': '未交付或表达混乱', 'quote': '表述混乱'}]
        reasons = [
            {'uid': 'b1', 'reason': '败方步骤不具体。', 'loser_side': 'a', 'loser_model': 'M1', 'task_id': 't1'},
            {'uid': 'b2', 'reason': '败方没有结果，也没有文件。', 'loser_side': 'b', 'loser_model': 'M2', 'task_id': 't2'},
            {'uid': 'b3', 'reason': '败方表述混乱。', 'loser_side': 'a', 'loser_model': 'M1', 'task_id': 't3'}]
        self.write_jsonl('reason_taxonomy_input_v1/labels.jsonl', labels)
        self.write_json('reason_taxonomy_deepseek_v2/taxonomy_candidate.json', old)
        self.write_jsonl('reason_merge_v1/merged_reason_evidence.jsonl', evidence)
        self.write_jsonl('valid_judge_reasons.jsonl', reasons)
        self.ledger = {
            'version': 'test', 'categories': [
                {'id': x, 'name': x, 'definition': 'test', 'exclude': 'test'}
                for x in ('F01', 'F12', 'F13')],
            'reviewed_category_defaults': {'P05': 'F12'},
            'group_decisions': {'L0002': {'atoms': [{'category_id': 'F01', 'label': '未交付结果'}]}},
            'member_decisions': {'文字混乱': {'atoms': [{'category_id': 'F13', 'label': '表达混乱'}]}},
            'occurrence_decisions': {}, 'review_limits': ['fixture'],
            'source_hashes': {name: revision.digest(self.base / name) for name in revision.SOURCE_FILES}}

    def write_json(self, name, value):
        path = self.base / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value, ensure_ascii=False))

    def write_jsonl(self, name, value):
        path = self.base / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(''.join(json.dumps(x, ensure_ascii=False)+'\n' for x in value))

    def records(self):
        return revision.assemble(self.base, self.ledger)[3]

    def test_members_do_not_inherit_other_members_failures(self):
        rs = self.records()
        self.assertEqual(len(rs), 3)
        self.assertEqual([a['category_id'] for a in rs[1]['atoms']], ['F01'])
        self.assertEqual([a['category_id'] for a in rs[2]['atoms']], ['F13'])
        self.assertEqual(rs[2]['decision_level'], 'original_label')

    def test_occurrence_override_and_context_quote(self):
        self.ledger['occurrence_decisions']['E00003'] = {
            'atoms': [{'category_id': 'F12', 'label': '具体问题', 'quote': '败方表述混乱。'}]}
        r = self.records()[2]
        self.assertEqual(r['decision_level'], 'occurrence')
        self.assertEqual(r['atoms'][0]['quote'], '败方表述混乱。')

    def test_quote_must_be_verbatim_and_nonempty(self):
        for quote in ('没有来源的引文', ''):
            with self.subTest(quote=quote):
                self.ledger['occurrence_decisions']['E00001'] = {
                    'atoms': [{'category_id': 'F12', 'label': '问题', 'quote': quote}]}
                with self.assertRaisesRegex(ValueError, 'nonverbatim'):
                    self.records()

    def test_unknown_categories_and_references_rejected(self):
        self.ledger['group_decisions']['L0002']['atoms'][0]['category_id'] = 'invented'
        with self.assertRaisesRegex(ValueError, 'invalid atomic'):
            self.records()
        self.ledger['group_decisions']['L0002']['atoms'][0]['category_id'] = 'F01'
        self.ledger['occurrence_decisions']['E99999'] = {'pending': 'unknown'}
        with self.assertRaisesRegex(ValueError, 'unknown occurrence'):
            self.records()

    def test_old_unresolved_requires_explicit_decision(self):
        self.ledger['group_decisions'].clear()
        with self.assertRaisesRegex(ValueError, 'missing explicit decision'):
            self.records()

    def test_changed_source_order_rejected(self):
        name = 'reason_merge_v1/merged_reason_evidence.jsonl'
        data = revision.rows(self.base / name)
        self.write_jsonl(name, list(reversed(data)))
        with self.assertRaisesRegex(ValueError, 'source snapshot mismatch'):
            self.records()

    def test_supported_and_pending_parts_both_preserved(self):
        self.ledger['occurrence_decisions']['E00002'] = {
            'atoms': [{'category_id': 'F01', 'label': '没有结果'}], 'pending': '其他部分证据不足'}
        self.ledger['occurrence_decisions']['E00003'] = {'atoms': [], 'pending': '表达问题待审'}
        ledger_path = self.base / 'decisions.json'
        self.write_json('decisions.json', self.ledger)
        output = self.base / 'export'
        summary = revision.export(self.base, ledger_path, output)
        self.assertEqual(summary['counts']['source_occurrences'], 3)
        self.assertEqual(summary['counts']['pending_occurrences'], 2)
        self.assertEqual(summary['counts']['pending_only_occurrences'], 1)
        pending = revision.rows(output / 'pending_evidence.jsonl')
        self.assertEqual(pending[0]['full_reason'], '败方没有结果，也没有文件。')
        self.assertTrue(pending[0]['atoms'])
        self.assertEqual(summary['old_issue_group_dispositions'], {'has_pending': 1})

    def test_synonym_conflicts_are_reported_without_overwriting_decisions(self):
        records = self.records()
        family = {'name': '检查两组', 'category_id': 'F12', 'group_ids': ['L0001', 'L0002']}
        before = copy.deepcopy(records)
        _, checks = revision.consistency_checks(records, [family])
        self.assertEqual(checks[0]['status'], 'conflict')
        self.assertEqual(records, before)

    def test_normalized_names_detect_conflict_but_ignore_duplicate_categories(self):
        rs = self.records()
        rs[1]['original_label'] = '步骤 不具体！'
        conflicts, _ = revision.consistency_checks(rs, [])
        self.assertEqual(len(conflicts), 1)
        rs[1]['atoms'] = [copy.deepcopy(rs[0]['atoms'][0]) for _ in range(2)]
        conflicts, _ = revision.consistency_checks(rs, [])
        self.assertFalse(conflicts)


if __name__ == '__main__':
    unittest.main()
