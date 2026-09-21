#!/usr/bin/env python3
"""用公共 runner 执行单轮工具冒烟，支持所有已预装的 harness。"""

import argparse
import os
from pathlib import Path

from create_eval_sandbox import ROOT
from harness_runtime import HARNESS_VERSIONS
from run_task_eval import run_one_task


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        '--harness',
        choices=list(HARNESS_VERSIONS),
        default=os.getenv('EVAL_HARNESS', 'opencode'),
    )
    parser.add_argument('--out', type=Path, default=ROOT / 'results')
    parser.add_argument('--turn-wait', type=int, default=300)
    args = parser.parse_args()
    os.environ['EVAL_HARNESS'] = args.harness
    task = {
        'schema_version': 'sandbox_task.v1',
        'task_id': 'single-turn-smoke',
        'workspace_files': [
            {
                'path': 'm.py',
                'content': 'def add(a, b):\n    return a + b\n',
            }
        ],
        'turns': [
            {
                'idx': 1,
                'user_message': (
                    'Read m.py. Create test_m.py with unittest tests for add, '
                    'run them with Python, and report the result.'
                ),
            }
        ],
    }
    run_one_task(
        task,
        args.out.resolve(),
        force=True,
        turn_wait_s=args.turn_wait,
        keep_sandbox=os.getenv('KEEP_SANDBOX', '0') == '1',
    )
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
