import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import summarize_reason_taxonomy as module


class TaxonomyTests(unittest.TestCase):
    def config(self):
        return {'model': 'judge', 'timeout': 1, 'max_retries': 0, 'max_tokens': 100}

    def test_review_requires_complete_unique_label_coverage(self):
        valid = {'items': [
            {'id': 'L1', 'status': 'fit', 'category_id': 'P01', 'note': ''},
            {'id': 'L2', 'status': 'compound', 'category_id': None, 'note': 'two problems'},
        ]}
        module.validate_review(valid, ['L1', 'L2'], {'P01'})
        for items in (valid['items'][:1], valid['items'] + valid['items'][:1],
                      [{'id': 'L3', 'status': 'fit', 'category_id': 'P01'}]):
            with self.assertRaises(ValueError):
                module.validate_review({'items': items}, ['L1', 'L2'], {'P01'})

    def test_unresolved_labels_cannot_be_force_mapped(self):
        for item in ({'id': 'L1', 'status': 'uncovered', 'category_id': 'P01', 'note': 'unknown'},
                     {'id': 'L1', 'status': 'fit', 'category_id': 'P99', 'note': ''}):
            with self.assertRaises(ValueError):
                module.validate_review({'items': [item]}, ['L1'], {'P01'})

    def test_taxonomy_cannot_invent_example_ids(self):
        value = {'categories': [{'id': 'P01', 'name': '交付物不可用', 'definition': '已有成果无法使用',
                                 'include': '文件损坏', 'exclude': '未交付', 'example_label_ids': ['L99']}],
                 'rationale': 'reason', 'boundaries': 'boundary', 'limitations': 'limit'}
        with self.assertRaises(ValueError):
            module.validate_taxonomy(value, {'L1': {}})

    def test_resume_reuses_success_and_binds_model_endpoint_and_prompt(self):
        with tempfile.TemporaryDirectory() as temp:
            calls = []
            def fake(prompt, *args):
                calls.append(prompt)
                return {'content': '明确败因及其证据。' * 60}
            out = Path(temp)
            jobs = [('batch_001', 'input', module.markdown_result)]
            first = module.Runner(out, self.config(), 'https://example.invalid', 'dummy', True, caller=fake)
            first.stage(jobs, 1)
            second = module.Runner(out, self.config(), 'https://example.invalid', 'dummy', True, caller=fake)
            second.stage(jobs, 1)
            self.assertEqual(len(calls), 1)
            for base, cfg, prompt in (
                ('https://different.invalid', self.config(), 'input'),
                ('https://example.invalid', {**self.config(), 'model': 'other'}, 'input'),
                ('https://example.invalid', self.config(), 'changed'),
            ):
                runner = module.Runner(out, cfg, base, 'dummy', True, caller=fake)
                with self.assertRaises(ValueError):
                    runner.stage([('batch_001', prompt, module.markdown_result)], 1)

    def test_limit_and_failed_attempt_history(self):
        with tempfile.TemporaryDirectory() as temp:
            def fail(*args):
                raise RuntimeError('untrusted transport details must not persist')
            out = Path(temp)
            jobs = [(f'batch_{i:03d}', 'input', module.markdown_result) for i in range(2)]
            runner = module.Runner(out, self.config(), 'https://example.invalid', 'dummy', True, 1, fail)
            runner.stage(jobs, 2)
            self.assertEqual((runner.submitted, runner.failed), (1, 1))
            saved = list((out / 'attempts').glob('*.json'))
            self.assertEqual(len(saved), 1)
            self.assertNotIn('untrusted transport', saved[0].read_text())
            retry = module.Runner(out, self.config(), 'https://example.invalid', 'dummy', True, 1,
                                  lambda *a: {'content': '明确败因及其证据。' * 60})
            retry.stage(jobs, 1)
            self.assertEqual(len(list((out / 'attempts').glob('*.json'))), 2)

    def test_rejects_truncated_api_responses(self):
        payload = {'choices': [{'finish_reason': 'length', 'message': {'content': 'partial'}}]}
        class Response:
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def read(self): return json.dumps(payload).encode()
        with patch.object(module.urllib.request, 'urlopen', return_value=Response()):
            with self.assertRaises(ValueError):
                module.api_call('input', self.config(), 'https://example.invalid', 'dummy')

    def prepared_inputs(self, root):
        rows = [{'id': 'L1', 'label': '文件未生成'}, {'id': 'L2', 'label': '文件损坏'}]
        lines = [json.dumps(row, ensure_ascii=False, separators=(',', ':')) for row in rows]
        (root / 'labels.jsonl').write_text('\n'.join(lines) + '\n')
        entries = []
        for i, line in enumerate(lines, 1):
            prompt = 'Batch proposal\n' + line
            name = f'batch_{i:03d}.txt'
            (root / name).write_text(prompt)
            entries.append({'file': name, 'request_sha256': module.sha(prompt),
                            'label_ids': [rows[i-1]['id']], 'label_count': 1})
        (root / 'batch_manifest.json').write_text(json.dumps({
            'prompt_sha256': module.sha(module.PROMPT.read_bytes()),
            'label_count': 2, 'batches': entries}))

    def test_manifest_cannot_silently_use_changed_label_evidence(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            self.prepared_inputs(root)
            module.load_inputs(root)
            path = root / 'labels.jsonl'
            path.write_text(path.read_text().replace('文件损坏', '预算错误'))
            with self.assertRaises(ValueError):
                module.load_inputs(root)

    def test_all_stages_and_second_run_make_no_duplicate_calls(self):
        taxonomy = {'categories': [{'id': 'P01', 'name': '交付缺失或不可用',
            'definition': '交付问题', 'include': '未生成和损坏', 'exclude': '计算错误',
            'example_label_ids': ['L1', 'L2']}],
            'rationale': '测试', 'boundaries': '测试边界', 'limitations': '候选分类'}
        calls = []
        class Response:
            def __init__(self, content): self.content = content
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def read(self):
                return json.dumps({'choices': [{'finish_reason': 'stop',
                    'message': {'content': self.content}}]}).encode()
        def fake_urlopen(request, **kwargs):
            prompt = json.loads(request.data)['messages'][0]['content']
            calls.append(prompt)
            if prompt.startswith('Batch proposal'):
                return Response('明确的败因描述与来源依据。' * 40)
            if prompt.startswith('你在复核'):
                data = json.loads(prompt.split('本次输入：\n', 1)[1])
                return Response(json.dumps({'items': [{'id': r['id'], 'status': 'fit',
                    'category_id': 'P01', 'note': ''} for r in data['labels']]}))
            return Response(json.dumps(taxonomy))
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            self.prepared_inputs(root)
            out = root / 'out'
            args = ['--input-dir', str(root), '--out-dir', str(out), '--run', '--workers', '2']
            with patch.object(module, 'load_config', return_value={'judge': self.config()}), \
                 patch.object(module, 'resolve_credentials', return_value=('https://example.invalid', 'dummy')), \
                 patch.object(module.urllib.request, 'urlopen', side_effect=fake_urlopen):
                self.assertEqual(module.main(args), 0)
                self.assertEqual(len(calls), 5)
                self.assertEqual(module.main(args), 0)
                self.assertEqual(len(calls), 5)
            result = json.loads((out / 'taxonomy_candidate.json').read_text())
            self.assertEqual(result['status'], 'candidate_review_complete')
            self.assertEqual(result['reviewed_label_count'], 2)


if __name__ == '__main__':
    unittest.main()
