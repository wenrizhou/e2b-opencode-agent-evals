"""镜像内执行原生 Agent；只启动预装程序，复用 Harbor 协议和 ATIF 转换。"""

from __future__ import annotations

import argparse
import json
import os
import signal
import socket
import subprocess
import sys
import time
import traceback
from contextlib import contextmanager
from pathlib import Path

from harness_runtime import HARBOR_COMMIT, HARNESS_VERSIONS, dsh_steps

HARBOR = Path('/opt/harbor')
ASSETS = HARBOR / 'src/harbor/agents/installed'
MANIFEST = Path('/opt/eval/harness-manifest.json')


def checked_output(argv):
    return subprocess.check_output(argv, text=True, timeout=60).strip()


def check_installation(name):
    manifest = json.loads(MANIFEST.read_text())
    if manifest['harbor_commit'] != HARBOR_COMMIT:
        raise RuntimeError('镜像 Harbor 版本不匹配，请重新构建镜像')
    if name in ('claude-code', 'codex'):
        binary = 'claude' if name == 'claude-code' else 'codex'
        actual = checked_output([binary, '--version']).split()
        if HARNESS_VERSIONS[name] not in actual:
            raise RuntimeError(f'{name} 版本不匹配: {actual}')
    else:
        packages = {
            'openhands': ['openhands-ai'],
            'dsh': ['deepseek-harness-sdk', 'deepseek-harness-runtime-bin'],
        }[name]
        for package in packages:
            actual = checked_output(
                [
                    f'/opt/{name}-venv/bin/python',
                    '-c',
                    'from importlib.metadata import version; '
                    f'print(version({package!r}))',
                ]
            )
            if actual != HARNESS_VERSIONS[name]:
                raise RuntimeError(f'{package} 版本不匹配: {actual}')
    return manifest


@contextmanager
def proxy(argv, env, log_path, port):
    with log_path.open('w') as log:
        child = subprocess.Popen(argv, env=env, stdout=log, stderr=log)
        try:
            for _ in range(100):
                if child.poll() is not None:
                    raise RuntimeError(f'协议代理启动失败: {log_path}')
                try:
                    with socket.create_connection(('127.0.0.1', port), 0.1):
                        break
                except OSError:
                    time.sleep(0.1)
            else:
                raise RuntimeError('协议代理未就绪')
            yield
        finally:
            child.terminate()
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()


def available_port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


def execute(argv, request, env, logs, stdin=None):
    with (logs / 'stdout.jsonl').open('w') as out:
        with (logs / 'stderr.txt').open('w') as err:
            result = subprocess.run(
                argv,
                input=stdin,
                text=True,
                cwd=request['workdir'],
                env=env,
                stdout=out,
                stderr=err,
                check=False,
            )
    if result.returncode:
        raise RuntimeError(f'Agent 退出码 {result.returncode}')


def claude_turn(request, env, root, logs, base, key):
    config_dir = root / 'native/sessions'
    config_dir.mkdir(parents=True, exist_ok=True)
    env.update(
        {
            'CLAUDE_CONFIG_DIR': str(config_dir),
            'ANTHROPIC_API_KEY': key,
            'ANTHROPIC_MODEL': request['model'],
            'CLAUDE_CODE_SUBAGENT_MODEL': request['model'],
            'CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC': '1',
            'DISABLE_AUTOUPDATER': '1',
            'IS_SANDBOX': '1',
            'CLAUDE_CODE_DISABLE_ADAPTIVE_THINKING': '1',
            'CLAUDE_CODE_MAX_OUTPUT_TOKENS': str(request['max_output_tokens']),
        }
    )
    for alias in ('SONNET', 'OPUS', 'HAIKU'):
        env[f'ANTHROPIC_DEFAULT_{alias}_MODEL'] = request['model']
    argv = [
        'claude',
        '--print',
        '--verbose',
        '--output-format=stream-json',
        '--permission-mode=bypassPermissions',
        '--model',
        request['model'],
        '--resume' if request['resume'] else '--session-id',
        request['session_id'],
    ]
    if request['protocol'] == 'anthropic':
        env['ANTHROPIC_BASE_URL'] = base.removesuffix('/v1')
        execute(argv, request, env, logs, request['message'])
    else:
        port = available_port()
        env.update(
            {
                'ANTHROPIC_BASE_URL': f'http://127.0.0.1:{port}',
                'ANTHROPIC_BEARER_PROXY_UPSTREAM': base.removesuffix('/v1'),
                'ANTHROPIC_BEARER_PROXY_TOKEN': key,
            }
        )
        # 上游脚本固定端口/日志路径；只调整这两处，不改协议转换逻辑。
        source = ASSETS / '_cc_assets/anthropic_openai_translate.py'
        script = source.read_text()
        old = '("127.0.0.1", 18080)'
        old_log = '"/logs/agent/anthropic-bearer-proxy.log"'
        if script.count(old) != 1 or script.count(old_log) != 1:
            raise RuntimeError('Harbor CC 代理接口变化，拒绝隐式适配')
        script = script.replace(old, f'("127.0.0.1", {port})')
        script = script.replace(old_log, repr(str(logs / 'proxy-usage.log')))
        path = logs / 'cc_proxy.py'
        path.write_text(script)
        with proxy(
            [sys.executable, str(path)],
            env,
            logs / 'proxy.log',
            port,
        ):
            execute(argv, request, env, logs, request['message'])
    events = read_jsonl(logs / 'stdout.jsonl')
    results = [event for event in events if event.get('type') == 'result']
    if not results or results[-1].get('is_error'):
        raise RuntimeError('Claude Code 未正常完成当前轮次')
    if results[-1].get('session_id') != request['session_id']:
        raise RuntimeError('Claude Code 会话 ID 变化，停止续接')


def codex_turn(request, env, root, logs, base, key):
    home = root / 'native'
    home.mkdir(exist_ok=True)
    env.update({'CODEX_HOME': str(home), 'CODEX_SHIM_UPSTREAM_KEY': key})
    port = available_port()
    config = [
        f'model = {json.dumps(request["model"])}',
        'model_provider = "eval"',
        'web_search = "disabled"',
        f'model_context_window = {request["context_limit"]}',
        '[model_providers.eval]',
        'name = "eval"',
        f'base_url = "http://127.0.0.1:{port}/v1"',
        'env_key = "CODEX_SHIM_UPSTREAM_KEY"',
        'wire_api = "responses"',
    ]
    (home / 'config.toml').write_text('\n'.join(config) + '\n')
    protocol = request['protocol']
    endpoint = '/messages' if protocol == 'anthropic' else '/chat/completions'
    adapter = HARBOR / 'examples/codex_responses_adapter/sandbox_server.py'
    proxy_argv = [
        sys.executable,
        str(adapter),
        '--host',
        '127.0.0.1',
        '--port',
        str(port),
        '--upstream-url',
        base + endpoint,
        '--api-key-env',
        'CODEX_SHIM_UPSTREAM_KEY',
        '--model-name',
        request['model'],
        '--upstream-protocol',
        'messages' if protocol == 'anthropic' else 'chat',
        '--default-max-tokens',
        str(request['max_output_tokens']),
        '--developer-role-as-system',
    ]
    argv = ['codex', 'exec']
    state_file = root / 'codex-session.json'
    previous_id = None
    if request['resume']:
        previous_id = json.loads(state_file.read_text())['id']
        argv.append('resume')
    argv += [
        '--strict-config',
        '--dangerously-bypass-approvals-and-sandbox',
        '--skip-git-repo-check',
        '--json',
        '--enable',
        'unified_exec',
        '--model',
        request['model'],
    ]
    if previous_id:
        argv.append(previous_id)
    argv.append('-')
    with proxy(proxy_argv, env, logs / 'proxy.log', port):
        execute(argv, request, env, logs, request['message'])
    events = read_jsonl(logs / 'stdout.jsonl')
    starts = [e['thread_id'] for e in events if e['type'] == 'thread.started']
    if not starts or (previous_id and starts[-1] != previous_id):
        raise RuntimeError('Codex 未返回原生会话或续接到了不同会话')
    if not any(e['type'] == 'turn.completed' for e in events):
        raise RuntimeError('Codex 当前轮次未完成')
    state_file.write_text(json.dumps({'id': starts[-1]}))


def openhands_turn(request, env, root, logs, base, key):
    native = root / 'native'
    provider = 'anthropic' if request['protocol'] == 'anthropic' else 'openai'
    env.update(
        {
            'LLM_MODEL': provider + '/' + request['model'],
            'LLM_BASE_URL': base.removesuffix('/v1')
            if provider == 'anthropic'
            else base,
            'LLM_API_KEY': key,
            'LLM_NATIVE_TOOL_CALLING': 'true',
            'LLM_MAX_INPUT_TOKENS': str(request['context_limit']),
            'LLM_MAX_OUTPUT_TOKENS': str(request['max_output_tokens']),
            'LLM_LOG_COMPLETIONS': 'true',
            'LLM_LOG_COMPLETIONS_FOLDER': str(native / 'completions'),
            'FILE_STORE': 'local',
            'FILE_STORE_PATH': str(native),
            'WORKSPACE_BASE': request['workdir'],
            'RUNTIME': 'local',
            'RUN_AS_OPENHANDS': 'false',
            'SU_TO_USER': 'false',
            'ENABLE_BROWSER': 'false',
            'AGENT_ENABLE_BROWSING': 'false',
            'AGENT_ENABLE_JUPYTER': 'false',
            'AGENT_ENABLE_MCP': 'false',
            'AGENT_ENABLE_PROMPT_EXTENSIONS': 'false',
            'AGENT_ENABLE_LLM_EDITOR': 'false',
            'PATH': '/opt/openhands-venv/bin:' + env.get('PATH', ''),
        }
    )
    execute(
        [
            '/opt/openhands-venv/bin/python',
            '/opt/eval/openhands_turn.py',
            str(logs / 'request.json'),
        ],
        request,
        env,
        logs,
    )


def dsh_agent(request, logs):
    from harbor.agents.installed.dsh import DshAgent

    return DshAgent(
        logs_dir=logs,
        model_name=request['model'],
        context_window=request['context_limit'],
        sdk_max_tokens=request['max_output_tokens'],
        api_protocol='anthropic-messages'
        if request['protocol'] == 'anthropic'
        else 'openai-completions',
    )


def require_dsh_session(root, session_id):
    # 固定 SDK 不支持重启后加载会话，续接必须使用同一存活进程。
    ready = root / 'dsh-server/ready.json'
    if not ready.is_file():
        raise RuntimeError('DSH 原生会话进程缺失，停止续接')
    state = json.loads(ready.read_text())
    if state.get('session_id') != session_id:
        raise RuntimeError('DSH 原生会话 ID 不符，停止续接')
    try:
        os.kill(state['pid'], 0)
    except ProcessLookupError as exc:
        raise RuntimeError('DSH 原生会话进程已退出，停止续接') from exc
    return state['pid']


def dsh_turn(request, env, root, logs, base, key):
    assets = ASSETS / '_dsh_assets'
    template = (assets / 'nl2repo-align-sdk.patch.yml').read_text()
    if request['protocol'] == 'anthropic':
        base = base.removesuffix('/v1')
    patch = dsh_agent(request, logs).render_align_patch(
        template,
        base,
        request['model'],
    )
    patch_file = logs / 'dsh.patch.yml'
    patch_file.write_text(patch)
    prompt_file = logs / 'prompt.txt'
    prompt_file.write_text(request['message'])
    env.update(
        {
            'ANTHROPIC_API_KEY': key,
            'DSH_TELEMETRY_DISABLED': '1',
            'DSH_PERMISSION_MODE': 'danger-full-access',
        }
    )
    server = root / 'dsh-server'
    server.mkdir(exist_ok=True)
    error = server / 'error.json'
    pid = None
    if request['resume']:
        pid = require_dsh_session(root, request['session_id'])
    else:
        with (server / 'stderr.log').open('w') as stream:
            process = subprocess.Popen(
                [
                    '/opt/dsh-venv/bin/python',
                    '/opt/eval/dsh_session.py',
                    str(logs / 'request.json'),
                ],
                cwd=request['workdir'],
                env=env,
                stdout=stream,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
            pid = process.pid
    queued = server / f'{request["turn"]}.tmp'
    queued.write_text(json.dumps(request))
    queued.replace(queued.with_suffix('.json'))
    try:
        while not (logs / 'dsh_result.json').is_file():
            if error.is_file():
                raise RuntimeError(json.loads(error.read_text())['error'])
            os.kill(pid, 0)
            time.sleep(0.2)
    except BaseException:
        # 单轮超时或失败时终止自己的后台进程，避免继续消耗模型请求。
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        raise
    summary = json.loads((logs / 'dsh_result.json').read_text())
    if summary.get('error') or summary.get('finish_reason') != 'completed':
        raise RuntimeError(f'DSH 未正常完成: {summary.get("finish_reason")}')


def read_jsonl(path):
    return [json.loads(line) for line in path.read_text().splitlines() if line]


def claude_trajectory(agent):
    # Harbor 跳过无效事件后未重排编号；仅修复本实例，不改写上游源码。
    original = agent._convert_event_to_step
    count = 0
    warnings = []

    def sequential_step(event, _index):
        nonlocal count
        try:
            step = original(event, count + 1)
        except ValueError as exc:
            warnings.append(str(exc))
            raise
        count += 1
        return step

    agent._convert_event_to_step = sequential_step
    try:
        directory = agent._get_session_dir()
        if directory is None:
            raise RuntimeError('Claude Code 原生会话日志缺失')
        trajectory = agent._convert_events_to_trajectory(directory)
    finally:
        agent._convert_event_to_step = original
    if trajectory is None:
        raise RuntimeError('Claude Code 原生会话无法转换')
    result = trajectory.to_json_dict()
    if warnings:
        result.setdefault('extra', {})['conversion_warnings'] = warnings
    return result


def convert(request, root, logs):
    from harbor.models.agent.context import AgentContext

    name = request['harness']
    native = root / 'native'
    if name == 'dsh':
        agent = dsh_agent(request, logs)
        native = logs
    else:
        if name == 'claude-code':
            from harbor.agents.installed.claude_code import ClaudeCode

            cls = ClaudeCode
        elif name == 'codex':
            from harbor.agents.installed.codex import Codex

            cls = Codex
        else:
            from harbor.agents.installed.openhands import OpenHands

            cls = OpenHands
        agent = cls(
            logs_dir=native,
            model_name=request['model'],
            version=HARNESS_VERSIONS[name],
        )
    if name == 'claude-code':
        return claude_trajectory(agent)
    agent.populate_context_post_run(AgentContext())
    trajectory = json.loads((native / 'trajectory.json').read_text())
    if name == 'dsh':
        trajectory['steps'] = dsh_steps(read_jsonl(logs / 'dsh_events.jsonl'))
        trajectory['extra'] = {'tool_conversion': 'e2b-dsh-events-v1'}
    return trajectory


def execute_request(request):
    root = Path(request['root'])
    logs = root / f'raw-{request["turn"]}'
    logs.mkdir(parents=True, exist_ok=False)
    (logs / 'request.json').write_text(json.dumps(request))
    result_path = root / f'turn-{request["turn"]}.result.json'
    prior = root / 'step-count.json'
    start = json.loads(prior.read_text()) if prior.exists() else 0
    payload = {'step_start': start, 'trajectory': None, 'raw_logs': {}}
    try:
        check_installation(request['harness'])
        if request['protocol'] not in ('openai', 'anthropic'):
            raise ValueError('EVAL_LLM_PROTOCOL 必须是 openai 或 anthropic')
        env = os.environ.copy()
        # 本地模型目录和 tokenizer 缓存由构建阶段准备。
        env.update(
            {
                'LITELLM_LOCAL_MODEL_COST_MAP': 'true',
                'HF_HUB_OFFLINE': '1',
                'UV_PYTHON_DOWNLOADS': 'never',
                'TIKTOKEN_CACHE_DIR': '/opt/eval/tiktoken',
            }
        )
        base = env['EVAL_LLM_BASE_URL'].rstrip('/')
        key = env['EVAL_LLM_API_KEY']
        if not base.endswith('/v1'):
            raise ValueError('EVAL_LLM_BASE_URL 必须以 /v1 结尾')
        functions = {
            'claude-code': claude_turn,
            'codex': codex_turn,
            'openhands': openhands_turn,
            'dsh': dsh_turn,
        }
        functions[request['harness']](request, env, root, logs, base, key)
    except Exception:
        payload['error'] = traceback.format_exc()
    finally:
        try:
            trajectory = convert(request, root, logs)
            if (trajectory.get('extra') or {}).get('incomplete'):
                raise RuntimeError('Harbor 仅生成了不完整的诊断轨迹')
            # DSH SDK 返回本次调用的 events，其余转换器读取累计 session。
            start = 0 if request['harness'] == 'dsh' else start
            steps = trajectory.get('steps') or []
            if not any(s.get('source') == 'agent' for s in steps[start:]):
                raise RuntimeError('当前轮次没有可解析的 Agent 步骤')
            payload.update(trajectory=trajectory, step_start=start)
            if not payload.get('error'):
                prior.write_text(json.dumps(len(steps)))
        except Exception:
            payload['conversion_error'] = traceback.format_exc()
            payload.setdefault('error', payload['conversion_error'])
        # 配置和原始会话可能含凭据，宿主写盘时必须走现有脱敏器。
        for directory in (
            logs, root / 'native', root / 'dsh-home/sessions',
            root / 'dsh-server',
        ):
            for path in directory.rglob('*'):
                if path.is_file() and path.suffix in (
                    '.json',
                    '.jsonl',
                    '.log',
                    '.txt',
                ):
                    payload['raw_logs'][str(path.relative_to(root))] = (
                        path.read_text(errors='replace')
                    )
        result_path.write_text(json.dumps(payload, ensure_ascii=False))
    return 1 if payload.get('error') else 0


def interrupted(_signum, _frame):
    # timeout 会向整组发 TERM；让 finally 尽可能保留已生成的轨迹。
    raise TimeoutError('Agent 执行被超时控制器终止')


def main():
    # E2B command 环境可能不继承 Docker ENV；转换器自身也必须离线导入。
    os.environ.update({
        'LITELLM_LOCAL_MODEL_COST_MAP': 'true',
        'HF_HUB_OFFLINE': '1', 'UV_PYTHON_DOWNLOADS': 'never',
        'TIKTOKEN_CACHE_DIR': '/opt/eval/tiktoken',
    })
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument(
        '--check', choices=HARNESS_VERSIONS.keys() - {'opencode'}
    )
    group.add_argument('--request', type=Path)
    args = parser.parse_args()
    if args.check:
        print(json.dumps(check_installation(args.check)))
        return 0
    signal.signal(signal.SIGTERM, interrupted)
    return execute_request(json.loads(args.request.read_text()))


if __name__ == '__main__':
    raise SystemExit(main())
