"""本地 Docker 验收适配器，复用 runner 的文件和命令接口。"""

from __future__ import annotations

import json
import os
import re
import subprocess
import uuid
from pathlib import PurePosixPath
from types import SimpleNamespace


class DockerFiles:
    def __init__(self, sandbox):
        self.sandbox = sandbox

    def write(self, path, data):
        if hasattr(data, 'read'):
            data = data.read()
        if isinstance(data, str):
            data = data.encode('utf-8')
        script = (
            'import pathlib, sys; p = pathlib.Path(sys.argv[1]); '
            'p.parent.mkdir(parents=True, exist_ok=True); '
            'p.write_bytes(sys.stdin.buffer.read())'
        )
        self.sandbox.python(script, path, data=data)

    def read(self, path, format='text'):
        if format not in ('text', 'bytes'):
            raise ValueError(f'不支持的文件读取格式: {format}')
        script = (
            'import pathlib, sys; '
            'sys.stdout.buffer.write(pathlib.Path(sys.argv[1]).read_bytes())'
        )
        data = self.sandbox.python(script, path).stdout
        return data if format == 'bytes' else data.decode('utf-8')

    def list(self, path, depth=1):
        if depth != 1:
            raise ValueError('本地验收只需要一层目录枚举')
        script = (
            'import json, pathlib, sys; p = pathlib.Path(sys.argv[1]); '
            'print(json.dumps([{\"path\": str(f), \"name\": f.name} '
            'for f in p.iterdir()] if p.exists() else []))'
        )
        return json.loads(self.sandbox.python(script, path).stdout)


class DockerCommands:
    def __init__(self, sandbox):
        self.sandbox = sandbox

    def run(self, command, user='root', envs=None, background=False,
            timeout=300):
        argv = ['exec']
        if background:
            argv.append('--detach')
        argv += ['--user', user]
        for key in envs or {}:
            if not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', key):
                raise ValueError('环境变量名称不合法')
            # 值通过子进程环境传递，避免凭据出现在进程参数中。
            argv += ['--env', key]
        argv += [self.sandbox.container_id, '/bin/sh', '-c', command]
        result = self.sandbox.invoke(
            argv, envs=envs, timeout=timeout or None,
        )
        if background:
            self.sandbox.require_success(result)
        return SimpleNamespace(
            exit_code=result.returncode,
            stdout=result.stdout.decode('utf-8', errors='replace'),
            stderr=result.stderr.decode('utf-8', errors='replace'),
        )


class DockerSandbox:
    """每题单独容器；关闭外网，通过公共宿主中继调用模型。"""

    backend = 'docker'

    def __init__(self):
        image = os.environ['EVAL_IMAGE']
        if os.getenv('E2B_MODEL_RELAY') != '1':
            raise ValueError('本地断网验收必须设置 E2B_MODEL_RELAY=1')
        name = 'harness-smoke-' + uuid.uuid4().hex[:12]
        result = self.invoke([
            'create', '--name', name, '--platform', 'linux/amd64',
            '--network', 'none', '--cpus', '2', '--memory', '4g',
            '--ulimit', 'core=0:0',
            '--label', 'agent-evals.purpose=local-harness-smoke',
            '--entrypoint', '/bin/sh', image, '-c', 'sleep infinity',
        ], timeout=300)
        self.require_success(result)
        self.container_id = result.stdout.decode().strip()
        self.sandbox_id = 'docker:' + self.container_id
        self.files = DockerFiles(self)
        self.commands = DockerCommands(self)
        result = self.invoke(['start', self.container_id], timeout=60)
        self.require_success(result)

    @staticmethod
    def invoke(argv, data=None, envs=None, timeout=300):
        environment = os.environ.copy()
        environment.update(envs or {})
        return subprocess.run(
            ['docker', *argv], input=data, capture_output=True,
            env=environment, timeout=timeout, check=False,
        )

    @staticmethod
    def require_success(result):
        if result.returncode:
            detail = result.stderr.decode('utf-8', errors='replace')
            raise RuntimeError(f'Docker 操作失败: {detail}')

    def python(self, script, path, data=None):
        if not PurePosixPath(path).is_absolute():
            raise ValueError('容器文件路径必须是绝对路径')
        result = self.invoke([
            'exec', '--interactive', '--user', 'root', self.container_id,
            'python', '-c', script, path,
        ], data=data)
        self.require_success(result)
        return result

    def kill(self):
        # 保留停止的容器以便检查；不清理用户已有容器或镜像。
        result = self.invoke(['stop', '--time', '5', self.container_id])
        self.require_success(result)

    def probe_network(self):
        script = '''import socket
try:
    socket.create_connection(('1.1.1.1', 443), timeout=3).close()
except OSError:
    print('NETWORK_PROBE=blocked')
else:
    raise SystemExit('NETWORK_PROBE=unexpectedly_reachable')
'''
        result = self.python(script, '/')
        return result.stdout.decode().strip()
