#!/usr/bin/env python3
"""Create per-run OpenCode model configurations without changing the base file."""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path
from typing import Any, Mapping


DEFAULT_MODEL_ID = "deepseek-v4-flash-0731"
SANDBOX_OPENCODE_CONFIG = "/opt/opencode/config/opencode.json"


def selected_model_id(environ: Mapping[str, str] | None = None) -> str:
    """Keep DeepSeek as the default while allowing arbitrary router model IDs."""
    values = os.environ if environ is None else environ
    return values.get("EVAL_LLM_MODEL", "").strip() or DEFAULT_MODEL_ID


def render_runtime_opencode_config(
    config_path: Path,
    model_id: str | None = None,
) -> str:
    """Register the selected model while preserving the checked-in defaults."""
    selected = model_id or selected_model_id()
    config = json.loads(config_path.read_text(encoding="utf-8"))

    try:
        provider = config["provider"]["openai"]
        models = provider["models"]
    except (KeyError, TypeError) as exc:
        raise ValueError(
            f"OpenCode configuration must define provider.openai.models: {config_path}"
        ) from exc

    if not isinstance(models, dict) or not models:
        raise ValueError(
            f"OpenCode configuration must define at least one model: {config_path}"
        )

    if selected not in models:
        default_model = models.get(DEFAULT_MODEL_ID)
        if default_model is None:
            default_model = next(iter(models.values()))
        if not isinstance(default_model, dict):
            raise ValueError(
                f"OpenCode default model configuration must be an object: {config_path}"
            )

        model_config: dict[str, Any] = copy.deepcopy(default_model)
        model_config["tool_call"] = True
        models[selected] = model_config

    model_reference = f"openai/{selected}"
    config["model"] = model_reference
    config["small_model"] = model_reference

    return json.dumps(config, ensure_ascii=False, indent=2) + "\n"


def sync_runtime_opencode_config(
    sandbox: Any,
    config_path: Path,
    model_id: str | None = None,
) -> None:
    """Write the selected model configuration directly into the sandbox."""
    sandbox.files.write(
        SANDBOX_OPENCODE_CONFIG,
        render_runtime_opencode_config(config_path, model_id),
    )
