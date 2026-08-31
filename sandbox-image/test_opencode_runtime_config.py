#!/usr/bin/env python3
"""Local tests for switching OpenCode models without creating a sandbox."""

from __future__ import annotations

import json
import tempfile
import types
import unittest
from pathlib import Path

from opencode_runtime_config import (
    DEFAULT_MODEL_ID,
    SANDBOX_OPENCODE_CONFIG,
    render_runtime_opencode_config,
    selected_model_id,
    sync_runtime_opencode_config,
)


ROUTER_MODEL_ID = (
    "/user/lvhongya/sft_minicpm5_2.6b_0709_exp_model/"
    "minicpm5_2.6b_model.job_771115_sft_think_step_660"
)


class OpenCodeRuntimeConfigTest(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "opencode.json"
        self.base_config = {
            "provider": {
                "openai": {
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


if __name__ == "__main__":
    unittest.main()
