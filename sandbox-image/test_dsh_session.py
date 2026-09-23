"""验证 DSH 双轮共用 SDK 会话，并保留异常前事件。"""

import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

spec = importlib.util.spec_from_file_location(
    'dsh_session_test_target', Path(__file__).with_name('dsh_session.py')
)
target = importlib.util.module_from_spec(spec)
with patch.dict(sys.modules, {
    'deepseek_harness': SimpleNamespace(DeepSeekHarness=MagicMock()),
}):
    spec.loader.exec_module(target)


class DshSessionTest(unittest.TestCase):
    def test_two_turns_share_one_sdk_and_keep_events_separate(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            server = root / 'dsh-server'
            server.mkdir()
            first = {
                'root': tmp, 'session_id': 'same-session', 'model': 'model',
                'workdir': '/workspace', 'max_output_tokens': 100,
            }
            for turn in (1, 2):
                (root / f'raw-{turn}').mkdir()
                (server / f'{turn}.json').write_text(json.dumps({
                    **first, 'message': f'message-{turn}',
                }))
            session = SimpleNamespace(id='same-session')
            received = []

            def run(message, on_notification):
                received.append(message)
                on_notification(SimpleNamespace(
                    method='session.event', payload={
                        'sessionId': session.id,
                        'event': {
                            'type': 'assistant/message', 'text': message,
                        },
                    },
                ))
                return SimpleNamespace(
                    finish_reason='completed', final_response=message,
                )

            session.run = run
            sdk = MagicMock()
            sdk.__enter__.return_value = sdk
            sdk.start_session.return_value = session
            with (
                patch.object(target, 'DeepSeekHarness', return_value=sdk)
                as factory,
                patch.object(target, 'version', return_value='test'),
                patch.object(target.time, 'sleep', side_effect=SystemExit),
            ):
                with self.assertRaises(SystemExit):
                    target.serve(first)
            factory.assert_called_once()
            sdk.start_session.assert_called_once_with('same-session')
            self.assertEqual(received, ['message-1', 'message-2'])
            for turn in (1, 2):
                events = (root / f'raw-{turn}/dsh_events.jsonl').read_text()
                self.assertEqual(json.loads(events)['text'], f'message-{turn}')
                result = json.loads(
                    (root / f'raw-{turn}/dsh_result.json').read_text()
                )
                self.assertEqual(result['finish_reason'], 'completed')
                self.assertEqual(result['n_events'], 1)

    def test_failure_saves_partial_events(self):
        def fail(_message, on_notification):
            on_notification(SimpleNamespace(
                method='session.event', payload={
                    'sessionId': 'same-session',
                    'event': {'type': 'tool/call'},
                },
            ))
            raise RuntimeError('simulated failure')

        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(target, 'version', return_value='test'):
                success = target.run_turn(
                    SimpleNamespace(id='same-session', run=fail),
                    {'session_id': 'same-session', 'message': 'run'},
                    Path(tmp),
                )
            self.assertFalse(success)
            summary = json.loads((Path(tmp) / 'dsh_result.json').read_text())
            self.assertIn('simulated failure', summary['error'])
            self.assertEqual(summary['n_events'], 1)


if __name__ == '__main__':
    unittest.main()
