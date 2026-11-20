#!/usr/bin/env python3
"""Local tests for switching OpenCode models without creating a sandbox."""

from __future__ import annotations

import json
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from opencode_runtime_config import (
    DEFAULT_MODEL_ID,
    SANDBOX_OPENCODE_CONFIG,
    configured_extra_body,
    normalize_extra_body,
    render_runtime_opencode_config,
    selected_model_id,
    sync_runtime_opencode_config,
    validate_opencode_version,
)


ROUTER_MODEL_ID = (
    "/user/lvhongya/sft_minicpm5_2.6b_0709_exp_model/"
    "minicpm5_2.6b_model.job_771115_sft_think_step_660"
)


class OpenCodeRuntimeConfigTest(unittest.TestCase):
    def setUp(self) -> None:
        self.environment = patch.dict("os.environ", {"EVAL_LLM_EXTRA_BODY": ""})
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "opencode.json"
        self.base_config = {
            "provider": {
                "openai": {
                    "npm": "@ai-sdk/openai-compatible",
                    "options": {
                        "baseURL": "{env:EVAL_LLM_BASE_URL}",
                        "apiKey": "{env:EVAL_LLM_API_KEY}",
                    },
                    "models": {
                        DEFAULT_MODEL_ID: {
                            "name": "Candidate Model Under Test",
                            "tool_call": True,
                            "limit": {"context": 32768, "output": 8192},
                        }
                    },
                }
            },
            "model": f"openai/{DEFAULT_MODEL_ID}",
            "small_model": f"openai/{DEFAULT_MODEL_ID}",
            "permission": {"question": "deny"},
        }
        self.path.write_text(
            json.dumps(self.base_config, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    def test_missing_or_empty_environment_keeps_deepseek_default(self) -> None:
        self.assertEqual(selected_model_id({}), DEFAULT_MODEL_ID)
        self.assertEqual(selected_model_id({"EVAL_LLM_MODEL": "  "}), DEFAULT_MODEL_ID)

    def test_custom_environment_model_is_trimmed_without_changing_path(self) -> None:
        self.assertEqual(
            selected_model_id({"EVAL_LLM_MODEL": f"  {ROUTER_MODEL_ID}  "}),
            ROUTER_MODEL_ID,
        )

    def test_default_runtime_configuration_matches_checked_in_defaults(self) -> None:
        actual = json.loads(render_runtime_opencode_config(self.path, DEFAULT_MODEL_ID))
        self.assertEqual(actual, self.base_config)

    def test_router_model_is_registered_without_removing_deepseek(self) -> None:
        original = self.path.read_text(encoding="utf-8")
        actual = json.loads(render_runtime_opencode_config(self.path, ROUTER_MODEL_ID))
        models = actual["provider"]["openai"]["models"]

        self.assertEqual(set(models), {DEFAULT_MODEL_ID, ROUTER_MODEL_ID})
        self.assertEqual(models[ROUTER_MODEL_ID], models[DEFAULT_MODEL_ID])
        self.assertTrue(models[ROUTER_MODEL_ID]["tool_call"])
        self.assertEqual(models[ROUTER_MODEL_ID]["limit"], {"context": 32768, "output": 8192})
        self.assertEqual(actual["model"], f"openai/{ROUTER_MODEL_ID}")
        self.assertEqual(actual["small_model"], f"openai/{ROUTER_MODEL_ID}")
        self.assertEqual(actual["provider"]["openai"]["options"], self.base_config["provider"]["openai"]["options"])
        self.assertEqual(self.path.read_text(encoding="utf-8"), original)

    def test_existing_custom_model_configuration_is_preserved(self) -> None:
        custom = {
            "name": "Custom candidate",
            "tool_call": True,
            "limit": {"context": 16384, "output": 4096},
        }
        self.base_config["provider"]["openai"]["models"][ROUTER_MODEL_ID] = custom
        self.path.write_text(json.dumps(self.base_config), encoding="utf-8")

        actual = json.loads(render_runtime_opencode_config(self.path, ROUTER_MODEL_ID))

        self.assertEqual(actual["provider"]["openai"]["models"][ROUTER_MODEL_ID], custom)

    def test_runtime_configuration_is_written_only_to_sandbox(self) -> None:
        writes = []
        sandbox = types.SimpleNamespace(
            files=types.SimpleNamespace(write=lambda path, value: writes.append((path, value)))
        )

        sync_runtime_opencode_config(sandbox, self.path, ROUTER_MODEL_ID)

        self.assertEqual(len(writes), 1)
        self.assertEqual(writes[0][0], SANDBOX_OPENCODE_CONFIG)
        self.assertEqual(json.loads(writes[0][1])["model"], f"openai/{ROUTER_MODEL_ID}")

    def test_missing_provider_models_has_actionable_error(self) -> None:
        self.path.write_text(json.dumps({"provider": {"openai": {}}}), encoding="utf-8")

        with self.assertRaisesRegex(ValueError, "provider.openai.models"):
            render_runtime_opencode_config(self.path, ROUTER_MODEL_ID)

    def test_empty_provider_models_has_actionable_error(self) -> None:
        self.path.write_text(
            json.dumps({"provider": {"openai": {"models": {}}}}),
            encoding="utf-8",
        )

        with self.assertRaisesRegex(ValueError, "at least one model"):
            render_runtime_opencode_config(self.path, ROUTER_MODEL_ID)

    def write_base(self) -> None:
        self.path.write_text(json.dumps(self.base_config), encoding="utf-8")

    def test_extra_body_accepts_only_verified_request_parameters(self) -> None:
        self.assertEqual(normalize_extra_body({}), {})
        valid = (
            {"chat_template_kwargs": {"enable_thinking": False}},
            {"chat_template_kwargs": {"enable_thinking": True}},
            {"reasoning_effort": "xhigh"},
            {
                "chat_template_kwargs": {"enable_thinking": False},
                "reasoning_effort": "high",
            },
            {
                "chat_template_kwargs": {"enable_thinking": True},
                "temperature": 1,
                "top_p": 0.95,
                "top_k": 20,
                "min_p": 0,
                "presence_penalty": 0,
                "repetition_penalty": 1,
            },
        )
        for body in valid:
            actual = normalize_extra_body(body)
            self.assertEqual(actual, body)
            self.assertIsNot(actual, body)
            if "chat_template_kwargs" in body:
                self.assertIsNot(actual["chat_template_kwargs"], body["chat_template_kwargs"])

        invalid = (
            None, "secret-marker", [], 0, False,
            {"secret-marker": True}, {"chat_template_kwargs": None},
            {"chat_template_kwargs": {}},
            {"chat_template_kwargs": {"enable_thinking": "secret-marker"}},
            {"chat_template_kwargs": {"enable_thinking": 0}},
            {"chat_template_kwargs": {"enable_thinking": False, "secret-marker": True}},
            {"reasoning_effort": "secret-marker"},
            {"reasoning_effort": 1},
            {"reasoning_effort": None},
            {"reasoning_effort": "xhigh", "secret-marker": True},
            {"temperature": "1"},
            {"temperature": True},
            {"top_p": 1.5},
            {"top_k": 0},
            {"top_k": 20.0},
            {"min_p": -0.1},
            {"presence_penalty": 3},
            {"repetition_penalty": 0},
        )
        for body in invalid:
            with self.subTest(body=body), self.assertRaises(ValueError) as raised:
                normalize_extra_body(body)
            self.assertNotIn("secret-marker", str(raised.exception))

    def test_environment_parsing_is_optional_and_redacts_invalid_json(self) -> None:
        for environment in ({}, {"EVAL_LLM_EXTRA_BODY": "  "}, {"EVAL_LLM_EXTRA_BODY": "{}"}):
            self.assertEqual(configured_extra_body(environment), {})
        self.assertEqual(
            configured_extra_body({"EVAL_LLM_EXTRA_BODY": '{"chat_template_kwargs":{"enable_thinking":false}}'}),
            {"chat_template_kwargs": {"enable_thinking": False}},
        )
        self.assertEqual(
            configured_extra_body({"EVAL_LLM_EXTRA_BODY": '{"reasoning_effort":"xhigh"}'}),
            {"reasoning_effort": "xhigh"},
        )
        self.assertEqual(
            configured_extra_body(
                {
                    "EVAL_LLM_EXTRA_BODY": (
                        '{"temperature":1,"top_p":0.95,"top_k":20,'
                        '"min_p":0,"presence_penalty":0,"repetition_penalty":1}'
                    )
                }
            ),
            {
                "temperature": 1,
                "top_p": 0.95,
                "top_k": 20,
                "min_p": 0,
                "presence_penalty": 0,
                "repetition_penalty": 1,
            },
        )
        for raw in ("secret-marker", "null", "[]"):
            with self.subTest(raw=raw), self.assertRaises(ValueError) as raised:
                configured_extra_body({"EVAL_LLM_EXTRA_BODY": raw})
            self.assertNotIn("secret-marker", str(raised.exception))

    def test_explicit_false_and_true_are_native_model_options(self) -> None:
        original = self.path.read_text(encoding="utf-8")
        for enabled in (False, True):
            body = {"chat_template_kwargs": {"enable_thinking": enabled}}
            actual = json.loads(render_runtime_opencode_config(self.path, ROUTER_MODEL_ID, body))
            model = actual["provider"]["openai"]["models"][ROUTER_MODEL_ID]
            self.assertEqual(model["options"], body)
            self.assertTrue(model["tool_call"])
            self.assertEqual(model["limit"], self.base_config["provider"]["openai"]["models"][DEFAULT_MODEL_ID]["limit"])
            self.assertNotIn("options", actual["provider"]["openai"]["models"][DEFAULT_MODEL_ID])
            self.assertEqual(actual["model"], actual["small_model"])
        self.assertEqual(self.path.read_text(encoding="utf-8"), original)

    def test_explicit_reasoning_effort_is_native_model_option(self) -> None:
        original = self.path.read_text(encoding="utf-8")
        body = {"reasoning_effort": "xhigh"}
        actual = json.loads(render_runtime_opencode_config(self.path, ROUTER_MODEL_ID, body))
        model = actual["provider"]["openai"]["models"][ROUTER_MODEL_ID]
        self.assertEqual(model["options"], {"reasoningEffort": "xhigh"})
        self.assertTrue(model["tool_call"])
        self.assertNotIn("options", actual["provider"]["openai"]["models"][DEFAULT_MODEL_ID])
        self.assertEqual(self.path.read_text(encoding="utf-8"), original)

    def test_explicit_sampling_parameters_are_native_model_options(self) -> None:
        original = self.path.read_text(encoding="utf-8")
        body = {
            "temperature": 1,
            "top_p": 0.95,
            "top_k": 20,
            "min_p": 0,
            "presence_penalty": 0,
            "repetition_penalty": 1,
        }
        actual = json.loads(render_runtime_opencode_config(self.path, ROUTER_MODEL_ID, body))
        model = actual["provider"]["openai"]["models"][ROUTER_MODEL_ID]
        self.assertEqual(model["options"], body)
        self.assertTrue(model["tool_call"])
        self.assertNotIn("options", actual["provider"]["openai"]["models"][DEFAULT_MODEL_ID])
        self.assertEqual(actual["model"], actual["small_model"])
        self.assertEqual(self.path.read_text(encoding="utf-8"), original)

    def test_explicit_empty_does_not_inherit_environment_switch(self) -> None:
        with patch.dict("os.environ", {"EVAL_LLM_EXTRA_BODY": '{"chat_template_kwargs":{"enable_thinking":false}}'}):
            inherited = json.loads(render_runtime_opencode_config(self.path, ROUTER_MODEL_ID))
            explicit = json.loads(render_runtime_opencode_config(self.path, ROUTER_MODEL_ID, {}))
        self.assertEqual(inherited["provider"]["openai"]["models"][ROUTER_MODEL_ID]["options"], {"chat_template_kwargs": {"enable_thinking": False}})
        self.assertNotIn("options", explicit["provider"]["openai"]["models"][ROUTER_MODEL_ID])

    def test_existing_model_options_are_merged_and_tool_calls_explicitly_enabled(self) -> None:
        model = self.base_config["provider"]["openai"]["models"][DEFAULT_MODEL_ID]
        model["tool_call"] = False
        model["options"] = {"temperature": 0.2, "chat_template_kwargs": {"custom": "kept", "enable_thinking": True}}
        self.write_base()
        body = {"chat_template_kwargs": {"enable_thinking": False}}
        actual = json.loads(render_runtime_opencode_config(self.path, DEFAULT_MODEL_ID, body))
        result = actual["provider"]["openai"]["models"][DEFAULT_MODEL_ID]
        self.assertTrue(result["tool_call"])
        self.assertEqual(result["options"], {"temperature": 0.2, "chat_template_kwargs": {"custom": "kept", "enable_thinking": False}})

    def test_conflicting_provider_variants_and_agents_are_rejected(self) -> None:
        body = {
            "chat_template_kwargs": {"enable_thinking": False},
            "reasoning_effort": "xhigh",
        }
        cases = (
            ("provider", {"chat_template_kwargs": {"enable_thinking": True}}),
            ("provider", {"reasoningEffort": "high"}),
            ("variant", {"thinking": {"chat_template_kwargs": {"enable_thinking": True}}}),
            ("variant", {"thinking": {"reasoningEffort": "high"}}),
            ("agent", {"build": {"options": {"chat_template_kwargs": {"enable_thinking": True}}}}),
            ("agent", {"build": {"options": {"reasoningEffort": "high"}}}),
            ("agent", {"title": {"model": "openai/another-model"}}),
            ("mode", {"build": {"model": "another/model"}}),
        )
        for location, override in cases:
            with self.subTest(location=location):
                config = json.loads(json.dumps(self.base_config))
                if location == "provider":
                    config["provider"]["openai"]["options"].update(override)
                elif location == "variant":
                    config["provider"]["openai"]["models"][DEFAULT_MODEL_ID]["variants"] = override
                else:
                    config[location] = override
                self.path.write_text(json.dumps(config), encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "conflict"):
                    render_runtime_opencode_config(self.path, DEFAULT_MODEL_ID, body)

    def test_matching_overrides_are_allowed(self) -> None:
        body = {"chat_template_kwargs": {"enable_thinking": False}}
        self.base_config["agent"] = {"build": {"model": f"openai/{DEFAULT_MODEL_ID}", "options": body}}
        self.base_config["provider"]["openai"]["models"][DEFAULT_MODEL_ID]["variants"] = {"same": body}
        self.write_base()
        render_runtime_opencode_config(self.path, DEFAULT_MODEL_ID, body)

    def test_unverified_provider_or_version_rejected_only_for_explicit_mode(self) -> None:
        body = {"chat_template_kwargs": {"enable_thinking": False}}
        self.base_config["provider"]["openai"]["npm"] = "unverified-provider"
        self.write_base()
        with self.assertRaisesRegex(ValueError, "openai-compatible"):
            render_runtime_opencode_config(self.path, DEFAULT_MODEL_ID, body)
        render_runtime_opencode_config(self.path, DEFAULT_MODEL_ID, {})
        validate_opencode_version("1.18.16\n", body)
        validate_opencode_version("other", {})
        with self.assertRaisesRegex(ValueError, "1.18.16"):
            validate_opencode_version("other", body)

    def test_unverified_model_provider_override_is_rejected(self) -> None:
        model = self.base_config["provider"]["openai"]["models"][DEFAULT_MODEL_ID]
        model["provider"] = {"npm": "@ai-sdk/openai"}
        self.write_base()
        with self.assertRaisesRegex(ValueError, "openai-compatible"):
            render_runtime_opencode_config(self.path, DEFAULT_MODEL_ID, {"chat_template_kwargs": {"enable_thinking": False}})

    def test_sync_accepts_explicit_per_model_switch(self) -> None:
        writes = []
        sandbox = types.SimpleNamespace(files=types.SimpleNamespace(write=lambda path, data: writes.append(data)))
        sync_runtime_opencode_config(sandbox, self.path, ROUTER_MODEL_ID, {"chat_template_kwargs": {"enable_thinking": False}})
        config = json.loads(writes[0])
        self.assertIs(config["provider"]["openai"]["models"][ROUTER_MODEL_ID]["options"]["chat_template_kwargs"]["enable_thinking"], False)


if __name__ == "__main__":
    unittest.main()
