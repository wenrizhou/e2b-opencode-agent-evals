#!/usr/bin/env python3
"""Gateway smoke-probe tests that do not require E2B or network access."""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch


def load_target():
    fake_dotenv = types.ModuleType("dotenv")
    fake_dotenv.load_dotenv = lambda *args, **kwargs: None
    fake_e2b = types.ModuleType("e2b")
    fake_e2b.Sandbox = type("Sandbox", (), {})
    spec = importlib.util.spec_from_file_location(
        "gateway_probe_create_eval_sandbox",
        Path(__file__).with_name("create_eval_sandbox.py"),
    )
    target = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, {"dotenv": fake_dotenv, "e2b": fake_e2b}):
        spec.loader.exec_module(target)
    return target


target = load_target()


class ModelGatewayProbeTest(unittest.TestCase):
    def setUp(self) -> None:
        self.writes = []
        self.sandbox = types.SimpleNamespace(
            files=types.SimpleNamespace(
                write=lambda path, value: self.writes.append((path, value))
            )
        )
        self.model = "/user/example/checkpoint"
        self.envs = {"EVAL_LLM_API_KEY": "opaque-test-secret"}

    def invoke(self, chat_output: str, dns_output: str = "10.0.0.8 router\n"):
        results = [
            types.SimpleNamespace(stdout=dns_output, stderr=""),
            types.SimpleNamespace(stdout="SANDBOX_PROXY_SET=False\n", stderr=""),
            types.SimpleNamespace(stdout=chat_output, stderr=""),
        ]
        output = io.StringIO()
        with patch.object(target, "run", side_effect=results), contextlib.redirect_stdout(output):
            ok = target.probe_model_gateway(
                self.sandbox,
                "https://beijing-router.modelbest.co/v1",
                self.model,
                self.envs,
            )
        return ok, output.getvalue()

    def test_http_200_and_successful_curl_allow_agent_smoke(self) -> None:
        ok, output = self.invoke(
            'HTTP=200\nCURL_EXIT=0\nRESPONSE={"choices":[]}\nCURL_ERROR=\n'
        )

        self.assertTrue(ok)
        self.assertIn("沙箱 DNS", output)
        self.assertEqual(self.writes[0][0], "/tmp/gw_chat_request.json")
        self.assertEqual(json.loads(self.writes[0][1])["model"], self.model)
        self.assertNotIn("opaque-test-secret", self.writes[0][1])

    def test_dns_and_connection_failures_stop_before_agent_wait(self) -> None:
        ok, output = self.invoke(
            "HTTP=000\nCURL_EXIT=6\nRESPONSE=\n"
            "CURL_ERROR=curl: (6) Could not resolve host\n",
            dns_output="DNS_LOOKUP_FAILED\n",
        )

        self.assertFalse(ok)
        self.assertIn("DNS_LOOKUP_FAILED", output)
        self.assertIn("Could not resolve host", output)
        self.assertIn("E2B 沙箱无法正常访问模型网关", output)

    def test_router_http_errors_stop_before_agent_wait(self) -> None:
        ok, output = self.invoke(
            'HTTP=503\nCURL_EXIT=0\nRESPONSE={"error":"no_available_workers"}\n'
            "CURL_ERROR=\n"
        )

        self.assertFalse(ok)
        self.assertIn("HTTP=503", output)
        self.assertIn("no_available_workers", output)
        self.assertIn("已成功连接模型网关", output)
        self.assertNotIn("E2B 沙箱无法正常访问模型网关", output)

    def test_relay_mode_does_not_inject_upstream_key_into_sandbox(self) -> None:
        captured = {}
        sandbox = types.SimpleNamespace(sandbox_id="sandbox-test")

        def create(**kwargs):
            captured.update(kwargs)
            return sandbox

        with (
            patch.dict(
                target.os.environ,
                {
                    "E2B_MODEL_RELAY": "1",
                    "E2B_MODEL_RELAY_PORT": "18081",
                    "EVAL_LLM_BASE_URL": "https://private-router.example/v1",
                    "EVAL_LLM_API_KEY": "opaque-upstream-secret",
                },
                clear=False,
            ),
            patch.object(target.Sandbox, "create", side_effect=create, create=True),
            patch.object(target, "API_KEY", "e2b-key"),
            patch.object(target, "DOMAIN", None),
            patch.object(target, "PROXY", None),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            target.create_sandbox()

        sandbox_envs = captured["envs"]
        self.assertEqual(
            sandbox_envs["EVAL_LLM_BASE_URL"],
            "http://127.0.0.1:18081/v1",
        )
        self.assertEqual(sandbox_envs["EVAL_LLM_API_KEY"], "e2b-local-relay")
        self.assertNotIn("opaque-upstream-secret", json.dumps(captured))


if __name__ == "__main__":
    unittest.main()
