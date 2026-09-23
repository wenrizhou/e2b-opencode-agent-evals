"""E2B 或本地 Docker 双轮验收：工具、文件、会话、附件和轨迹。"""

import argparse
import json
import os
import uuid
from pathlib import Path

from create_eval_sandbox import ROOT
from harness_runtime import HARNESS_VERSIONS
from run_task_eval import run_one_task


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--harness', required=True, choices=HARNESS_VERSIONS)
    parser.add_argument('--backend', choices=('e2b', 'docker'),
                        default='e2b')
    parser.add_argument('--image', help='本地 Docker 验收的镜像 ID 或 digest')
    parser.add_argument('--out', type=Path, default=ROOT / 'results/smoke')
    parser.add_argument('--turn-wait', type=int, default=600)
    args = parser.parse_args()
    os.environ['EVAL_HARNESS'] = args.harness
    sandbox_factory = None
    if args.backend == 'docker':
        if not args.image:
            parser.error('本地 Docker 验收必须明确指定 --image')
        from docker_sandbox import DockerSandbox

        sandbox_factory = DockerSandbox
        os.environ['EVAL_IMAGE'] = args.image
        os.environ['E2B_MODEL_RELAY'] = '1'
    marker = 'MEMORY-' + uuid.uuid4().hex[:12]
    task = {
        'schema_version': 'sandbox_task.v1',
        'task_id': 'harness-native-session-smoke',
        'workspace_files': [
            {'path': 'counter.txt', 'content': '0\n'},
            {'path': 'later.txt', 'content': 'SECOND-TURN-ATTACHMENT\n'},
        ],
        'turns': [
            {
                'idx': 1,
                'user_message': (
                    f'请只在会话里记住暗号 {marker}，不要把暗号写入文件。'
                    '用工具读取 counter.txt 并把值改成 1。'
                    '确认工作区现在没有 later.txt。完成后简短回复。'
                ),
            },
            {
                'idx': 2,
                'user_message': (
                    '请用工具读取本轮附件 later.txt，'
                    '把 counter.txt 从 1 改成 2。'
                    '最后回复上一轮的暗号和本轮附件的内容。'
                ),
                'attachments': ['later.txt'],
            },
        ],
    }
    result = run_one_task(
        task,
        args.out.resolve(),
        force=True,
        turn_wait_s=args.turn_wait,
        keep_sandbox=False,
        sandbox_factory=sandbox_factory,
    )
    trajectory = json.loads(Path(result['path']).read_text())
    reply = '\n'.join(trajectory['turn_logs'][-1]['assistant_text'])
    if marker not in reply or 'SECOND-TURN-ATTACHMENT' not in reply:
        raise RuntimeError('双轮记忆或附件验收失败，请检查保存的轨迹')
    for turn in trajectory['turn_logs']:
        if not turn['tools']:
            raise RuntimeError('某轮没有可解析工具调用，不能通过工具冒烟')
    artifact = ROOT.parent / trajectory['artifacts']['counter.txt']
    if artifact.read_text().strip() != '2':
        raise RuntimeError('第二轮工作区修改未完成')
    print(f'双轮冒烟通过: {result["path"]}')


if __name__ == '__main__':
    main()
