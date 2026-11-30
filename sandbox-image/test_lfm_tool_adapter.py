"""Offline regression tests for LFM protocol normalization and conservative repair."""
import copy
import json
import unittest

from lfm_tool_adapter import END, START, adapt_response, configured_profile, normalize_profile


def tool(name, properties, required):
    return {'type': 'function', 'function': {'name': name, 'parameters': {
        'type': 'object', 'properties': properties, 'required': required,
        'additionalProperties': False}}}


def request():
    return {'model': '/models/LFM2.5-24B-A2B', 'stream': False, 'tools': [
        tool('bash', {'command': {'type': 'string'}, 'timeout': {'type': 'number'}}, ['command']),
        tool('read', {'filePath': {'type': 'string'}, 'offset': {'type': 'integer'}}, ['filePath']),
        tool('write', {'filePath': {'type': 'string'}, 'content': {'type': 'string'}}, ['filePath', 'content']),
        tool('todowrite', {'todos': {'type': 'array', 'items': {'type': 'object', 'properties': {
            'content': {'type': 'string'}, 'status': {'enum': ['pending', 'completed']}},
            'required': ['content', 'status'], 'additionalProperties': False}}}, ['todos'])]}


def block(payload):
    return START + payload + END


def response(content, finish='stop', **message_fields):
    return json.dumps({'id': 'completion-1', 'object': 'chat.completion', 'model': 'LFM2.5',
                       'choices': [{'index': 0, 'message': {'role': 'assistant', 'content': content,
                                                          **message_fields}, 'finish_reason': finish}],
                       'usage': {'prompt_tokens': 21, 'completion_tokens': 12}}).encode()


def sse(events, done=True):
    return (''.join('data: ' + json.dumps(e) + '\n\n' for e in events)
            + ('data: [DONE]\n\n' if done else '')).encode()


def chunk(delta, finish=None, index=0):
    return {'id': 'completion-1', 'object': 'chat.completion.chunk', 'model': 'LFM2.5',
            'choices': [{'index': index, 'delta': delta, 'finish_reason': finish}]}


class LFMToolAdapterTest(unittest.TestCase):
    def convert(self, content, req=None, finish='stop', **fields):
        raw = response(content, finish, **fields)
        output, audit = adapt_response(raw, 'application/json', req or request(), seed='request-1')
        return raw, json.loads(output), audit

    def assert_rejected(self, content, req=None, finish='stop'):
        raw = response(content, finish)
        output, audit = adapt_response(raw, 'application/json', req or request(), seed='request-1')
        self.assertEqual(output, raw)
        self.assertFalse(audit['modified'])
        self.assertEqual(audit['choices'][0]['result'], 'rejected')

    def test_profile_requires_explicit_opt_in_and_lfm_model(self):
        self.assertEqual(normalize_profile(None, 'Qwen3.6'), '')
        self.assertEqual(normalize_profile('', 'LFM2.5-24B-A2B'), '')
        self.assertEqual(normalize_profile('lfm25', '/user/models/LFM2.5-24B-A2B'), 'lfm25')
        for model in ('Qwen3.6-35B-A3B', 'MiniCPM5-15B', 'notlfm2.5', 'lfm20'):
            with self.subTest(model=model), self.assertRaises(ValueError):
                normalize_profile('lfm25', model)
        with self.assertRaises(ValueError):
            normalize_profile('unknown', 'LFM2.5')

    def test_profile_rejects_direct_anthropic_and_other_harnesses(self):
        env = {'EVAL_TOOL_ADAPTER_PROFILE': 'lfm25', 'EVAL_LLM_MODEL': '/models/LFM2.5',
               'E2B_MODEL_RELAY': '1', 'EVAL_LLM_PROTOCOL': 'openai', 'EVAL_HARNESS': 'opencode'}
        self.assertEqual(configured_profile(env), 'lfm25')
        for override in ({'E2B_MODEL_RELAY': '0'}, {'EVAL_LLM_PROTOCOL': 'anthropic'},
                         {'EVAL_HARNESS': 'codex'}):
            with self.subTest(override=override), self.assertRaises(ValueError):
                configured_profile(dict(env, **override))

    def test_valid_calls_support_all_schema_defined_tools_and_wrappers(self):
        cases = ["bash(command='pwd')", "[execute_shell(command='pwd')]",
                 "[read(filePath='/workspace/a.md', offset=1)]",
                 "write(filePath='/workspace/b.md', content='中文\\nsecond line')",
                 "todowrite(todos=[{'content': '步骤一', 'status': 'pending'}])"]
        for payload in cases:
            with self.subTest(payload=payload):
                _, result, audit = self.convert('开始处理\n' + block(payload) + '\n请稍候')
                choice = result['choices'][0]
                self.assertEqual(choice['finish_reason'], 'tool_calls')
                self.assertEqual(choice['message']['content'], '开始处理\n\n请稍候')
                call = choice['message']['tool_calls'][0]
                self.assertIsInstance(json.loads(call['function']['arguments']), dict)
                self.assertEqual(audit['choices'][0]['source'], 'sentinel_ast')
                if 'execute_shell' in payload:
                    self.assertEqual(call['function']['name'], 'bash')
                    self.assertTrue(audit['choices'][0]['calls'][0]['alias_mapped'])

    def test_native_calls_take_precedence_and_are_byte_identical(self):
        raw = response(block("bash(command='pwd')"), 'tool_calls', tool_calls=[{
            'id': 'native-1', 'type': 'function',
            'function': {'name': 'bash', 'arguments': '{"command":"pwd"}'}}])
        output, audit = adapt_response(raw, 'application/json', request(), seed='one')
        self.assertEqual(output, raw)
        self.assertEqual(audit['choices'][0]['source'], 'native')

    def test_raw_newline_recovery_keeps_command_exactly(self):
        command = 'cd /workspace\nls -la'
        for name in ('bash', 'execute_bash'):
            for wrapper in (False, True):
                payload = f"{name}(command='{command}')"
                if wrapper:
                    payload = '[' + payload + ']'
                _, result, audit = self.convert(block(payload))
                call = result['choices'][0]['message']['tool_calls'][0]
                self.assertEqual(json.loads(call['function']['arguments']), {'command': command})
                self.assertEqual(audit['choices'][0]['source'], 'sentinel_recovered')
                self.assertEqual(audit['choices'][0]['calls'][0]['repair'], 'raw_newline_recovery')

    def test_ambiguous_or_incomplete_recovery_is_rejected(self):
        cases = [START + "[bash(command='python /workspace/",
                 block("[bash(command='pwd'"),
                 block("[bash(command='cd /workspace\nls', timeout=10)]"),
                 block("[bash(command='echo 'hi'\npwd')]"),
                 block("[bash(command='echo \\x\npwd')]"),
                 block("[bash(command='pwd\nls'), bash(command='pwd')]"),
                 block("[write(filePath='a', content='a\nb')]"),
                 block("[bash(command='pwd')]" + START)]
        for payload in cases:
            with self.subTest(payload=payload):
                self.assert_rejected(payload)
        self.assert_rejected(block("bash(command='pwd')"), finish='length')
        self.assert_rejected(block("bash(command='pwd\nls')") + '\n' + block("bash(command='pwd')"))

    def test_invalid_schema_and_executable_python_are_rejected(self):
        cases = ["read(path='a')", "read(filePath=3)", "read(filePath='a', offset=True)",
                 "bash(command='pwd', unexpected='x')", "bash(command='')",
                 "unknown(command='pwd')", "bash('pwd')", "bash(**{'command':'pwd'})",
                 "bash(command='a', command='b')", "bash(command=str('pwd'))",
                 "__import__('os').system('pwd')", "bash(command=b'pwd')",
                 "bash(command=('pwd',))", "bash(command=f'pwd')",
                 "todowrite(todos=[{'content': 'x', 'status': 'unknown'}])"]
        for payload in cases:
            with self.subTest(payload=payload):
                self.assert_rejected(block(payload))
        req = request()
        req['tools'][0]['function']['parameters']['not'] = {}
        self.assert_rejected(block("bash(command='pwd')"), req)

    def test_no_tools_and_tool_choice_none_or_forced_are_respected(self):
        for override in ({'tools': []}, {'tool_choice': 'none'},
                         {'tool_choice': {'type': 'function', 'function': {'name': 'read'}}}):
            self.assert_rejected(block("bash(command='pwd')"), dict(request(), **override))

    def test_json_refs_and_unions_match_open_code_schema_shapes(self):
        req = request()
        req['tools'][1]['function']['parameters'] = {
            'type': 'object', 'properties': {'filePath': {'$ref': '#/$defs/path'},
                                           'offset': {'anyOf': [{'type': 'integer'}, {'type': 'null'}]}},
            'required': ['filePath'], 'additionalProperties': False,
            '$defs': {'path': {'type': 'string', 'minLength': 1}}}
        _, _, audit = self.convert(block("read(filePath='a', offset=None)"), req)
        self.assertTrue(audit['modified'])
        self.assert_rejected(block("read(filePath='', offset=None)"), req)

    def test_multiple_calls_preserve_order_and_do_not_deduplicate_commands(self):
        _, result, _ = self.convert(block("[bash(command='pwd'), bash(command='pwd')]"))
        calls = result['choices'][0]['message']['tool_calls']
        self.assertEqual(len(calls), 2)
        self.assertNotEqual(calls[0]['id'], calls[1]['id'])
        self.assert_rejected(block("[bash(command='pwd'), bash(command='pwd')]"),
                             dict(request(), parallel_tool_calls=False))
        self.assert_rejected(block("[bash(command='pwd'), unknown()]"))

    def test_plain_text_quoted_examples_and_reasoning_are_never_executed(self):
        marker = block("bash(command='pwd')")
        for content in ('正常回答', '示例：`' + marker + '`', '```python\n' + marker + '\n```',
                        '~~~\n' + marker + '\n~~~', '<think>\n' + marker + '\n</think>'):
            with self.subTest(content=content):
                raw = response(content, reasoning_content=marker)
                output, audit = adapt_response(raw, 'application/json', request(), seed='one')
                self.assertEqual(output, raw)
                self.assertFalse(audit['modified'])
        self.assert_rejected('> ' + marker)
        self.assert_rejected('格式示例：' + marker)

    def test_split_sse_is_normalized_preserving_reasoning_usage_and_content(self):
        content = '先查看文件\n' + block("[read(filePath='/workspace/a.md')]")
        events = [chunk({'role': 'assistant', 'reasoning_content': '保留思考'}),
                  chunk({'content': content[:9]}), chunk({'content': content[9:27]}),
                  chunk({'content': content[27:]}), chunk({}, 'stop'),
                  {'id': 'completion-1', 'choices': [], 'usage': {'prompt_tokens': 20, 'completion_tokens': 15}}]
        req = dict(request(), stream=True)
        output, audit = adapt_response(sse(events), 'text/event-stream; charset=utf-8', req, seed='one')
        self.assertTrue(audit['modified'])
        decoded = [json.loads(line[6:]) for line in output.decode().splitlines() if line.startswith('data: {')]
        choices = [c for e in decoded for c in e.get('choices', [])]
        self.assertEqual(''.join(c['delta'].get('content', '') for c in choices), '先查看文件\n')
        self.assertEqual(choices[0]['delta']['reasoning_content'], '保留思考')
        self.assertEqual(decoded[-1]['usage'], events[-1]['usage'])
        call = choices[-1]['delta']['tool_calls'][0]
        self.assertEqual(call['index'], 0)
        self.assertEqual(call['function']['name'], 'read')
        self.assertEqual(choices[-1]['finish_reason'], 'tool_calls')
        self.assertTrue(output.endswith(b'data: [DONE]\n\n'))

    def test_native_sse_partial_arguments_are_untouched(self):
        events = [chunk({'content': block("bash(command='pwd')"), 'tool_calls': [
            {'index': 0, 'id': 'native', 'type': 'function', 'function': {'name': 'bash', 'arguments': '{"command":'}}]}),
            chunk({'tool_calls': [{'index': 0, 'function': {'arguments': '"pwd"}'}}]}), chunk({}, 'tool_calls')]
        raw = sse(events)
        output, audit = adapt_response(raw, 'text/event-stream', request(), seed='one')
        self.assertEqual(output, raw)
        self.assertEqual(audit['choices'][0]['source'], 'native')

    def test_incomplete_or_invalid_sse_is_untouched_and_rejected(self):
        events = [chunk({'content': block("bash(command='pwd')")}), chunk({}, 'stop')]
        for raw in (sse(events, done=False), b'data: broken\n\ndata: [DONE]\n\n',
                    sse(events[:-1]), sse(events + [chunk({}, 'length')]),
                    sse(events + [chunk({'content': 'after finish'})])):
            output, audit = adapt_response(raw, 'text/event-stream', request(), seed='one')
            self.assertEqual(output, raw)
            self.assertFalse(audit['modified'])
            self.assertEqual(audit['result'], 'rejected')

    def test_valid_sse_json_multiline_data_and_crlf(self):
        event = chunk({'content': block("bash(command='pwd')")}, 'stop')
        pretty = json.dumps(event, indent=2)
        raw = ('\r\n'.join('data: ' + line for line in pretty.splitlines())
               + '\r\n\r\ndata: [DONE]\r\n\r\n').encode()
        output, audit = adapt_response(raw, 'text/event-stream', request(), seed='one')
        self.assertTrue(audit['modified'])
        self.assertIn(b'"tool_calls"', output)

    def test_multi_choice_and_repeated_processing_do_not_add_calls(self):
        raw = response(block("bash(command='pwd')"))
        first, _ = adapt_response(raw, 'application/json', request(), seed='one')
        second, audit = adapt_response(first, 'application/json', request(), seed='one')
        self.assertEqual(first, second)
        self.assertFalse(audit['modified'])
        raw = json.loads(raw)
        choice = copy.deepcopy(raw['choices'][0])
        choice['index'] = 1
        raw['choices'].append(choice)
        output, _ = adapt_response(json.dumps(raw).encode(), 'application/json', request(), seed='one')
        calls = [c['message']['tool_calls'][0]['id'] for c in json.loads(output)['choices']]
        self.assertNotEqual(calls[0], calls[1])


if __name__ == '__main__':
    unittest.main()
