"""用假 E2B 验证公共 runner 的多 harness 调度、附件、失败和脱敏。"""

import contextlib
import io
import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

fake = types.ModuleType('create_eval_sandbox')
fake.DEFAULT_PATH = '/bin'
fake.ROOT = Path('/tmp/eval-harness-test')
fake.create_sandbox = lambda: None
fake.run = lambda *a, **k: None
sys.modules.setdefault('create_eval_sandbox', fake)

import run_task_eval as target  # noqa: E402
from harness_client import HarnessTimeoutError  # noqa: E402


class RunnerHarnessTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.files = {}
        self.calls = []
        self.sandbox = types.SimpleNamespace(
            sandbox_id='fake-sandbox',
            files=types.SimpleNamespace(write=self.write),
            kill=lambda: None,
        )
        self.task = {
            'task_id': 'multi-harness',
            'workspace_files': [
                {'path': 'initial.txt', 'content': '初始'},
                {'path': 'later.txt', 'content': '后续附件'},
            ],
            'turns': [
                {'idx': 1, 'user_message': '第一轮'},
                {
                    'idx': 2,
                    'user_message': '第二轮',
                    'attachments': ['later.txt'],
                },
            ],
            'expected_artifacts': ['不能提前泄漏给 Agent 的答案'],
        }

    def write(self, path, data):
        self.files[path] = data

    def fake_client(self, fail_second=False):
        test = self

        class Client:
            def __init__(self, sandbox, name, model, workdir, envs, run):
                self.session = {'id': 'native-session'}
                self.messages = []
                self.workdir = workdir
                self.raw_turns = []

            def prepare(self):
                return self.session

            def send(self, idx, msg, timeout):
                test.calls.append((idx, msg, self.session['id']))
                test.assertNotIn('expected_artifacts', msg)
                test.assertNotIn('答案', msg)
                attachment = self.workdir + '/later.txt'
                test.assertEqual(attachment in test.files, idx == 2)
                if idx == 1:
                    test.assertNotIn('第二轮', msg)
                self.messages.append(
                    {
                        'info': {'id': f'u-{idx}', 'role': 'user'},
                        'parts': [{'type': 'text', 'text': msg}],
                    }
                )
                self.messages.append(
                    {
                        'info': {
                            'id': f'a-{idx}',
                            'role': 'assistant',
                            'finish': 'stop',
                        },
                        'parts': [{'type': 'text', 'text': f'完成 {idx}'}],
                    }
                )
                if fail_second and idx == 2:
                    raise HarnessTimeoutError('模拟超时')

            def save_raw(self, path, writer):
                writer(path, {'raw': 'opaque-harness-test-secret'})

        return Client

    def invoke(self, fail_second=False, sandbox_factory=None):
        diff = {'created': [], 'modified': [], 'deleted': []}
        with (
            patch.dict(
                os.environ,
                {
                    'EVAL_HARNESS': 'codex',
                    'EVAL_LLM_MODEL': 'model',
                    'EVAL_LLM_BASE_URL': 'http://api/v1',
                    'EVAL_LLM_API_KEY': 'opaque-harness-test-secret',
                    'E2B_MODEL_RELAY': '0',
                },
            ),
            patch.object(target, 'ROOT', self.root / 'sandbox-image'),
            patch.object(
                target, 'HarnessClient', self.fake_client(fail_second)
            ),
            patch.object(
                target, 'create_sandbox', return_value=self.sandbox
            ) as default_factory,
            patch.object(target, 'run'),
            patch.object(
                target, 'capture_turn_workspace', return_value=(None, diff, {})
            ),
            patch.object(
                target, 'download_workspace_artifacts', return_value=({}, diff)
            ),
            patch.object(target, 'safe_remote_read', return_value=None),
            patch.object(
                target,
                'start_serve',
                side_effect=AssertionError('不应启动 OpenCode'),
            ),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            result = target.run_one_task(
                self.task,
                self.root / 'output',
                force=False,
                turn_wait_s=20,
                keep_sandbox=False,
                sandbox_factory=sandbox_factory,
            )
            if sandbox_factory is not None:
                default_factory.assert_not_called()
            return result

    def test_shared_session_withholds_later_attachments_and_redacts_raw(self):
        result = self.invoke()
        data = json.loads(Path(result['path']).read_text())
        self.assertEqual(data['schema_version'], 'sandbox_trajectory.v1')
        self.assertEqual(data['harness']['name'], 'codex')
        self.assertEqual(len(data['turn_logs']), 2)
        self.assertEqual(len(data['messages']), 4)
        self.assertEqual([c[2] for c in self.calls], ['native-session'] * 2)
        self.assertNotIn(
            'opaque-harness-test-secret',
            Path(data['harness_raw_path']).read_text(),
        )
        self.assertTrue(self.invoke()['skipped'])

    def test_local_factory_does_not_create_cloud_or_reuse_cloud_result(self):
        cloud = json.loads(Path(self.invoke()['path']).read_text())
        self.files.clear()
        self.calls.clear()
        self.sandbox.probe_network = lambda: 'NETWORK_PROBE=blocked'

        def factory():
            return self.sandbox

        factory.backend = 'docker'
        result = self.invoke(sandbox_factory=factory)
        self.assertFalse(result.get('skipped'))
        local = json.loads(Path(result['path']).read_text())
        self.assertEqual(local['sandbox']['backend'], 'docker')
        self.assertNotEqual(local['run_identity'], cloud['run_identity'])

    def test_failure_retains_completed_turns_and_partial_messages(self):
        with self.assertRaises(target.TaskRunFailed) as raised:
            self.invoke(fail_second=True)
        self.assertTrue(raised.exception.timed_out)
        data = json.loads(raised.exception.failure_path.read_text())
        self.assertEqual(len(data['completed_turns']), 1)
        self.assertEqual(len(data['partial_messages']), 4)
        self.assertTrue(Path(data['harness_raw_path']).is_file())


if __name__ == '__main__':
    unittest.main()
