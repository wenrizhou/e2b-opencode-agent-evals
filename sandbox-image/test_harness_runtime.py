"""验证跨格式工具关联、轮次增量、模型路由和原生会话续接。"""

import importlib.util
import json
import os
import tempfile
import unittest
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import harness_worker as worker
from harness_client import HarnessClient, HarnessTimeoutError
from harness_runtime import atif_messages, dsh_steps, run_identity


def sample_steps():
    return [
        {'source': 'user', 'message': '请读取文件'},
        {
            'source': 'agent',
            'message': '读取中',
            'metrics': {'prompt_tokens': 11, 'completion_tokens': 3},
            'tool_calls': [
                {
                    'tool_call_id': 'call-1',
                    'function_name': 'read_file',
                    'arguments': {'path': 'input.txt'},
                }
            ],
        },
        {
            'source': 'agent',
            'message': '已经读完',
            'observation': {
                'results': [
                    {
                        'source_call_id': 'call-1',
                        'content': '文件内容',
                    }
                ]
            },
        },
    ]


class HarnessRuntimeTest(unittest.TestCase):
    def test_common_messages_can_be_scored_without_schema_changes(self):
        path = Path(__file__).resolve().parents[1] / 'scoring/normalize.py'
        spec = importlib.util.spec_from_file_location(
            'harness_normalize', path
        )
        normalize = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(normalize)
        raw = {
            'schema_version': 'sandbox_trajectory.v1',
            'session': {'id': 'example-session'},
            'model': {'model_id': 'example-model'},
            'task': {'task_id': 'example-task'},
            'messages': atif_messages({'steps': sample_steps()}, 1),
        }
        transcript = normalize.normalize(raw)
        events = transcript['events']
        call = next(e for e in events if e['type'] == 'tool_call')
        result = next(e for e in events if e['type'] == 'tool_result')
        self.assertEqual(call['arguments'], {'path': 'input.txt'})
        self.assertEqual(result['result'], '文件内容')
        self.assertEqual(transcript['end_reason'], 'completed')
        self.assertEqual(transcript['efficiency']['tokens_total'], 14)

    def test_claude_conversion_keeps_sequential_ids_after_skipped_event(self):
        def step(event, index):
            if event == 'orphan':
                raise ValueError('Tool call event missing call_id')
            return {'step_id': index, 'message': event}

        agent = SimpleNamespace(
            _convert_event_to_step=step,
            _get_session_dir=lambda: Path('/saved-session'),
        )

        def convert(_directory):
            steps = []
            for index, event in enumerate(('first', 'orphan', 'last'), 1):
                try:
                    steps.append(agent._convert_event_to_step(event, index))
                except ValueError:
                    continue
            return SimpleNamespace(to_json_dict=lambda: {'steps': steps})

        agent._convert_events_to_trajectory = convert
        result = worker.claude_trajectory(agent)
        self.assertEqual([s['step_id'] for s in result['steps']], [1, 2])
        self.assertEqual(result['steps'][-1]['message'], 'last')
        self.assertEqual(len(result['extra']['conversion_warnings']), 1)
        self.assertIs(agent._convert_event_to_step, step)

    def test_dsh_resume_requires_matching_live_session(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with self.assertRaisesRegex(RuntimeError, '进程缺失'):
                worker.require_dsh_session(root, 'current-session')
            ready = root / 'dsh-server/ready.json'
            ready.parent.mkdir()
            ready.write_text(json.dumps({
                'pid': 42, 'session_id': 'another-session',
            }))
            with self.assertRaisesRegex(RuntimeError, 'ID 不符'):
                worker.require_dsh_session(root, 'current-session')
            ready.write_text(json.dumps({
                'pid': 42, 'session_id': 'current-session',
            }))
            with patch.object(worker.os, 'kill') as probe:
                self.assertEqual(
                    worker.require_dsh_session(root, 'current-session'), 42
                )
                probe.assert_called_once_with(42, 0)
            with patch.object(
                worker.os, 'kill', side_effect=ProcessLookupError
            ):
                with self.assertRaisesRegex(RuntimeError, '已退出'):
                    worker.require_dsh_session(root, 'current-session')

    def test_dsh_preserves_tools_usage_and_error_results(self):
        events = [
            {
                'type': 'assistant/message',
                'data': {
                    'turn': 1,
                    'step': 1,
                    'message': {
                        'content': [{'type': 'reasoning', 'text': '检查'}]
                    },
                    'usage': {
                        'inputTokens': 7,
                        'cacheReadTokens': 3,
                        'outputTokens': 2,
                    },
                },
            },
            {
                'type': 'tool/call',
                'data': {
                    'turn': 1,
                    'step': 1,
                    'callId': 'c1',
                    'name': 'bash',
                    'arguments': '{"command":"cat missing.txt"}',
                },
            },
            {
                'type': 'tool/result',
                'data': {
                    'turn': 1,
                    'step': 1,
                    'message': {
                        'content': [
                            {
                                'type': 'tool-result',
                                'toolCallId': 'c1',
                                'content': [
                                    {'type': 'text', 'text': '不存在'}
                                ],
                                'isError': True,
                            }
                        ]
                    },
                },
            },
        ]
        converted = atif_messages({'steps': dsh_steps(events)}, 1)
        self.assertEqual(converted[0]['info']['tokens']['input'], 10)
        tool = next(p for p in converted[0]['parts'] if p['type'] == 'tool')
        self.assertEqual(tool['state']['input']['command'], 'cat missing.txt')
        self.assertEqual(tool['state']['status'], 'error')
        self.assertEqual(tool['state']['output'], '不存在')
        with self.assertRaises(ValueError):
            dsh_steps(events[2:])

    def test_tool_result_is_joined_by_id_across_steps(self):
        messages = atif_messages({'steps': sample_steps()}, 1)
        tool = messages[1]['parts'][1]
        self.assertEqual(tool['state']['output'], '文件内容')
        self.assertEqual(tool['state']['status'], 'completed')
        self.assertEqual(messages[1]['info']['tokens']['input'], 11)
        self.assertEqual(messages[1]['info']['finish'], 'tool-calls')
        self.assertEqual(messages[2]['info']['finish'], 'stop')

    def test_missing_or_failed_tool_result_is_not_success(self):
        steps = sample_steps()
        steps[-1]['observation']['results'][0]['is_error'] = True
        messages = atif_messages({'steps': steps}, 1)
        self.assertEqual(messages[1]['parts'][1]['state']['status'], 'error')
        messages = atif_messages({'steps': steps[:2]}, 1)
        self.assertEqual(messages[1]['parts'][1]['state']['status'], 'running')

    def test_resume_uses_only_new_steps(self):
        steps = sample_steps()
        steps += [{'source': 'agent', 'message': '第二轮'}]
        messages = atif_messages({'steps': steps}, 2, 3)
        self.assertEqual(len(messages), 1)
        self.assertEqual(messages[0]['parts'][0]['text'], '第二轮')

    def test_cache_identity_separates_experiments_not_secrets(self):
        with patch.dict(os.environ, {'EVAL_IMAGE': 'repo@sha256:example'}):
            task = {'task_id': 'a', 'turns': [{'user_message': '做题'}]}
            first = run_identity(task, 'model', 'opencode')
            self.assertNotEqual(first, run_identity(task, 'model', 'codex'))
            self.assertNotEqual(first, run_identity(task, 'other', 'opencode'))
            with patch.dict(os.environ, {'EVAL_LLM_API_KEY': 'placeholder'}):
                self.assertEqual(
                    first, run_identity(task, 'model', 'opencode')
                )
            with patch.dict(os.environ, {'EVAL_IMAGE': 'other'}):
                self.assertNotEqual(
                    first, run_identity(task, 'model', 'opencode')
                )

    def test_lfm_adapter_changes_run_identity_and_rejects_wrong_model(self):
        env = {'EVAL_LLM_MODEL': '/models/LFM2.5-24B-A2B', 'EVAL_TOOL_ADAPTER_PROFILE': '',
               'E2B_MODEL_RELAY': '1', 'EVAL_LLM_PROTOCOL': 'openai', 'EVAL_HARNESS': 'opencode'}
        with patch.dict(os.environ, env):
            original = run_identity({'task_id': 'one'}, env['EVAL_LLM_MODEL'], 'opencode')
            with patch.dict(os.environ, {'EVAL_TOOL_ADAPTER_PROFILE': 'lfm25'}):
                modified = run_identity({'task_id': 'one'}, env['EVAL_LLM_MODEL'], 'opencode')
                self.assertNotEqual(original, modified)
                with self.assertRaises(ValueError):
                    run_identity({'task_id': 'one'}, 'Qwen3.6', 'opencode')
                with self.assertRaises(ValueError):
                    run_identity({'task_id': 'one'}, env['EVAL_LLM_MODEL'], 'codex')
            self.assertEqual(original, run_identity({'task_id': 'one'}, env['EVAL_LLM_MODEL'], 'opencode'))

    def test_codex_routes_full_model_and_resumes_explicit_thread(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            request = {
                'model': '/user/models/checkpoint',
                'context_limit': 32768,
                'max_output_tokens': 4096,
                'protocol': 'openai',
                'resume': False,
                'message': '第一轮',
                'workdir': tmp,
            }
            invocations = []

            def execute(argv, req, env, logs, stdin=None):
                invocations.append((argv, stdin))
                events = [
                    {'type': 'thread.started', 'thread_id': 'native-thread'},
                    {'type': 'turn.completed'},
                ]
                (logs / 'stdout.jsonl').write_text(
                    '\n'.join(json.dumps(e) for e in events),
                )

            with (
                patch.object(worker, 'execute', side_effect=execute),
                patch.object(worker, 'available_port', return_value=8123),
                patch.object(
                    worker, 'proxy', return_value=nullcontext()
                ) as proxy,
            ):
                worker.codex_turn(
                    request, {}, root, root, 'http://api/v1', 'key'
                )
                request.update(resume=True, message='第二轮')
                worker.codex_turn(
                    request, {}, root, root, 'http://api/v1', 'key'
                )
            self.assertIn('native-thread', invocations[1][0])
            self.assertEqual(
                invocations[1][0][:3], ['codex', 'exec', 'resume']
            )
            self.assertEqual(invocations[1][1], '第二轮')
            self.assertNotIn('第一轮', invocations[1][1])
            proxy_argv = proxy.call_args.args[0]
            self.assertIn('/user/models/checkpoint', proxy_argv)
            self.assertIn('http://api/v1/chat/completions', proxy_argv)

    def test_worker_rejects_empty_trajectory_and_saves_diagnostics(self):
        with tempfile.TemporaryDirectory() as tmp:
            request = {
                'root': tmp,
                'turn': 1,
                'harness': 'codex',
                'protocol': 'openai',
            }
            with (
                patch.object(worker, 'check_installation'),
                patch.object(worker, 'codex_turn'),
                patch.object(worker, 'convert', return_value={'steps': []}),
                patch.dict(
                    os.environ,
                    {
                        'EVAL_LLM_BASE_URL': 'http://api/v1',
                        'EVAL_LLM_API_KEY': 'placeholder-key',
                    },
                ),
            ):
                code = worker.execute_request(request)
            result = json.loads((Path(tmp) / 'turn-1.result.json').read_text())
            self.assertEqual(code, 1)
            self.assertIn('没有可解析', result['error'])

    def test_host_timeout_preserves_partial_messages(self):
        files = SimpleNamespace(
            write=lambda *args: None,
            read=lambda path: json.dumps(
                {
                    'trajectory': {'steps': sample_steps()},
                    'step_start': 0,
                }
            ),
        )
        sandbox = SimpleNamespace(
            files=files,
            commands=SimpleNamespace(run=lambda *a, **k: None),
        )
        client = HarnessClient(
            sandbox,
            'codex',
            'model',
            '/workspace',
            {},
            lambda *a, **k: SimpleNamespace(stdout='124'),
        )
        with self.assertRaises(HarnessTimeoutError):
            client.send(1, '请读取文件', 10)
        self.assertEqual(len(client.messages), 3)
        self.assertEqual(client.messages[0]['info']['role'], 'user')
        self.assertEqual(client.completed_turns, 0)


if __name__ == '__main__':
    unittest.main()
