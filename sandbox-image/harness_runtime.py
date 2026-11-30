"""多 harness 的配置与轨迹兼容层，不依赖 Harbor 或 E2B SDK。"""

from __future__ import annotations

import hashlib
import json
import os
from typing import Any

HARNESS_VERSIONS = {
    'opencode': '1.18.16',
    'claude-code': '2.1.187',
    'codex': '0.142.1',
    'openhands': '0.56.0',
    'dsh': '0.1.5rc1',
}
HARBOR_COMMIT = '3d97c44949bace6fe4add0ea3a980e69d866ee5d'


def selected_harness() -> str:
    name = os.getenv('EVAL_HARNESS', 'opencode').strip()
    if name not in HARNESS_VERSIONS:
        raise ValueError(f'不支持的 harness: {name}')
    return name


def harness_metadata(name: str) -> dict:
    return {
        'name': name,
        'version': HARNESS_VERSIONS[name],
        'session_mode': 'native',
        'harbor_commit': HARBOR_COMMIT if name != 'opencode' else None,
        'adapter_version': 1,
        'api_protocol': os.getenv('EVAL_LLM_PROTOCOL', 'openai'),
        'requested_context_limit': int(
            os.getenv('EVAL_CONTEXT_LIMIT', '131072')
        )
        if name != 'opencode'
        else None,
        'requested_max_output_tokens': int(
            os.getenv('EVAL_MAX_OUTPUT_TOKENS', '32768')
        )
        if name != 'opencode'
        else None,
    }


def run_identity(task: dict, model: str, name: str,
                 backend: str = 'e2b') -> str:
    """任务、模型、镜像和执行配置共同决定续跑身份。"""
    spec = {
        'task': {k: v for k, v in task.items() if not k.startswith('_')},
        'model': model,
        'harness': harness_metadata(name),
        'image': os.getenv('EVAL_IMAGE', ''),
        'endpoint': os.getenv('EVAL_LLM_BASE_URL', ''),
        'protocol': os.getenv('EVAL_LLM_PROTOCOL', 'openai'),
        'context': os.getenv('EVAL_CONTEXT_LIMIT', '131072'),
        'output': os.getenv('EVAL_MAX_OUTPUT_TOKENS', '32768'),
        'adapter_version': 1,
    }
    if os.getenv('EVAL_TOOL_ADAPTER_PROFILE'):
        # This module is also bundled into other harness images without the host
        # relay adapter. Import only in the opt-in host identity path.
        from lfm_tool_adapter import configured_profile, metadata, normalize_profile
        profile = configured_profile()
        normalize_profile(profile, model)
        if name != 'opencode':
            raise ValueError('LFM tool adapter currently supports only OpenCode')
        spec['tool_adapter'] = metadata(profile)
    if backend != 'e2b':
        spec['backend'] = backend
    payload = json.dumps(spec, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(payload.encode()).hexdigest()


def text_content(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return '\n'.join(
            str(part.get('text', ''))
            for part in value
            if isinstance(part, dict) and part.get('type') == 'text'
        )
    return '' if value is None else json.dumps(value, ensure_ascii=False)


def dsh_steps(events: list) -> list:
    """补齐 Harbor DSH 转换器未覆盖的工具事件和每步用量。

    字段来自 DSH SDK 的 session.event：tool/call.data.callId，
    tool/result.data.message.content[].toolCallId。未知工具结构直接报错。
    """
    steps = []
    by_position = {}
    calls = {}
    for event in events:
        kind = event.get('type')
        if kind not in ('assistant/message', 'tool/call', 'tool/result'):
            continue
        data = event['data']
        position = (data['turn'], data['step'])
        step = by_position.get(position)
        if step is None:
            step = {
                'step_id': len(steps) + 1,
                'source': 'agent',
                'message': '',
            }
            steps.append(step)
            by_position[position] = step
        if kind == 'assistant/message':
            content = data['message']['content']
            step['message'] = text_content(content)
            step['reasoning_content'] = '\n'.join(
                part.get('text', '')
                for part in content
                if part.get('type') == 'reasoning'
            )
            usage = data.get('usage') or {}
            step['metrics'] = {
                'prompt_tokens': (usage.get('inputTokens') or 0)
                + (usage.get('cacheReadTokens') or 0),
                'completion_tokens': usage.get('outputTokens'),
                'cached_tokens': usage.get('cacheReadTokens'),
            }
        elif kind == 'tool/call':
            call_id = data['callId']
            if call_id in calls:
                raise ValueError(f'DSH 工具调用 ID 重复: {call_id}')
            arguments = data['arguments']
            if isinstance(arguments, str):
                try:
                    arguments = json.loads(arguments)
                except ValueError:
                    # 保留模型实际给出的畸形参数，不能伪造成空对象。
                    arguments = {'_raw_arguments': arguments}
            step.setdefault('tool_calls', []).append(
                {
                    'tool_call_id': call_id,
                    'function_name': data['name'],
                    'arguments': arguments,
                }
            )
            calls[call_id] = step
        else:
            blocks = data['message']['content']
            results = [p for p in blocks if p.get('type') == 'tool-result']
            if not results:
                raise ValueError('DSH 工具返回结构无法解析')
            for block in results:
                call_id = block['toolCallId']
                if call_id not in calls:
                    raise ValueError('DSH 工具返回没有对应调用')
                observation = calls[call_id].setdefault(
                    'observation',
                    {'results': []},
                )
                observation['results'].append(
                    {
                        'source_call_id': call_id,
                        'content': block['content'],
                        'is_error': bool(block.get('isError')),
                    }
                )
    return steps


def atif_messages(trajectory: dict, turn: int, start: int = 0) -> list:
    """转为现有 viewer 的消息结构；原始 ATIF 另行保存，不丢弃来源。"""
    steps = trajectory.get('steps') or []
    observations = {}
    for step in steps:
        for result in (step.get('observation') or {}).get('results', []):
            call_id = result.get('source_call_id')
            if call_id:
                observations.setdefault(call_id, []).append(result)
    messages = []
    for index, step in enumerate(steps[start:], start):
        source = step.get('source')
        if source not in ('user', 'agent'):
            continue
        parts = []
        content = text_content(step.get('message'))
        if content:
            parts.append({'type': 'text', 'text': content})
        if step.get('reasoning_content'):
            parts.append(
                {
                    'type': 'reasoning',
                    'text': step['reasoning_content'],
                }
            )
        for call in step.get('tool_calls') or []:
            call_id = call.get('tool_call_id')
            results = observations.get(call_id, [])
            failed = any(
                r.get('is_error') or (r.get('extra') or {}).get('is_error')
                for r in results
            )
            status = 'error' if failed else 'completed'
            parts.append(
                {
                    'type': 'tool',
                    'tool': call.get('function_name'),
                    'callID': call_id,
                    'state': {
                        'status': status if results else 'running',
                        'input': call.get('arguments'),
                        'output': '\n'.join(
                            text_content(r.get('content')) for r in results
                        ),
                    },
                }
            )
        metrics = step.get('metrics') or {}
        messages.append(
            {
                'info': {
                    'id': f'harness-{turn}-{index}',
                    'role': 'assistant' if source == 'agent' else 'user',
                    'finish': (
                        'tool-calls' if step.get('tool_calls') else 'stop'
                    )
                    if source == 'agent'
                    else None,
                    'tokens': {
                        'input': metrics.get('prompt_tokens') or 0,
                        'output': metrics.get('completion_tokens') or 0,
                        'cache': {'read': metrics.get('cached_tokens') or 0},
                    },
                },
                'parts': parts,
                'source_format': trajectory.get('schema_version'),
            }
        )
    return messages
