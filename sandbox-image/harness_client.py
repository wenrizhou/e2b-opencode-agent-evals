"""经现有 E2B 控制通道驱动镜像内的多 harness worker。"""

from __future__ import annotations

import json
import os
import shlex
import time
import uuid
from pathlib import Path

from harness_runtime import atif_messages, harness_metadata

WORKER = '/opt/eval/harness_worker.py'
PYTHON = '/opt/harbor-venv/bin/python'


class HarnessTimeoutError(TimeoutError):
    pass


class HarnessClient:
    def __init__(self, sandbox, name, model, workdir, envs, run_command):
        self.sandbox = sandbox
        self.name = name
        self.model = model
        self.workdir = workdir
        self.envs = envs
        self.run_command = run_command
        self.session = {'id': str(uuid.uuid4()), **harness_metadata(name)}
        self.root = '/tmp/eval-harness/' + self.session['id']
        self.messages = []
        self.raw_turns = []
        self.completed_turns = 0

    def prepare(self):
        result = self.run_command(
            self.sandbox,
            f'{PYTHON} {WORKER} --check {shlex.quote(self.name)}',
            timeout=120,
        )
        if result.exit_code:
            raise RuntimeError(
                '镜像没有匹配的预装 harness，请先构建 Dockerfile.harbor。'
                + result.stderr
            )
        manifest = json.loads(result.stdout)
        self.session['manifest'] = manifest
        self.run_command(
            self.sandbox,
            f'mkdir -p {shlex.quote(self.root)}',
            timeout=30,
        )
        return self.session

    def send(self, turn, message, timeout):
        self.messages.append(
            {
                'info': {'id': f'harness-{turn}-user', 'role': 'user'},
                'parts': [{'type': 'text', 'text': message}],
            }
        )
        request = {
            'harness': self.name,
            'model': self.model,
            'workdir': self.workdir,
            'session_id': self.session['id'],
            'root': self.root,
            'turn': turn,
            'message': message,
            'resume': self.completed_turns > 0,
            'timeout_seconds': timeout,
            'protocol': os.getenv('EVAL_LLM_PROTOCOL', 'openai'),
            'context_limit': int(os.getenv('EVAL_CONTEXT_LIMIT', '131072')),
            'max_output_tokens': int(
                os.getenv('EVAL_MAX_OUTPUT_TOKENS', '32768')
            ),
        }
        prefix = f'{self.root}/turn-{turn}'
        self.sandbox.files.write(prefix + '.request.json', json.dumps(request))
        command = (
            f'timeout --kill-after=10s {int(timeout)} '
            f'{PYTHON} {WORKER} --request {prefix}.request.json '
            f'> {prefix}.stdout 2> {prefix}.stderr; '
            f'printf "%s" "$?" > {prefix}.exit'
        )
        self.sandbox.commands.run(
            command,
            user='root',
            envs=self.envs,
            background=True,
            timeout=0,
        )
        deadline = time.monotonic() + timeout + 30
        while time.monotonic() < deadline:
            result = self.run_command(
                self.sandbox,
                f'test ! -f {prefix}.exit || cat {prefix}.exit',
                timeout=30,
            )
            status = (result.stdout or '').strip()
            if status:
                break
            time.sleep(1)
        else:
            raise HarnessTimeoutError('harness 控制通道等待超时')
        # 失败也读取已经保存的部分轨迹，由外层统一脱敏后落盘。
        try:
            payload = json.loads(
                self.sandbox.files.read(prefix + '.result.json')
            )
        except Exception:
            payload = {}
        self.raw_turns.append({'turn': turn, 'payload': payload})
        if payload.get('trajectory'):
            converted = atif_messages(
                payload['trajectory'],
                turn,
                payload.get('step_start', 0),
            )
            self.messages.extend(
                item
                for item in converted
                if item['info']['role'] == 'assistant'
            )
        if status in ('124', '137'):
            raise HarnessTimeoutError(f'{self.name} 单轮执行超时')
        if status != '0' or payload.get('error'):
            detail = payload.get('error')
            if not detail:
                detail = self.sandbox.files.read(prefix + '.stderr')
            raise RuntimeError(f'{self.name} 执行失败: {detail}')
        if not payload.get('trajectory'):
            raise RuntimeError('harness 未生成可解析轨迹')
        self.completed_turns += 1

    def save_raw(self, path: Path, writer):
        writer(
            path,
            {
                'harness': self.session,
                'turns': self.raw_turns,
            },
        )
