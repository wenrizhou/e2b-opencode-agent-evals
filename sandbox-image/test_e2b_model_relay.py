#!/usr/bin/env python3
"""End-to-end local tests for the E2B filesystem model relay protocol."""

from __future__ import annotations

import base64
import json
import tempfile
import threading
import time
import types
import unittest
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from e2b_model_relay import E2BModelRelay, RequestParameterError, response_evidence, upstream_url
from sandbox_model_relay_server import RelayHTTPServer

SSE_BODY = (
    'data: {"choices":[{"delta":{"role":"assistant","tool_calls":'
    '[{"index":0,"id":"call_1","type":"function","function":'
    '{"name":"read","arguments":"{\\"filePath\\":\\"m.py\\"}"}}]},'
    '"finish_reason":"tool_calls"}]}\n\n'
    "data: [DONE]\n\n"
).encode("utf-8")


class UpstreamHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format, *args):
        return

    def do_GET(self):  # noqa: N802
        body = b'{"object":"list","data":[]}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        self.server.last_body = self.rfile.read(length)
        self.server.last_request = json.loads(self.server.last_body)
        self.server.last_authorization = self.headers.get("Authorization")
        self.server.last_api_key = self.headers.get('x-api-key')
        self.server.last_api_version = self.headers.get('anthropic-version')
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(SSE_BODY)))
        self.end_headers()
        self.wfile.write(SSE_BODY)


class LocalFiles:
    def list(self, path, depth=1):
        return [types.SimpleNamespace(path=str(item)) for item in Path(path).iterdir()]

    def read(self, path, format="text"):
        if format == "bytes":
            return Path(path).read_bytes()
        return Path(path).read_text(encoding="utf-8")

    def write(self, path, data):
        destination = Path(path)
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(data if isinstance(data, bytes) else str(data).encode())


class LocalCommands:
    def run(self, command, *args, **kwargs):
        parts = command.split()
        if len(parts) == 3 and parts[0] == "mv":
            Path(parts[1]).replace(parts[2])
        return types.SimpleNamespace(stdout="", stderr="", exit_code=0)


class E2BModelRelayTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.spool = Path(self.temporary.name) / "spool"
        self.spool.mkdir()

        self.upstream = ThreadingHTTPServer(("127.0.0.1", 0), UpstreamHandler)
        self.upstream_thread = threading.Thread(
            target=self.upstream.serve_forever,
            daemon=True,
        )
        self.upstream_thread.start()

        self.sandbox_server = RelayHTTPServer(("127.0.0.1", 0), self.spool, 10)
        self.sandbox_thread = threading.Thread(
            target=self.sandbox_server.serve_forever,
            daemon=True,
        )
        self.sandbox_thread.start()

        sandbox = types.SimpleNamespace(files=LocalFiles(), commands=LocalCommands())
        upstream_base = f"http://127.0.0.1:{self.upstream.server_port}/v1"
        self.relay = E2BModelRelay(
            sandbox,
            upstream_base,
            "upstream-secret",
            spool_dir=str(self.spool),
            upstream_timeout=10,
            poll_interval=0.01,
            log=lambda message: None,
        )
        self.relay.thread = threading.Thread(target=self.relay.run_loop, daemon=True)
        self.relay.thread.start()

    def tearDown(self):
        self.relay.stop()
        self.sandbox_server.shutdown()
        self.sandbox_server.server_close()
        self.upstream.shutdown()
        self.upstream.server_close()

    def test_buffered_sse_and_tool_calls_are_forwarded_unchanged(self):
        body = json.dumps(
            {
                "model": "/user/example/checkpoint",
                "messages": [{"role": "user", "content": "read m.py"}],
                "stream": True,
                "tools": [{"type": "function", "function": {"name": "read"}}],
            }
        ).encode("utf-8")
        request = urllib.request.Request(
            f"http://127.0.0.1:{self.sandbox_server.server_port}/v1/chat/completions",
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )

        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(request, timeout=15) as response:
            actual = response.read()
            content_type = response.headers.get("Content-Type")

        self.assertEqual(actual, SSE_BODY)
        self.assertEqual(content_type, "text/event-stream")
        self.assertTrue(self.upstream.last_request["stream"])
        self.assertEqual(self.upstream.last_authorization, "Bearer upstream-secret")
        self.assertEqual(self.upstream.last_body, body)
        self.assertEqual(self.relay.request_count, 1)
        # 响应读完后，服务线程才进入 finally 清理队列，等待清理完成。
        deadline = time.monotonic() + 2
        while list(self.spool.iterdir()) and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(list(self.spool.iterdir()), [])

    def test_anthropic_replaces_placeholder_with_host_credential(self):
        request = urllib.request.Request(
            f'http://127.0.0.1:{self.sandbox_server.server_port}/v1/messages',
            data=b'{"model":"example","messages":[]}',
            headers={'x-api-key': 'placeholder-key'}, method='POST',
        )
        with patch.dict('os.environ', {'EVAL_LLM_PROTOCOL': 'anthropic'}):
            with urllib.request.urlopen(request, timeout=15) as response:
                response.read()
        self.assertEqual(self.upstream.last_api_key, 'upstream-secret')
        self.assertEqual(self.upstream.last_api_version, '2023-06-01')

    def test_models_get_is_forwarded(self):
        url = f"http://127.0.0.1:{self.sandbox_server.server_port}/v1/models"
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(url, timeout=15) as response:
            payload = json.loads(response.read())

        self.assertEqual(payload, {"object": "list", "data": []})
        self.assertEqual(self.relay.request_count, 1)

    def test_v1_path_is_not_duplicated(self):
        self.assertEqual(
            upstream_url("https://router.example/v1", "/v1/chat/completions?x=1"),
            "https://router.example/v1/chat/completions?x=1",
        )

    def strict_relay(self, extra_body=None):
        return E2BModelRelay(
            self.relay.sandbox, self.relay.upstream_base_url, "upstream-secret",
            extra_body=extra_body or {"chat_template_kwargs": {"enable_thinking": False}},
            require_params=True, model_id="candidate", log=lambda _: None,
        )

    def test_strict_forwarding_preserves_original_bytes_and_audits_tool_continuation(self):
        relay = self.strict_relay()
        body = b'{ "model":"candidate", "chat_template_kwargs":{"enable_thinking":false}, "messages":[{"role":"user","content":"hi"},{"role":"tool","content":"done"}], "stream":true }'
        response = relay.forward({"method": "POST", "path": "/v1/chat/completions",
                                  "body_base64": base64.b64encode(body).decode()})
        self.assertEqual(response["status"], 200)
        self.assertEqual(self.upstream.last_body, body)
        audit = relay.request_audit()
        self.assertEqual(audit["checked_requests"], 1)
        self.assertEqual(audit["forwarded_requests"], 1)
        self.assertEqual(audit["rejected_requests"], 0)
        request = audit["requests"][0]
        self.assertTrue(request["parameter_match"])
        self.assertIs(request["observed_extra_body"]["chat_template_kwargs"]["enable_thinking"], False)
        self.assertEqual(request["incoming_sha256"], request["forwarded_sha256"])
        self.assertEqual(request["tool_results"], 1)
        self.assertTrue(request["response"]["sse_done"])
        self.assertNotIn("upstream-secret", json.dumps(audit))

    def test_strict_forwarding_preserves_and_audits_reasoning_effort(self):
        relay = self.strict_relay({"reasoning_effort": "xhigh"})
        body = b'{ "model":"candidate", "reasoning_effort":"xhigh", "messages":[{"role":"user","content":"hi"},{"role":"tool","content":"done"}], "stream":true }'
        response = relay.forward({"method": "POST", "path": "/v1/chat/completions",
                                  "body_base64": base64.b64encode(body).decode()})
        self.assertEqual(response["status"], 200)
        self.assertEqual(self.upstream.last_body, body)
        request = relay.request_audit()["requests"][0]
        self.assertTrue(request["parameter_match"])
        self.assertEqual(request["observed_extra_body"], {"reasoning_effort": "xhigh"})
        self.assertEqual(request["tool_results"], 1)

    def test_strict_reasoning_effort_mismatch_never_reaches_upstream(self):
        cases = [
            {"model": "candidate"},
            {"model": "candidate", "reasoning_effort": "high"},
            {"model": "candidate", "reasoning_effort": 1},
            {"model": "other", "reasoning_effort": "xhigh"},
        ]
        for payload in cases:
            with self.subTest(payload=payload):
                relay = self.strict_relay({"reasoning_effort": "xhigh"})
                with self.assertRaises(RequestParameterError):
                    relay.forward({"method": "POST", "path": "/v1/chat/completions",
                                   "body_base64": base64.b64encode(json.dumps(payload).encode()).decode()})
                self.assertFalse(hasattr(self.upstream, "last_body"))
                self.assertTrue(relay.request_audit()["requests"][0]["rejected"])

        relay = self.strict_relay({"reasoning_effort": "xhigh"})
        with self.assertRaises(RequestParameterError):
            relay.forward({"method": "POST", "path": "/v1/chat/completions",
                           "body_base64": base64.b64encode(b"[]").decode()})
        self.assertFalse(hasattr(self.upstream, "last_body"))

    def test_strict_mismatch_never_reaches_upstream(self):
        cases = [
            {"model": "candidate"},
            {"model": "candidate", "chat_template_kwargs": {"enable_thinking": True}},
            {"model": "candidate", "chat_template_kwargs": {"enable_thinking": 0}},
            {"model": "candidate", "chat_template_kwargs": {"enable_thinking": "false"}},
            {"model": "other", "chat_template_kwargs": {"enable_thinking": False}},
        ]
        for payload in cases:
            with self.subTest(payload=payload):
                relay = self.strict_relay()
                with self.assertRaises(RequestParameterError):
                    relay.forward({"method": "POST", "path": "/v1/chat/completions",
                                   "body_base64": base64.b64encode(json.dumps(payload).encode()).decode()})
                self.assertFalse(hasattr(self.upstream, "last_body"))
                audit = relay.request_audit()
                self.assertEqual(audit["forwarded_requests"], 0)
                self.assertEqual(audit["rejected_requests"], 1)

    def test_strict_unknown_endpoint_and_invalid_json_are_blocked(self):
        for path, body in (("/v1/responses", b'{}'), ("/v1/chat/completions", b'not json')):
            with self.subTest(path=path):
                with self.assertRaises(RequestParameterError):
                    self.strict_relay().forward({"method": "POST", "path": path,
                                                "body_base64": base64.b64encode(body).decode()})
        self.assertFalse(hasattr(self.upstream, "last_body"))

    def test_strict_error_response_is_400_without_forwarding(self):
        self.relay.extra_body = {"chat_template_kwargs": {"enable_thinking": False}}
        self.relay.require_params = True
        self.relay.model_id = "candidate"
        request = urllib.request.Request(
            f"http://127.0.0.1:{self.sandbox_server.server_port}/v1/chat/completions",
            data=b'{"model":"candidate"}', method="POST",
            headers={"Content-Type": "application/json"},
        )
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with self.assertRaises(urllib.error.HTTPError) as raised:
            opener.open(request, timeout=15)
        self.assertEqual(raised.exception.code, 400)
        self.assertFalse(hasattr(self.upstream, "last_body"))
        self.assertEqual(self.relay.request_audit()["rejected_requests"], 1)

    def test_no_configuration_does_not_inject_thinking(self):
        body = b'{"model":"candidate","messages":[]}'
        self.relay.forward({"method": "POST", "path": "/v1/chat/completions",
                            "body_base64": base64.b64encode(body).decode()})
        self.assertEqual(self.upstream.last_body, body)
        self.assertNotIn("chat_template_kwargs", self.upstream.last_request)

    def test_response_evidence_distinguishes_absent_usage_and_split_think_tag(self):
        raw = ('data: {"choices":[{"delta":{"content":"<thi","reasoning_content":null}}]}\n\n'
               'data: {"choices":[{"delta":{"content":"nk>abc"},"finish_reason":"stop"}]}\n\n'
               'data: [DONE]\n\n').encode()
        result = response_evidence(raw, "text/event-stream")
        self.assertEqual(result["usage"], [])
        self.assertTrue(result["content_think_tag"])
        self.assertEqual(result["reasoning_fields"]["reasoning_content"], {"null": 1, "missing": 1})


if __name__ == "__main__":
    unittest.main()
