#!/usr/bin/env python3
"""End-to-end local tests for the E2B filesystem model relay protocol."""

from __future__ import annotations

import json
import tempfile
import threading
import types
import unittest
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from e2b_model_relay import E2BModelRelay, upstream_url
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
        self.server.last_request = json.loads(self.rfile.read(length))
        self.server.last_authorization = self.headers.get("Authorization")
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

        with urllib.request.urlopen(request, timeout=15) as response:
            actual = response.read()
            content_type = response.headers.get("Content-Type")

        self.assertEqual(actual, SSE_BODY)
        self.assertEqual(content_type, "text/event-stream")
        self.assertTrue(self.upstream.last_request["stream"])
        self.assertEqual(self.upstream.last_authorization, "Bearer upstream-secret")
        self.assertEqual(self.relay.request_count, 1)
        self.assertEqual(list(self.spool.iterdir()), [])

    def test_models_get_is_forwarded(self):
        url = f"http://127.0.0.1:{self.sandbox_server.server_port}/v1/models"
        with urllib.request.urlopen(url, timeout=15) as response:
            payload = json.loads(response.read())

        self.assertEqual(payload, {"object": "list", "data": []})
        self.assertEqual(self.relay.request_count, 1)

    def test_v1_path_is_not_duplicated(self):
        self.assertEqual(
            upstream_url("https://router.example/v1", "/v1/chat/completions?x=1"),
            "https://router.example/v1/chat/completions?x=1",
        )


if __name__ == "__main__":
    unittest.main()
