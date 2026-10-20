import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import merge_reason_labels as module


class MergeTests(unittest.TestCase):
    def candidates(self):
        return [
            {'label': '未产出工作区文件', 'count': 2, 'uids': ['u1', 'u2'], 'examples': []},
            {'label': '没有生成工作区文件', 'count': 2, 'uids': ['u2', 'u3'], 'examples': []},
        ]

    def test_validates_label_mapping_covers_batch_and_has_canonical_label(self):
        answer={'items':[{'label':'未产出工作区文件','canonical_label':'未生成要求的工作区文件','reason':'同义'},
                         {'label':'没有生成工作区文件','canonical_label':'未生成要求的工作区文件','reason':'同义'}]}
        checked=module.validate_mapping(answer,self.candidates())
        self.assertEqual(len(checked['items']),2)
        with self.assertRaises(ValueError):
            module.validate_mapping({'items':[{'label':'未产出工作区文件','canonical_label':'x','reason':'x'}]},self.candidates())

    def test_validates_mapping_when_label_only_differs_in_spacing_or_unicode_form(self):
        batch=[{'label':'未产出工作区文件','count':1,'uids':['u1'],'examples':[]}]
        answer={'items':[{'label':'未 产出工作区文件','canonical_label':'未生成文件','reason':'同义'}]}
        checked=module.validate_mapping(answer,batch)
        self.assertEqual(checked['items'][0]['label'],'未产出工作区文件')

    def test_aggregate_deduplicates_same_uid_per_canonical_reason(self):
        candidates=[
            {'label':'a','count':2,'uids':['u1','u2'],'examples':[]},
            {'label':'b','count':2,'uids':['u2','u3'],'examples':[]},
        ]
        mappings={'a':'文件未生成','b':'文件未生成'}
        out=module.aggregate_candidates(candidates,mappings)
        self.assertEqual(out[0]['canonical_label'],'文件未生成')
        self.assertEqual(out[0]['mention_count'],3)
        self.assertEqual(out[0]['uids'],['u1','u2','u3'])

    def test_prepare_batches_are_deterministic(self):
        batches=module.make_batches(self.candidates(),1)
        self.assertEqual([[x['label'] for x in b] for b in batches], [['未产出工作区文件'],['没有生成工作区文件']])

    def test_id_mapping_does_not_require_judge_to_copy_labels(self):
        answer = {'items': [{'id': 'L0001', 'canonical_label': '文件未生成'},
                            {'id': 'L0002', 'canonical_label': '文件未生成'}]}
        checked = module.validate_id_mapping(answer, self.candidates())
        self.assertEqual([x['label'] for x in checked['items']],
                         [x['label'] for x in self.candidates()])
        answer['items'][1]['id'] = 'L0001'
        with self.assertRaises(ValueError):
            module.validate_id_mapping(answer, self.candidates())

    def test_global_groups_union_uids_and_keep_unmerged_singletons(self):
        candidates = self.candidates() + [
            {'label': '计算错误', 'uids': ['u1'], 'count': 1, 'examples': []}]
        answer = {'groups': [{'canonical_label': '文件未生成',
                              'member_ids': ['C0001', 'C0002']}]}
        mapping = module.validate_global_groups(answer, candidates)
        result = module.aggregate_candidates(candidates, mapping)
        self.assertEqual(result[0]['mention_count'], 3)
        self.assertEqual(result[1]['canonical_label'], '计算错误')
        answer['groups'].append({'canonical_label': '重复', 'member_ids': ['C0001', 'C0003']})
        with self.assertRaises(ValueError):
            module.validate_global_groups(answer, candidates)

    def test_composed_mapping_counts_battles_not_label_mentions(self):
        candidates = self.candidates()
        initial = {candidates[0]['label']: '未生成文件', candidates[1]['label']: '未落地文件'}
        final = {'未生成文件': '未交付文件', '未落地文件': '未交付文件'}
        combined = module.compose_mapping(initial, final)
        source = {uid: {'uid': uid, 'task_id': 't', 'loser_model': 'A', 'reason': 'why'}
                  for uid in ['u1', 'u2', 'u3', 'u4']}
        report = module.frequency_report(candidates, combined, source)
        group = report['groups'][0]
        self.assertEqual(group['mention_count'], 3)
        self.assertEqual(group['rate'], .75)
        self.assertEqual(report['denominator'], 4)

    def test_global_name_must_not_silently_merge_a_singleton(self):
        candidates = self.candidates() + [
            {'label': '计算错误', 'uids': ['u1'], 'count': 1, 'examples': []}]
        answer = {'groups': [{'canonical_label': '计算错误',
                              'member_ids': ['C0001', 'C0002']}]}
        with self.assertRaises(ValueError):
            module.validate_global_groups(answer, candidates)

    def test_semantic_review_changes_only_explicit_members(self):
        groups = [{'id': 'G0001', 'canonical_label': '未生成文件', 'members': [
            {'id': 'R00001', 'label': '没有生成文件'},
            {'id': 'R00002', 'label': '文件生成但损坏'}]}]
        answer = {'reviewed_groups': ['G0001'], 'corrections': [
            {'id': 'R00002', 'canonical_label': '生成的文件损坏', 'reason': '文件已经生成'}]}
        changes = module.validate_review(answer, groups)
        self.assertEqual(changes, {'文件生成但损坏': '生成的文件损坏'})
        answer['reviewed_groups'] = []
        with self.assertRaises(ValueError):
            module.validate_review(answer, groups)

    def test_global_export_preserves_empty_record_denominator_and_evidence(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            discovery, output = root / 'discovery', root / 'merge'
            discovery.mkdir()
            rows = [{'uid': 'u1', 'task_id': 't', 'model_a': 'A', 'model_b': 'B',
                     'loser_model': 'B', 'reason': 'file missing'},
                    {'uid': 'u2', 'task_id': 't2', 'model_a': 'A', 'model_b': 'B',
                     'loser_model': 'B', 'reason': 'no specific fault'}]
            (discovery / 'input.json').write_text(json.dumps(rows))
            (discovery / 'manifest.json').write_text(json.dumps({'batches': [
                {'input': 'input.json', 'result': 'result.json'}]}))
            (discovery / 'result.json').write_text(json.dumps({'status': 'ok', 'result': {'items': [
                {'uid': 'u1', 'reasons': [{'label': 'a', 'quote': 'file missing'},
                                          {'label': 'b', 'quote': 'missing'}]},
                {'uid': 'u2', 'reasons': []}]}}))
            candidates = [{'label': l, 'uids': ['u1'], 'count': 1, 'examples': []} for l in ('a', 'b')]
            manifest = module.write_batch_files(candidates, output)
            entry = manifest['batches'][0]
            (output / entry['result']).write_text(json.dumps({'status': 'ok',
                'prompt_sha256': entry['prompt_sha256'], 'result': {'items': [
                    {'label': 'a', 'canonical_label': 'x'}, {'label': 'b', 'canonical_label': 'y'}]}}))
            cfg = root / 'config.json'
            cfg.write_text(json.dumps({'judge': {'model': 'offline-fixture'}}))
            def judge(directory, stem, prompt, config, validator):
                return validator({'groups': [{'canonical_label': 'file missing',
                                             'member_ids': ['C0001', 'C0002']}]})
            with patch.object(module, '_request_json', side_effect=judge):
                report = module.global_merge(output, discovery, cfg, run=True)
            self.assertEqual(report['denominator'], 2)
            self.assertEqual(report['groups'][0]['mention_count'], 1)
            self.assertEqual(report['groups'][0]['rate'], .5)
            evidence = [json.loads(x) for x in (output / 'merged_reason_evidence.jsonl').read_text().splitlines()]
            self.assertEqual(len(evidence), 2)
            self.assertTrue(all(x['canonical_label'] == 'file missing' for x in evidence))
            self.assertTrue((output / 'merged_reason_frequency.csv').is_file())
            mapping = {'Authorization header incomplete': 'missing request header'}
            module.write_mapping(output / 'mapping.json', mapping)
            stored = json.loads((output / 'mapping.json').read_text())
            self.assertEqual(stored['items'][0]['label'], 'Authorization header incomplete')
            self.assertEqual(stored['items'][0]['canonical_label'], 'missing request header')

    def test_global_request_resumes_validated_results_and_rejects_drift(self):
        cfg = {'judge': {'model': 'test', 'base_url_env': 'MERGE_TEST_URL',
                         'api_key_env': 'MERGE_TEST_KEY'}}
        response = {'content': '{"items":[]}', 'usage': {'total_tokens': 1}}
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp)
            with patch.dict(module.os.environ, {'MERGE_TEST_URL': 'http://test.invalid',
                                                 'MERGE_TEST_KEY': 'opaque-merge-test-secret'}):
                with patch.object(module, 'call_judge', return_value=response):
                    result = module._request_json(out, 'batch', 'prompt', cfg, lambda x: x)
                    self.assertEqual(result, {'items': []})
                with patch.object(module, 'call_judge', side_effect=AssertionError('cache missed')):
                    result = module._request_json(out, 'batch', 'prompt', cfg, lambda x: x)
                    self.assertEqual(result, {'items': []})
                    with self.assertRaises(ValueError):
                        module._request_json(out, 'batch', 'changed prompt', cfg, lambda x: x)
                saved = (out / 'batch.result.json').read_text()
                self.assertNotIn('opaque-merge-test-secret', saved)

    def test_failed_request_does_not_archive_exception_text(self):
        cfg = {'judge': {'model': 'test', 'base_url_env': 'MERGE_TEST_URL', 'api_key_env': 'MERGE_TEST_KEY'}}
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp)
            with patch.dict(module.os.environ, {'MERGE_TEST_URL': 'http://test.invalid', 'MERGE_TEST_KEY': 'key'}), \
                 patch.object(module, 'call_judge', side_effect=RuntimeError('sensitive-response-body')):
                with self.assertRaises(ValueError):
                    module._request_json(out, 'batch', 'prompt', cfg, lambda x: x)
            self.assertNotIn('sensitive-response-body', (out / 'batch.result.json').read_text())
