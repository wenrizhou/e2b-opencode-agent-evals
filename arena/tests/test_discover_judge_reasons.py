import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import discover_judge_reasons as module


class DiscoveryTests(unittest.TestCase):
    def rows(self, count=5):
        return [{'uid': f'u{i}', 'loser_model': 'A', 'reason': f'第{i}条理由'} for i in range(count)]

    def test_batches_are_deterministic_and_cover_each_row_once(self):
        batches = module.make_batches(self.rows(5), 2)
        self.assertEqual([[r['uid'] for r in batch] for batch in batches],
                         [['u0', 'u1'], ['u2', 'u3'], ['u4']])

    def test_validates_every_uid_and_verbatim_quote(self):
        batch = self.rows(2)
        answer = {'items': [
            {'uid': 'u0', 'reasons': [{'label': '未完成', 'quote': '第0条理由'}]},
            {'uid': 'u1', 'reasons': []},
        ]}
        checked = module.validate_result(answer, batch)
        self.assertEqual(checked['items'][0]['uid'], 'u0')
        bad = {'items': [{'uid': 'u0', 'reasons': [{'label': '编造', 'quote': '不存在'}]},
                         {'uid': 'u1', 'reasons': []}]}
        with self.assertRaises(ValueError):
            module.validate_result(bad, batch)

    def test_recovers_verbatim_quote_when_only_unicode_spacing_differs(self):
        batch = [{'uid': 'u0', 'loser_model': 'A', 'reason': '文件“没有生成”且内容不完整。'}]
        answer = {'items': [{'uid': 'u0', 'reasons': [
            {'label': '交付物问题', 'quote': '文件"没有生成" 且内容不完整。'}]}]}
        checked = module.validate_result(answer, batch)
        self.assertEqual(checked['items'][0]['reasons'][0]['quote'], '文件“没有生成”且内容不完整。')

    def test_rejects_missing_or_duplicate_batch_items(self):
        batch = self.rows(2)
        with self.assertRaises(ValueError):
            module.validate_result({'items': [{'uid': 'u0', 'reasons': []}]}, batch)
        with self.assertRaises(ValueError):
            module.validate_result({'items': [{'uid': 'u0', 'reasons': []},
                                              {'uid': 'u0', 'reasons': []}]}, batch)

    def test_run_batches_can_process_multiple_pending_batches(self):
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp)
            rows = self.rows(3)
            module.write_batch_files(rows, out, batch_size=1)
            config = out / 'config.json'
            config.write_text(json.dumps({'judge': {'model': 'j', 'base_url_env': 'TEST_BASE',
                                                     'api_key_env': 'TEST_KEY', 'timeout': 1,
                                                     'max_retries': 0}}))
            response = {'content': json.dumps({'items': [
                {'uid': 'u0', 'reasons': [{'label': '原因', 'quote': '第0条理由'}]}]})}
            def fake_call(prompt, cfg, base_url, api_key):
                uid = next(row['uid'] for row in rows if row['uid'] in prompt)
                return {'content': json.dumps({'items': [{'uid': uid, 'reasons': [
                    {'label': '原因', 'quote': next(row['reason'] for row in rows if row['uid'] == uid)}]}]})}
            with patch.dict(module.os.environ, {'TEST_BASE': 'https://example.invalid', 'TEST_KEY': 'x'}), \
                 patch.object(module, 'call_judge', side_effect=fake_call):
                submitted, failed = module.run_batches(out, config, workers=2)
            self.assertEqual((submitted, failed), (3, 0))
            self.assertEqual(len(list(out.glob('batch_*.result.json'))), 3)

    def test_resume_manifest_is_written_without_response_or_credentials(self):
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp)
            module.write_batch_files(self.rows(3), out, batch_size=2)
            self.assertTrue((out / 'batch_0001.prompt.txt').exists())
            manifest = json.loads((out / 'manifest.json').read_text())
            self.assertEqual(manifest['batch_count'], 2)
            self.assertNotIn('api_key', json.dumps(manifest))
