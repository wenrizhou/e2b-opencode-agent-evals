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
        self.environment = patch.dict(target.os.environ, {"EVAL_LLM_EXTRA_BODY": "", "EVAL_LLM_REQUIRE_REQUEST_PARAMS": "0", "EVAL_OPENCODE_MODEL": "openai/deepseek-v4-flash-0731"})
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.writes = []
        self.sandbox = types.SimpleNamespace(
            files=types.SimpleNamespace(
                write=lambda path, value: self.writes.append((path, value))
            )
        )
        self.model = "/user/example/checkpoint"
        self.envs = {"EVAL_LLM_API_KEY": "opaque-test-secret"}

    def invoke(self, chat_output: str, dns_output: str = "10.0.0.8 router\n", extra_body=None):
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
                extra_body,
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

    def test_gateway_probe_uses_the_same_explicit_thinking_switch(self) -> None:
        for enabled in (False, True):
            with self.subTest(enabled=enabled):
                self.writes.clear()
                body = {"chat_template_kwargs": {"enable_thinking": enabled}}
                ok, _ = self.invoke("HTTP=200\nCURL_EXIT=0\n", extra_body=body)
                self.assertTrue(ok)
                request = json.loads(self.writes[0][1])
                self.assertEqual(request["chat_template_kwargs"], body["chat_template_kwargs"])
                self.assertEqual(request["messages"], [{"role": "user", "content": "ping"}])

    def test_gateway_probe_inherits_optional_environment_and_explicit_empty_clears_it(self) -> None:
        with patch.dict(target.os.environ, {"EVAL_LLM_EXTRA_BODY": '{"chat_template_kwargs":{"enable_thinking":false}}'}):
            self.invoke("HTTP=200\nCURL_EXIT=0\n")
            self.assertIs(json.loads(self.writes[0][1])["chat_template_kwargs"]["enable_thinking"], False)
            self.writes.clear()
            self.invoke("HTTP=200\nCURL_EXIT=0\n", extra_body={})
            self.assertNotIn("chat_template_kwargs", json.loads(self.writes[0][1]))

    def test_invalid_probe_configuration_fails_before_network_call(self) -> None:
        with patch.object(target, "run") as run, self.assertRaises(ValueError):
            target.probe_model_gateway(self.sandbox, "http://router/v1", self.model, self.envs, {"enable_thinking": False})
        run.assert_not_called()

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
                    "EVAL_LLM_EXTRA_BODY": '{"chat_template_kwargs":{"enable_thinking":false}}',
                    "EVAL_OPENCODE_MODEL": f"openai/{target.selected_model_id()}",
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
        self.assertEqual(json.loads(sandbox_envs["EVAL_LLM_EXTRA_BODY"]), {"chat_template_kwargs": {"enable_thinking": False}})
        self.assertNotIn("opaque-upstream-secret", json.dumps(captured))

    def test_full_smoke_syncs_and_probes_one_identical_model_configuration(self) -> None:
        body = {"chat_template_kwargs": {"enable_thinking": False}}
        results = [
            types.SimpleNamespace(stdout="x86_64", stderr="", exit_code=0),
            types.SimpleNamespace(stdout="Python 3", stderr="", exit_code=0),
            types.SimpleNamespace(stdout="rg", stderr="", exit_code=0),
            types.SimpleNamespace(stdout="/opt/opencode/bin/opencode\n1.18.16\nmodels.json OK\n", stderr="", exit_code=0),
            types.SimpleNamespace(stdout="000", stderr="", exit_code=0),
            types.SimpleNamespace(stdout="200", stderr="", exit_code=0),
        ]
        with (
            patch.dict(target.os.environ, {"EVAL_LLM_EXTRA_BODY": json.dumps(body), "E2B_MODEL_RELAY": "0", "EVAL_LLM_MODEL": self.model, "EVAL_OPENCODE_MODEL": f"openai/{self.model}"}),
            patch.object(target, "SMOKE_LEVEL", "full"),
            patch.object(target, "run", side_effect=results),
            patch.object(target, "sync_runtime_opencode_config") as sync,
            patch.object(target, "probe_model_gateway", return_value=True) as probe,
            patch.object(target, "drive_via_serve", return_value=True) as drive,
            contextlib.redirect_stdout(io.StringIO()) as output,
        ):
            self.assertTrue(target.smoke(self.sandbox))
        self.assertEqual(sync.call_args.args[2:], (self.model, body))
        self.assertEqual(probe.call_args.args[-1], body)
        self.assertEqual(json.loads(drive.call_args.args[1]["EVAL_LLM_EXTRA_BODY"]), body)
        self.assertIn('"enable_thinking": false', output.getvalue())

    def test_smoke_continues_when_optional_rg_is_missing(self) -> None:
        results = [
            types.SimpleNamespace(stdout="x86_64", stderr="", exit_code=0),
            types.SimpleNamespace(stdout="Python 3", stderr="", exit_code=0),
            types.SimpleNamespace(stdout="", stderr="rg: command not found", exit_code=127),
            types.SimpleNamespace(stdout="/opt/opencode/bin/opencode\n1.18.16\nmodels.json OK\n", stderr="", exit_code=0),
            types.SimpleNamespace(stdout="000", stderr="", exit_code=0),
            types.SimpleNamespace(stdout="200", stderr="", exit_code=0),
        ]
        with (
            patch.object(target, "SMOKE_LEVEL", "full"),
            patch.object(target, "run", side_effect=results) as run,
            patch.object(target, "sync_runtime_opencode_config"),
            patch.object(target, "probe_model_gateway", return_value=True),
            patch.object(target, "drive_via_serve", return_value=True),
            contextlib.redirect_stdout(io.StringIO()) as output,
        ):
            self.assertTrue(target.smoke(self.sandbox))
        self.assertEqual([call.args[1] for call in run.call_args_list[:3]],
                         ["uname -m", "python --version", "rg --version"])
        self.assertIn("unavailable (exit=127)", output.getvalue())
        self.assertIn("rg: command not found", output.getvalue())

    def test_smoke_stops_when_required_environment_check_fails(self) -> None:
        for command in ("uname -m", "python --version"):
            results = []
            if command == "python --version":
                results.append(types.SimpleNamespace(stdout="x86_64", stderr="", exit_code=0))
            results.append(types.SimpleNamespace(stdout="", stderr="required check failed", exit_code=127))
            with (
                self.subTest(command=command),
                patch.object(target, "run", side_effect=results) as run,
                patch.object(target, "sync_runtime_opencode_config") as sync,
                patch.object(target, "probe_model_gateway") as probe,
                contextlib.redirect_stdout(io.StringIO()) as output,
                self.assertRaisesRegex(AssertionError, "required check failed"),
            ):
                target.smoke(self.sandbox)
            self.assertEqual(run.call_args.args[1], command)
            self.assertIn("exit=127", output.getvalue())
            sync.assert_not_called()
            probe.assert_not_called()

    def test_full_smoke_rejects_unverified_opencode_before_model_calls(self) -> None:
        results = [
            types.SimpleNamespace(stdout="x86_64", stderr="", exit_code=0),
            types.SimpleNamespace(stdout="Python 3", stderr="", exit_code=0),
            types.SimpleNamespace(stdout="rg", stderr="", exit_code=0),
            types.SimpleNamespace(stdout="/opt/opencode/bin/opencode\n1.99.0\nmodels.json OK\n", stderr="", exit_code=0),
        ]
        with (
            patch.dict(target.os.environ, {"EVAL_LLM_EXTRA_BODY": '{"chat_template_kwargs":{"enable_thinking":false}}'}),
            patch.object(target, "run", side_effect=results),
            patch.object(target, "probe_model_gateway") as probe,
            contextlib.redirect_stdout(io.StringIO()),
            self.assertRaisesRegex(ValueError, "1.18.16"),
        ):
            target.smoke(self.sandbox)
        probe.assert_not_called()

    def test_strict_mode_configuration_rejected_before_sandbox_creation(self) -> None:
        for relay_mode, extra in (("0", {"chat_template_kwargs": {"enable_thinking": False}}), ("1", {})):
            with (
                self.subTest(relay_mode=relay_mode),
                patch.dict(target.os.environ, {"EVAL_LLM_REQUIRE_REQUEST_PARAMS": "1", "E2B_MODEL_RELAY": relay_mode, "EVAL_LLM_EXTRA_BODY": json.dumps(extra)}),
                patch.object(target.Sandbox, "create", create=True) as create,
                self.assertRaisesRegex(ValueError, "requires relay mode and nonempty"),
            ):
                target.create_sandbox()
            create.assert_not_called()

    def test_conflicting_model_override_rejected_before_sandbox_creation(self) -> None:
        with (
            patch.dict(target.os.environ, {"EVAL_LLM_EXTRA_BODY": '{"chat_template_kwargs":{"enable_thinking":false}}', "EVAL_OPENCODE_MODEL": "other/model"}),
            patch.object(target.Sandbox, "create", create=True) as create,
            self.assertRaisesRegex(ValueError, "EVAL_OPENCODE_MODEL"),
        ):
            target.create_sandbox()
        create.assert_not_called()

    def test_full_smoke_fails_when_strict_relay_rejects_any_inference(self) -> None:
        results = [
            types.SimpleNamespace(stdout="x86_64", stderr="", exit_code=0),
            types.SimpleNamespace(stdout="Python 3", stderr="", exit_code=0),
            types.SimpleNamespace(stdout="rg", stderr="", exit_code=0),
            types.SimpleNamespace(stdout="/opt/opencode/bin/opencode\n1.18.16\nmodels.json OK\n", stderr="", exit_code=0),
            types.SimpleNamespace(stdout="000", stderr="", exit_code=0),
            types.SimpleNamespace(stdout="200", stderr="", exit_code=0),
        ]
        stopped = []
        relay = types.SimpleNamespace(
            request_count=2, last_error=None,
            client_envs=lambda env: env,
            wait_until_idle=lambda: None,
            request_audit=lambda: {"strict": True, "rejected_requests": 1, "requests": []},
            stop=lambda: stopped.append(True),
        )
        with (
            patch.dict(target.os.environ, {"EVAL_LLM_EXTRA_BODY": '{"chat_template_kwargs":{"enable_thinking":false}}', "EVAL_LLM_REQUIRE_REQUEST_PARAMS": "1", "E2B_MODEL_RELAY": "1"}),
            patch.object(target, "SMOKE_LEVEL", "full"),
            patch.object(target, "run", side_effect=results),
            patch.object(target, "sync_runtime_opencode_config"),
            patch.object(target, "start_model_relay_from_env", return_value=relay),
            patch.object(target, "probe_model_gateway", return_value=True),
            patch.object(target, "drive_via_serve", return_value=True),
            contextlib.redirect_stdout(io.StringIO()) as output,
        ):
            self.assertFalse(target.smoke(self.sandbox))
        self.assertTrue(stopped)
        self.assertIn('MODEL_REQUEST_AUDIT=', output.getvalue())
        self.assertIn('"rejected_requests": 1', output.getvalue())


if __name__ == "__main__":
    unittest.main()
