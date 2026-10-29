import contextlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ARENA = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ARENA))
import rejudge_pairs as replay


class RejudgeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.package = self.root / 'package'
        self.package.mkdir()
        self.out = self.root / 'out'
        self.build_package()

    def put(self, relative, value):
        path = self.package / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(replay.encoded(value))
        return path

    def build_package(self):
        task = {'task_id': 'task', 'turns': [{'idx': 1, 'user_message': 'Do the task', 'attachments': []}],
                'workspace_files': [], 'rubrics': {'review_status': 'reviewed',
                'turns': [{'turn_index': 1, 'checkpoints': [{'question': 'Was the task completed?'}]}]}}
        config = {'judge': {'criteria_mode': 'task_rubric'}, 'valid_outcomes': list(replay.VALID_OUTCOMES),
                  'render': {'trajectory_total_budget_chars': 60000}}
        template = '\n'.join('{' + p + '}' for p in replay.renderer.PLACEHOLDERS)
        self.put('reference/config.original.json', config)
        prompt_path = self.package / 'reference/judge_prompt.original.md'
        prompt_path.write_text(template)
        self.put('tasks_with_rubrics.jsonl', task)
        runs = {}
        for model in ('A', 'B'):
            record = {'task': {k: task[k] for k in ('task_id', 'turns', 'workspace_files')},
                      'run_status': 'completed', 'redaction': {'applied': True},
                      'turn_logs': [{'idx': 1, 'assistant_text': [model + ' answer'], 'workspace_diff': {}}],
                      'artifacts': {}, 'workspace_diff': {}}
            relative = 'trajectories/' + model + '/task.trajectory.json'
            path = self.put(relative, record)
            runs[model] = {'relative_path': relative, 'sha256': replay.digest(path.read_bytes())}
        pairs, checks = [], []
        for uid, a, b in [('u1', 'A', 'B'), ('u2', 'B', 'A')]:
            pair = {'uid': uid, 'task_id': 'task', 'question_id': 'task__' + uid, 'model_a': a, 'model_b': b,
                    'run_choice': {'a': runs[a], 'b': runs[b]}}
            pairs.append(pair)
            bundles = [replay.renderer.load_bundle(self.package / runs[m]['relative_path'], project_root=self.package)
                       for m in (a, b)]
            prompt = replay.renderer.build_payload(*bundles, task, config=config, template=template)['prompt']
            checks.append({'uid': uid, 'task_id': 'task', 'prompt_sha256': replay.digest(prompt.encode())})
        (self.package / 'pairs.jsonl').write_bytes(b''.join(replay.encoded(p) for p in pairs))
        (self.package / 'reference/payload_checksums.jsonl').write_bytes(b''.join(replay.encoded(c) for c in checks))
        self.template_hash = replay.digest(prompt_path.read_bytes())
        self.refresh_manifest()

    def refresh_manifest(self):
        files = [{'path': str(p.relative_to(self.package)), 'sha256': replay.digest(p.read_bytes()),
                  'bytes': p.stat().st_size} for p in self.package.rglob('*') if p.is_file() and p.name != 'manifest.json']
        self.put('manifest.json', {'counts': {'battles': 2, 'tasks': 1}, 'files': files,
                                  'prior_ruler': {'prompt_sha256': self.template_hash}})

    def args(self, *extra):
        return replay.parser().parse_args(['--dataset', str(self.package), '--out', str(self.out),
                                          '--env-file', str(self.root / 'missing.env'), '--workers', '1',
                                          '--max-retries', '0', *extra])

    def execute(self, *extra):
        return self.args('--execute', '--judge-model', 'strong-judge', *extra)

    def invoke(self, args):
        with contextlib.redirect_stdout(io.StringIO()):
            return replay.run(args)

    def response(self, content=None, finish_reason='stop'):
        return {'choices': [{'message': {'content': content or json.dumps({'result': 'A比B好', 'reason': 'A did better.'})},
                              'finish_reason': finish_reason}], 'usage': {'total_tokens': 12}}

    def environment(self):
        return patch.dict(os.environ, {'ARENA_JUDGE_BASE_URL': 'https://example.invalid/v1',
                                       'ARENA_JUDGE_API_KEY': 'test-example-credential'}, clear=False)

    def rubric_template(self):
        path = self.root / 'rubric_prompt.md'
        path.write_text('Rubric verdict prompt\n' + '\n'.join(
            '{' + p + '}' for p in replay.renderer.PLACEHOLDERS))
        return path

    def rubric_response(self, **changes):
        verdict = {'rubric_judgments': [{'turn_index': 1, 'rubrics': [{'rubric_index': 1,
                   'a': {'judgment': '是', 'evidence': 'A completed the requested task.'},
                   'b': {'judgment': '否', 'evidence': 'B did not deliver the requested result.'}}]}],
                   'evidence_sufficient': True, 'confidence': '高', 'result': 'A比B好',
                   'reason': '第1轮第1条：A完成交付，B缺少必要交付，因此A更好。'}
        verdict.update(changes)
        return self.response(json.dumps(verdict, ensure_ascii=False))

    def test_rubric_override_preserves_frozen_inputs_and_structured_results(self):
        template = self.rubric_template()
        before = {p: p.read_bytes() for p in self.package.rglob('*') if p.is_file()}
        original = replay.load_dataset(self.package)
        with self.environment(), patch.object(replay, 'call_judge', return_value=self.rubric_response()) as call:
            args = self.execute('--rubric-prompt-template', str(template))
            self.assertEqual(self.invoke(args), 0)
            self.assertEqual(call.call_count, 2)
            self.assertEqual(self.invoke(self.execute('--rubric-prompt-template', str(template))), 0)
            self.assertEqual(call.call_count, 2)
        result = replay.read_json(self.out / 'results/u1.json')
        self.assertEqual(result['rubric_judgments'][0]['rubrics'][0]['a']['judgment'], '是')
        self.assertNotIn('question', result['rubric_judgments'][0]['rubrics'][0])
        self.assertTrue(result['evidence_sufficient'])
        self.assertFalse(result['review_required'])
        self.assertEqual(result['ruler']['prompt_sha256'], replay.digest(template.read_bytes()))
        self.assertNotEqual(result['prompt_sha256'], original.rows[0]['prompt_sha256'])
        self.assertEqual((self.out / 'judge_prompt.md').read_bytes(), template.read_bytes())
        payload = replay.read_json(self.out / 'judge_payloads/u1.json')
        self.assertEqual(payload['expected_rubrics'], [{'turn_index': 1, 'rubric_indices': [1]}])
        self.assertTrue(payload['prompt'].startswith('Rubric verdict prompt'))
        self.assertEqual({p: p.read_bytes() for p in before}, before)

    def test_rubric_override_still_checks_original_prompt_hashes(self):
        template = self.rubric_template()
        checks = replay.read_rows(self.package / 'reference/payload_checksums.jsonl')
        checks[0]['prompt_sha256'] = '0' * 64
        (self.package / 'reference/payload_checksums.jsonl').write_bytes(
            b''.join(replay.encoded(row) for row in checks))
        self.refresh_manifest()
        with self.assertRaisesRegex(ValueError, 'complete prompt'):
            replay.load_dataset(self.package, rubric_prompt_template=template)

    def test_rubric_prompt_change_rejects_existing_output_without_modifying_it(self):
        template = self.rubric_template()
        with self.environment(), patch.object(replay, 'call_judge', return_value=self.rubric_response()):
            self.invoke(self.execute('--rubric-prompt-template', str(template), '--limit', '1'))
        before = {p: p.read_bytes() for p in self.out.rglob('*') if p.is_file()}
        template.write_text(template.read_text() + '\nchanged prompt')
        with self.assertRaisesRegex(ValueError, 'different dataset'):
            self.invoke(self.args('--rubric-prompt-template', str(template)))
        self.assertEqual({p: p.read_bytes() for p in before}, before)

    def test_rubric_incomplete_coverage_is_failed_and_can_resume(self):
        template = self.rubric_template()
        args = ['--rubric-prompt-template', str(template), '--limit', '1']
        with self.environment(), patch.object(replay, 'call_judge', return_value=self.rubric_response(rubric_judgments=[])):
            self.assertEqual(self.invoke(self.execute(*args)), 1)
        self.assertFalse((self.out / 'results/u1.json').exists())
        with self.environment(), patch.object(replay, 'call_judge', return_value=self.rubric_response()):
            self.assertEqual(self.invoke(self.execute(*args)), 0)
        self.assertEqual(len(list((self.out / 'attempts/u1').glob('*.json'))), 2)

    def test_evidence_insufficient_is_recorded_for_review(self):
        template = self.rubric_template()
        response = self.rubric_response(evidence_sufficient=False, confidence='低', result='A和B都不好',
            reason='证据不足，当前四分类结果仅为待复核的暂定记录，不代表已证实双方都不好。第1轮第1条缺少产出正文。')
        with self.environment(), patch.object(replay, 'call_judge', return_value=response):
            self.assertEqual(self.invoke(self.execute('--rubric-prompt-template', str(template))), 0)
        coverage = replay.read_json(self.out / 'coverage.json')
        self.assertTrue(coverage['complete'])
        self.assertEqual(coverage['review_required_uids'], ['u1', 'u2'])
        self.assertEqual(coverage['evidence_sufficient_count'], 0)

    def test_rubric_json_rejects_duplicate_keys_and_extra_text(self):
        expected = [{'turn_index': 1, 'rubric_indices': [1]}]
        content = self.rubric_response()['choices'][0]['message']['content']
        invalid = [content.replace('"confidence":', '"confidence":"低", "confidence":', 1),
                   '```json\n' + content + '\n```']
        for text in invalid:
            with self.subTest(text=text[:40]), self.assertRaises(ValueError):
                replay.parse_verdict_response(self.response(text), expected_rubrics=expected)

    def test_tampered_structured_cache_is_rejected(self):
        template = self.rubric_template()
        with self.environment(), patch.object(replay, 'call_judge', return_value=self.rubric_response()):
            self.invoke(self.execute('--rubric-prompt-template', str(template), '--limit', '1'))
        path = self.out / 'results/u1.json'
        result = replay.read_json(path)
        result['rubric_judgments'][0]['rubrics'][0]['a']['judgment'] = '否'
        path.write_bytes(replay.encoded(result))
        with self.environment(), patch.object(replay, 'call_judge') as call:
            with self.assertRaisesRegex(ValueError, 'cached rubric'):
                self.invoke(self.execute('--rubric-prompt-template', str(template)))
            call.assert_not_called()

    def test_dry_run_preserves_pairs_and_never_calls_network(self):
        with patch.object(replay.urllib.request, 'urlopen', side_effect=AssertionError('network')):
            self.assertEqual(self.invoke(self.args()), 0)
        payload = replay.read_json(self.out / 'judge_payloads/u2.json')
        self.assertEqual((payload['uid'], payload['model_a'], payload['model_b']), ('u2', 'B', 'A'))
        self.assertNotIn('outcome', payload)
        self.assertFalse((self.out / 'run_manifest.json').exists())
        self.assertFalse(list(self.out.rglob('*.sqlite')))

    def test_request_shape_and_limit_then_resume(self):
        captured = []

        def fake_urlopen(request, timeout):
            captured.append(json.loads(request.data))
            return contextlib.closing(io.BytesIO(json.dumps(self.response()).encode()))

        with self.environment(), patch.object(replay.urllib.request, 'urlopen', side_effect=fake_urlopen):
            self.assertEqual(self.invoke(self.execute('--limit', '1')), 0)
            self.assertEqual(len(captured), 1)
            self.assertEqual(self.invoke(self.execute()), 0)
            self.assertEqual(len(captured), 2)
            self.assertEqual(self.invoke(self.execute()), 0)
            self.assertEqual(len(captured), 2)
        for body in captured:
            self.assertEqual(set(body), {'model', 'messages', 'temperature'})
            self.assertEqual(body['temperature'], 0)
            self.assertEqual(body['model'], 'strong-judge')
            self.assertEqual([m['role'] for m in body['messages']], ['user'])
        self.assertTrue(replay.read_json(self.out / 'coverage.json')['complete'])
        self.assertEqual(len(replay.read_rows(self.out / 'battles.jsonl')), 2)
        self.assertFalse(list(self.out.rglob('*leaderboard*')))

    def test_changed_model_or_endpoint_does_not_modify_prior_audit(self):
        with self.environment(), patch.object(replay, 'call_judge', return_value=self.response()):
            self.invoke(self.execute('--limit', '1'))
            before = (self.out / 'preflight.json').read_bytes()
            args = self.execute()
            args.judge_model = 'other-judge'
            with self.assertRaisesRegex(ValueError, 'different inputs'):
                self.invoke(args)
            with patch.dict(os.environ, {'ARENA_JUDGE_BASE_URL': 'https://other.invalid/v1'}):
                with self.assertRaisesRegex(ValueError, 'different inputs'):
                    self.invoke(self.execute())
        self.assertEqual((self.out / 'preflight.json').read_bytes(), before)

    def test_hash_and_prompt_drift_fail_closed(self):
        path = self.package / 'trajectories/A/task.trajectory.json'
        path.write_bytes(path.read_bytes() + b' ')
        with self.assertRaisesRegex(ValueError, 'hash or size'):
            replay.load_dataset(self.package)
        self.refresh_manifest()
        pairs = replay.read_rows(self.package / 'pairs.jsonl')
        pairs[0]['run_choice']['a']['sha256'] = replay.digest(path.read_bytes())
        pairs[1]['run_choice']['b']['sha256'] = replay.digest(path.read_bytes())
        (self.package / 'pairs.jsonl').write_bytes(b''.join(replay.encoded(p) for p in pairs))
        checks_path = self.package / 'reference/payload_checksums.jsonl'
        checks = replay.read_rows(checks_path)
        checks[0]['prompt_sha256'] = '0' * 64
        checks_path.write_bytes(b''.join(replay.encoded(c) for c in checks))
        self.refresh_manifest()
        with self.assertRaisesRegex(ValueError, 'complete prompt'):
            replay.load_dataset(self.package)

    def test_invalid_response_retry_redacts_credentials(self):
        key = 'test-example-credential'
        responses = [self.response('invalid ' + key), self.response()]
        args = self.execute('--limit', '1', '--max-retries', '1')
        with self.environment(), patch.object(replay, 'call_judge', side_effect=responses) as call, \
                patch.object(replay.time, 'sleep'):
            self.assertEqual(self.invoke(args), 0)
            self.assertEqual(call.call_count, 2)
        self.assertEqual(len(list((self.out / 'attempts/u1').glob('*.json'))), 2)
        for path in self.out.rglob('*'):
            if path.is_file():
                self.assertNotIn(key.encode(), path.read_bytes())

    def test_failed_result_remains_pending_and_resumes(self):
        with self.environment(), patch.object(replay, 'call_judge', side_effect=TimeoutError('private data')):
            self.assertEqual(self.invoke(self.execute('--limit', '1')), 1)
        self.assertFalse((self.out / 'results/u1.json').exists())
        with self.environment(), patch.object(replay, 'call_judge', return_value=self.response()):
            self.assertEqual(self.invoke(self.execute('--limit', '1')), 0)
        self.assertEqual(len(list((self.out / 'attempts/u1').glob('*.json'))), 2)

    def test_truncated_or_empty_reason_is_not_accepted(self):
        for response in (self.response(finish_reason='length'),
                         self.response(json.dumps({'result': 'A比B好', 'reason': ''}))):
            with self.assertRaises(ValueError):
                replay.parse_response(response)

    def test_different_dataset_dry_run_cannot_overwrite_audit(self):
        self.invoke(self.args())
        before = (self.out / 'judge_payloads/u1.json').read_bytes()
        checks_path = self.package / 'reference/payload_checksums.jsonl'
        checks_path.write_bytes(checks_path.read_bytes() + b'\n')
        self.refresh_manifest()
        with self.assertRaisesRegex(ValueError, 'different dataset'):
            self.invoke(self.args())
        self.assertEqual((self.out / 'judge_payloads/u1.json').read_bytes(), before)


if __name__ == '__main__':
    unittest.main()
