"""同一沙箱内维持 DSH SDK 会话，逐轮保存原生事件和失败诊断。"""

import json
import os
import signal
import sys
import time
import traceback
from collections import Counter
from importlib.metadata import version
from pathlib import Path

from deepseek_harness import DeepSeekHarness


def write_json(path, value):
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False))
    temporary.replace(path)


def run_turn(session, request, logs):
    started = time.monotonic()
    summary = {
        'session_id': request['session_id'],
        'profile': 'sdk',
        'provider': 'modelbest',
        'sdk_version': version('deepseek-harness-sdk'),
        'runtime_version': version('deepseek-harness-runtime-bin'),
    }
    events = []
    with (logs / 'dsh_events.jsonl').open('w') as stream:
        def receive(notification):
            if (notification.method == 'session.event'
                    and notification.payload.get('sessionId') == session.id):
                event = notification.payload.get('event')
                if isinstance(event, dict):
                    events.append(event)
                    stream.write(json.dumps(event, ensure_ascii=False) + '\n')
                    stream.flush()

        try:
            result = session.run(request['message'], on_notification=receive)
            summary['finish_reason'] = result.finish_reason
            (logs / 'dsh_final_response.txt').write_text(
                result.final_response or ''
            )
        except Exception:
            summary['error'] = traceback.format_exc()
    summary['elapsed_sec'] = round(time.monotonic() - started, 2)
    summary['n_events'] = len(events)
    summary['event_type_histogram'] = dict(
        Counter(event.get('type') for event in events)
    )
    write_json(logs / 'dsh_result.json', summary)
    return not summary.get('error')


def serve(first):
    root = Path(first['root'])
    server = root / 'dsh-server'
    with DeepSeekHarness(
        provider='modelbest',
        model=first['model'],
        max_tokens=first['max_output_tokens'],
        cwd=first['workdir'],
        dsh_home=str(root / 'dsh-home'),
        profile='sdk',
        patches=(str(root / 'raw-1/dsh.patch.yml'),),
        initialize_timeout_seconds=120,
        request_timeout_seconds=first.get('timeout_seconds', 600),
    ) as harness:
        session = harness.start_session(first['session_id'])
        write_json(server / 'ready.json', {
            'pid': os.getpid(), 'session_id': first['session_id'],
        })
        turn = 1
        while True:
            queued = server / f'{turn}.json'
            if not queued.exists():
                time.sleep(0.2)
                continue
            request = json.loads(queued.read_text())
            if (request['session_id'] != first['session_id']
                    or request['model'] != first['model']
                    or request['workdir'] != first['workdir']):
                raise RuntimeError('DSH 队列会话或工作区发生变化')
            if not run_turn(session, request, root / f'raw-{turn}'):
                return
            turn += 1


def terminate(_signum, _frame):
    raise SystemExit(143)


if __name__ == '__main__':
    signal.signal(signal.SIGTERM, terminate)
    first = json.loads(Path(sys.argv[1]).read_text())
    try:
        serve(first)
    except Exception:
        write_json(
            Path(first['root']) / 'dsh-server/error.json',
            {'error': traceback.format_exc()},
        )
        raise
