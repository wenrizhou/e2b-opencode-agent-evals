"""Opt-in LFM response normalization; never executes tools or requests resampling.

Only explicit, standalone sentinels in visible content are executable candidates.
Native tool_calls always win. Unknown/ambiguous syntax and schemas fail closed.
"""
from __future__ import annotations

import ast
import hashlib
import json
import math
import os
import re
import warnings
from typing import Any, Mapping

PROFILE = 'lfm25'
VERSION = 1
START = '<|tool_call_start|>'
END = '<|tool_call_end|>'
ALIASES = {'execute_bash': 'bash', 'execute_shell': 'bash'}


class AdapterError(ValueError):
    """A candidate cannot safely be converted (message contains no model text)."""


def normalize_profile(value: Any, model_id: str | None) -> str:
    if value in (None, ''):
        return ''
    if value != PROFILE:
        raise ValueError('Unknown tool adapter profile')
    # Require the actual gateway model ID, not the human-readable experiment name.
    if not isinstance(model_id, str) or not re.search(r'(^|[/_.-])lfm2(?:[._-]|$)', model_id, re.I):
        raise ValueError('lfm25 tool adapter requires an LFM2/LFM2.5 model ID')
    return PROFILE


def configured_profile(environ: Mapping[str, str] | None = None) -> str:
    values = os.environ if environ is None else environ
    profile = normalize_profile(values.get('EVAL_TOOL_ADAPTER_PROFILE', ''), values.get('EVAL_LLM_MODEL', ''))
    if profile:
        if values.get('E2B_MODEL_RELAY', '0').lower() not in {'1', 'true', 'yes', 'on'}:
            raise ValueError('LFM tool adapter requires relay connection mode')
        if values.get('EVAL_LLM_PROTOCOL', 'openai') != 'openai':
            raise ValueError('LFM tool adapter requires OpenAI-compatible protocol')
        if values.get('EVAL_HARNESS', 'opencode') != 'opencode':
            raise ValueError('LFM tool adapter currently supports only OpenCode')
    return profile


def metadata(profile: str) -> dict:
    return {'profile': profile, 'version': VERSION, 'resampling': False, 'format_prompt': False}


def _validate(value: Any, schema: Any, root: dict, depth: int = 0) -> None:
    """Validate the JSON-schema subset used by OpenCode tool definitions.

    Unsupported assertions are rejected rather than silently ignored. No dependency
    downloads, schema coercion, default insertion, or remote reference resolution.
    """
    if depth > 40:
        raise AdapterError('schema_depth')
    if schema is True:
        return
    if schema is False or not isinstance(schema, dict):
        raise AdapterError('schema_rejected')
    annotations = {'title', 'description', 'default', 'examples', '$schema', '$id', '$defs',
                   'definitions', 'deprecated', 'readOnly', 'writeOnly', '$comment', 'format'}
    supported = {'$ref', 'type', 'properties', 'required', 'additionalProperties', 'items',
                 'anyOf', 'oneOf', 'allOf', 'enum', 'const', 'minimum', 'maximum',
                 'exclusiveMinimum', 'exclusiveMaximum', 'minLength', 'maxLength',
                 'pattern', 'minItems', 'maxItems', 'uniqueItems', 'minProperties', 'maxProperties'}
    if set(schema) - annotations - supported:
        raise AdapterError('unsupported_schema')
    if '$ref' in schema:
        ref = schema['$ref']
        if not isinstance(ref, str) or not ref.startswith('#/'):
            raise AdapterError('unsupported_schema_ref')
        target = root
        try:
            for segment in ref[2:].split('/'):
                target = target[segment.replace('~1', '/').replace('~0', '~')]
        except (KeyError, TypeError):
            raise AdapterError('invalid_schema_ref') from None
        _validate(value, target, root, depth + 1)
    for key in ('anyOf', 'oneOf', 'allOf'):
        if key in schema:
            matches = 0
            for branch in schema[key]:
                try:
                    _validate(value, branch, root, depth + 1)
                    matches += 1
                except AdapterError:
                    pass
            if (key == 'anyOf' and not matches or key == 'oneOf' and matches != 1
                    or key == 'allOf' and matches != len(schema[key])):
                raise AdapterError('schema_union')
    # Python bool is an int subclass; JSON schema treats them separately.
    checks = {'object': isinstance(value, dict), 'array': isinstance(value, list),
              'string': isinstance(value, str), 'boolean': type(value) is bool,
              'null': value is None, 'integer': type(value) is int,
              'number': type(value) in (int, float) and math.isfinite(value)}
    expected = schema.get('type')
    if expected is not None:
        types = expected if isinstance(expected, list) else [expected]
        if not any(checks.get(t, False) for t in types):
            raise AdapterError('argument_type')
    encoded = json.dumps(value, sort_keys=True, allow_nan=False)
    if 'enum' in schema and not any(encoded == json.dumps(v, sort_keys=True) for v in schema['enum']):
        raise AdapterError('argument_enum')
    if 'const' in schema and encoded != json.dumps(schema['const'], sort_keys=True):
        raise AdapterError('argument_const')
    if isinstance(value, dict):
        if any(k not in value for k in schema.get('required', [])):
            raise AdapterError('required_argument')
        props = schema.get('properties', {})
        for key, item in value.items():
            if key in props:
                _validate(item, props[key], root, depth + 1)
            else:
                _validate(item, schema.get('additionalProperties', True), root, depth + 1)
        if len(value) < schema.get('minProperties', 0) or len(value) > schema.get('maxProperties', math.inf):
            raise AdapterError('object_size')
    elif isinstance(value, list):
        for item in value:
            _validate(item, schema.get('items', True), root, depth + 1)
        if len(value) < schema.get('minItems', 0) or len(value) > schema.get('maxItems', math.inf):
            raise AdapterError('array_size')
        if schema.get('uniqueItems') and len({json.dumps(v, sort_keys=True) for v in value}) != len(value):
            raise AdapterError('array_unique')
    elif isinstance(value, str):
        if len(value) < schema.get('minLength', 0) or len(value) > schema.get('maxLength', math.inf):
            raise AdapterError('string_length')
        if 'pattern' in schema and not re.search(schema['pattern'], value):
            raise AdapterError('string_pattern')
    elif type(value) in (int, float):
        if (value < schema.get('minimum', -math.inf) or value > schema.get('maximum', math.inf)
                or value <= schema.get('exclusiveMinimum', -math.inf)
                or value >= schema.get('exclusiveMaximum', math.inf)):
            raise AdapterError('number_range')


def _literal(node: ast.AST) -> Any:
    # literal_eval also accepts tuples, sets and bytes, which are not JSON values.
    if isinstance(node, ast.Constant) and type(node.value) in (str, int, float, bool, type(None)):
        return node.value
    if isinstance(node, ast.List):
        return [_literal(n) for n in node.elts]
    if isinstance(node, ast.Dict):
        if any(not isinstance(k, ast.Constant) or not isinstance(k.value, str) for k in node.keys):
            raise AdapterError('non_json_literal')
        keys = [k.value for k in node.keys]
        if len(set(keys)) != len(keys):
            raise AdapterError('duplicate_argument')
        return {k: _literal(v) for k, v in zip(keys, node.values)}
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
        value = _literal(node.operand)
        if type(value) in (int, float):
            return -value if isinstance(node.op, ast.USub) else value
    raise AdapterError('non_json_literal')


def _parse(payload: str) -> list[tuple[str, dict, str]]:
    try:
        with warnings.catch_warnings():
            # Do not let Python warnings echo model-generated command text to logs.
            warnings.simplefilter('error', SyntaxWarning)
            warnings.simplefilter('error', DeprecationWarning)
            expr = ast.parse(payload.strip(), mode='eval').body
    except (SyntaxError, SyntaxWarning, DeprecationWarning):
        # Narrow recovery: intact outer envelope, one bash command with raw newlines.
        # No backslashes/embedded quote/extra arguments/nested calls are inferred.
        pattern = (r'\s*(\[)?\s*(bash|execute_bash|execute_shell)\s*\(\s*command\s*=\s*'
                   r"(?P<q>['\"])(?P<command>.*)(?P=q)\s*\)\s*(?(1)\])\s*")
        match = re.fullmatch(pattern, payload, re.S)
        if not match:
            raise AdapterError('ast_failed') from None
        command = match['command']
        if ('\n' not in command or match['q'] in command or '\\' in command
                or START in command or END in command):
            raise AdapterError('ambiguous_recovery')
        return [(match[2], {'command': command}, 'raw_newline_recovery')]
    expressions = expr.elts if isinstance(expr, ast.List) else [expr]
    if not expressions or len(expressions) > 32:
        raise AdapterError('call_count')
    calls = []
    for call in expressions:
        if not isinstance(call, ast.Call) or not isinstance(call.func, ast.Name) or call.args:
            raise AdapterError('unsupported_call_syntax')
        args = {}
        for keyword in call.keywords:
            if keyword.arg is None or keyword.arg in args:
                raise AdapterError('duplicate_or_expanded_argument')
            args[keyword.arg] = _literal(keyword.value)
        calls.append((call.func.id, args, 'none'))
    return calls


def _blocks(content: str) -> list[tuple[int, int, str]]:
    # Only visible, standalone protocol blocks, never quoted code or think content.
    masked = list(content)
    ignored = re.compile(r'```[\s\S]*?(?:```|$)|~~~[\s\S]*?(?:~~~|$)|`[^`\n]*`|<think>[\s\S]*?(?:</think>|$)')
    for match in ignored.finditer(content):
        masked[match.start():match.end()] = ' ' * (match.end() - match.start())
    visible = ''.join(masked)
    markers = list(re.finditer(re.escape(START) + '|' + re.escape(END), visible))
    blocks = []
    for index in range(0, len(markers), 2):
        if (index + 1 >= len(markers) or markers[index].group() != START
                or markers[index + 1].group() != END):
            raise AdapterError('incomplete_or_nested_sentinel')
        start, end = markers[index].start(), markers[index + 1].end()
        if (content[content.rfind('\n', 0, start) + 1:start].strip()
                or content[end:content.find('\n', end) if '\n' in content[end:] else len(content)].strip()):
            raise AdapterError('non_standalone_sentinel')
        blocks.append((start, end, content[markers[index].end():markers[index + 1].start()]))
    return blocks


def _convert(message: dict, finish: str | None, request: dict, seed: str) -> tuple[dict | None, dict]:
    if message.get('tool_calls'):
        return None, {'source': 'native', 'result': 'passthrough', 'repair': 'none'}
    content = message.get('content')
    if not isinstance(content, str) or START not in content and END not in content:
        return None, {'source': 'text', 'result': 'passthrough', 'repair': 'none'}
    audit: dict = {'source': 'sentinel', 'result': 'rejected', 'repair': 'none'}
    try:
        blocks = _blocks(content)
        if not blocks:
            return None, {'source': 'quoted_text', 'result': 'passthrough', 'repair': 'none'}
        if finish != 'stop':
            raise AdapterError('non_stop_finish')
        choice = request.get('tool_choice', 'auto')
        if choice == 'none':
            raise AdapterError('tool_choice_none')
        schemas = {t['function']['name']: t['function']['parameters'] for t in request.get('tools', [])
                   if t.get('type') == 'function' and isinstance(t.get('function'), dict)
                   and isinstance(t['function'].get('parameters'), dict)}
        parsed = [call for _, _, payload in blocks for call in _parse(payload)]
        if any(repair != 'none' for _, _, repair in parsed) and (len(parsed) != 1 or len(blocks) != 1):
            raise AdapterError('recovery_requires_single_call')
        if len(parsed) > 32 or request.get('parallel_tool_calls') is False and len(parsed) > 1:
            raise AdapterError('call_count')
        calls, repairs = [], []
        for index, (original, arguments, repair) in enumerate(parsed):
            name = ALIASES.get(original, original)
            if name not in schemas:
                raise AdapterError('unknown_tool')
            if isinstance(choice, dict) and choice != {'type': 'function', 'function': {'name': name}}:
                raise AdapterError('tool_choice_mismatch')
            if name == 'bash' and (not isinstance(arguments.get('command'), str) or not arguments['command'].strip()):
                raise AdapterError('required_command')
            _validate(arguments, schemas[name], schemas[name])
            arguments_json = json.dumps(arguments, ensure_ascii=False, allow_nan=False)
            digest = hashlib.sha256(f'{seed}:{index}:{name}:{arguments_json}'.encode()).hexdigest()[:24]
            calls.append({'id': f'call_lfm_{digest}', 'type': 'function',
                          'function': {'name': name, 'arguments': arguments_json}})
            repairs.append({'call_id': calls[-1]['id'], 'tool': name, 'original_tool': original,
                            'repair': repair, 'alias_mapped': original != name})
        cleaned = content
        for start, end, _ in reversed(blocks):
            cleaned = cleaned[:start] + cleaned[end:]
        audit.update(result='converted', source='sentinel_recovered' if any(r['repair'] != 'none' for r in repairs)
                     else 'sentinel_ast', calls=repairs, original_content=content,
                     converted_tool_calls=calls, repair='per_call')
        return dict(message, content=cleaned if cleaned.strip() else None, tool_calls=calls), audit
    except (AdapterError, ValueError, TypeError, KeyError, OverflowError, RecursionError) as exc:
        audit.update(reason=str(exc) if isinstance(exc, AdapterError) else 'invalid_payload', original_content=content)
        return None, audit


def adapt_response(body: bytes, content_type: str, request: dict, *, seed: str) -> tuple[bytes, dict]:
    """Normalize buffered JSON or SSE, preserving original bytes when unchanged."""
    audit: dict = {'profile': PROFILE, 'version': VERSION, 'choices': [], 'modified': False,
                   'upstream_sha256': hashlib.sha256(body).hexdigest()}
    try:
        text = body.decode('utf-8')
        if 'text/event-stream' not in content_type:
            result = json.loads(text)
            if not isinstance(result, dict) or not isinstance(result.get('choices'), list):
                raise AdapterError('invalid_response')
            for choice in result['choices']:
                converted, evidence = _convert(choice.get('message') or {}, choice.get('finish_reason'),
                                               request, f'{seed}:{choice.get("index", 0)}')
                audit['choices'].append(evidence)
                if converted is not None:
                    choice['message'] = converted
                    choice['finish_reason'] = 'tool_calls'
                    audit['modified'] = True
            output = json.dumps(result, ensure_ascii=False).encode() if audit['modified'] else body
        else:
            # SSE frames, including multiline data fields; wait for the complete stream.
            events = []
            done = False
            for frame in re.split(r'\n\n+', text.replace('\r\n', '\n')):
                data = '\n'.join(line[5:].lstrip(' ') for line in frame.splitlines() if line.startswith('data:'))
                if not data:
                    continue
                if data.strip() == '[DONE]':
                    done = True
                    continue
                if done:
                    raise AdapterError('event_after_done')
                event = json.loads(data)
                if not isinstance(event, dict) or 'error' in event:
                    raise AdapterError('invalid_sse_event')
                events.append(event)
            if not done:
                raise AdapterError('incomplete_sse')
            positions: dict[int, list[dict]] = {}
            for event in events:
                for choice in event.get('choices', []):
                    positions.setdefault(choice.get('index', 0), []).append(choice)
            for index, choices in positions.items():
                terminal = [c for c in choices if c.get('finish_reason') is not None]
                if len(terminal) != 1 or terminal[0] is not choices[-1]:
                    raise AdapterError('invalid_sse_finish')
                deltas = [c.get('delta') or {} for c in choices]
                message = {'content': ''.join(d.get('content') or '' for d in deltas),
                           'tool_calls': [t for d in deltas for t in d.get('tool_calls') or []]}
                converted, evidence = _convert(message, terminal[0]['finish_reason'], request, f'{seed}:{index}')
                audit['choices'].append(evidence)
                if converted is None:
                    continue
                content_positions = [c for c in choices if 'content' in (c.get('delta') or {})]
                for choice in content_positions:
                    choice['delta'].pop('content')
                if converted['content'] is not None:
                    content_positions[0]['delta']['content'] = converted['content']
                terminal[0].setdefault('delta', {})['tool_calls'] = [dict(call, index=i)
                                                                   for i, call in enumerate(converted['tool_calls'])]
                terminal[0]['finish_reason'] = 'tool_calls'
                audit['modified'] = True
            output = (''.join('data: ' + json.dumps(e, ensure_ascii=False) + '\n\n' for e in events)
                      + 'data: [DONE]\n\n').encode() if audit['modified'] else body
    except (AdapterError, ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError):
        # Never forward a partially converted response or infer commands from a broken stream.
        output = body
        audit.update(modified=False, result='rejected', reason='invalid_response_envelope')
    audit['returned_sha256'] = hashlib.sha256(output).hexdigest()
    return output, audit
