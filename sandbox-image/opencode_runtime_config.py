#!/usr/bin/env python3
"""Create per-run OpenCode model configurations without changing the base file."""

from __future__ import annotations

import copy
import json
import math
import os
from pathlib import Path
from typing import Any, Mapping


DEFAULT_MODEL_ID = "deepseek-v4-flash-0731"
SANDBOX_OPENCODE_CONFIG = "/opt/opencode/config/opencode.json"
VERIFIED_OPENCODE_VERSION = "1.18.16"
COMPATIBLE_PROVIDER_NPM = "@ai-sdk/openai-compatible"
SUPPORTED_REASONING_EFFORTS = frozenset({"minimal", "low", "medium", "high", "xhigh"})
SUPPORTED_SAMPLING_KEYS = frozenset({
    "temperature",
    "top_p",
    "top_k",
    "min_p",
    "presence_penalty",
    "repetition_penalty",
})
SUPPORTED_EXTRA_BODY_KEYS = SUPPORTED_SAMPLING_KEYS | {"chat_template_kwargs", "reasoning_effort"}


def normalize_extra_body(value: Any) -> dict[str, Any]:
    """Accept only the request parameters verified with this harness."""
    if not isinstance(value, dict):
        raise ValueError("extra_body must be an object")
    if not value:
        return {}
    unsupported = set(value) - SUPPORTED_EXTRA_BODY_KEYS
    if unsupported:
        raise ValueError(
            "extra_body supports only chat_template_kwargs.enable_thinking, "
            "reasoning_effort, and the verified sampling parameters"
        )

    normalized: dict[str, Any] = {}
    template_kwargs = value.get("chat_template_kwargs")
    if "chat_template_kwargs" in value:
        if (
            not isinstance(template_kwargs, dict)
            or set(template_kwargs) != {"enable_thinking"}
            or type(template_kwargs["enable_thinking"]) is not bool
        ):
            raise ValueError("chat_template_kwargs must contain only boolean enable_thinking")
        normalized["chat_template_kwargs"] = {
            "enable_thinking": template_kwargs["enable_thinking"]
        }

    reasoning_effort = value.get("reasoning_effort")
    if "reasoning_effort" in value:
        if (
            not isinstance(reasoning_effort, str)
            or reasoning_effort not in SUPPORTED_REASONING_EFFORTS
        ):
            raise ValueError(
                "reasoning_effort must be one of: "
                + ", ".join(sorted(SUPPORTED_REASONING_EFFORTS))
            )
        normalized["reasoning_effort"] = reasoning_effort

    for key in SUPPORTED_SAMPLING_KEYS:
        if key not in value:
            continue
        parameter = value[key]
        if key == "top_k":
            if isinstance(parameter, bool) or not isinstance(parameter, int) or parameter < 1:
                raise ValueError("top_k must be an integer greater than or equal to 1")
        else:
            if (
                isinstance(parameter, bool)
                or not isinstance(parameter, (int, float))
                or not math.isfinite(parameter)
            ):
                raise ValueError(f"{key} must be a finite number")
            if key in ("temperature",) and not 0 <= parameter <= 2:
                raise ValueError("temperature must be between 0 and 2")
            if key in ("top_p", "min_p") and not 0 <= parameter <= 1:
                raise ValueError(f"{key} must be between 0 and 1")
            if key == "presence_penalty" and not -2 <= parameter <= 2:
                raise ValueError("presence_penalty must be between -2 and 2")
            if key == "repetition_penalty" and parameter <= 0:
                raise ValueError("repetition_penalty must be greater than 0")
        normalized[key] = parameter

    if not normalized:
        raise ValueError("extra_body must contain a supported request parameter")
    return normalized


def configured_extra_body(environ: Mapping[str, str] | None = None) -> dict[str, Any]:
    """Read the optional, per-run switch without exposing invalid input in errors."""
    values = os.environ if environ is None else environ
    raw = values.get("EVAL_LLM_EXTRA_BODY", "").strip()
    if not raw:
        return {}
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        raise ValueError("EVAL_LLM_EXTRA_BODY must be valid JSON") from None
    return normalize_extra_body(value)


def validate_opencode_version(
    version: str, extra_body: dict[str, Any] | None = None
) -> None:
    """Fail explicitly when parameter passthrough has not been verified for a version."""
    extra = configured_extra_body() if extra_body is None else normalize_extra_body(extra_body)
    if extra and version.strip() != VERIFIED_OPENCODE_VERSION:
        raise ValueError(
            "Model request parameter passthrough requires the verified OpenCode version "
            f"{VERIFIED_OPENCODE_VERSION}"
        )


def _validate_thinking_overrides(
    value: Any,
    extra_body: dict[str, Any],
    model_reference: str,
    *,
    check_model: bool = False,
) -> None:
    enabled = extra_body.get("chat_template_kwargs", {}).get("enable_thinking")
    reasoning_effort = extra_body.get("reasoning_effort")
    if isinstance(value, dict):
        if enabled is not None and "chat_template_kwargs" in value:
            kwargs = value["chat_template_kwargs"]
            if not isinstance(kwargs, dict):
                raise ValueError("Thinking configuration has invalid chat_template_kwargs override")
            if "enable_thinking" in kwargs and (
                type(kwargs["enable_thinking"]) is not bool
                or kwargs["enable_thinking"] is not enabled
            ):
                raise ValueError("Thinking configuration conflicts with an OpenCode override")
        if (
            reasoning_effort is not None
            and "reasoningEffort" in value
            and value["reasoningEffort"] != reasoning_effort
        ):
            raise ValueError("Reasoning effort conflicts with an OpenCode override")
        if check_model:
            for key in ("model", "small_model"):
                if key in value and value[key] != model_reference:
                    raise ValueError("Thinking configuration conflicts with an agent model override")
        for child in value.values():
            _validate_thinking_overrides(child, extra_body, model_reference, check_model=check_model)
    elif isinstance(value, list):
        for child in value:
            _validate_thinking_overrides(child, extra_body, model_reference, check_model=check_model)


def selected_model_id(environ: Mapping[str, str] | None = None) -> str:
    """Keep DeepSeek as the default while allowing arbitrary router model IDs."""
    values = os.environ if environ is None else environ
    return values.get("EVAL_LLM_MODEL", "").strip() or DEFAULT_MODEL_ID


def render_runtime_opencode_config(
    config_path: Path,
    model_id: str | None = None,
    extra_body: dict[str, Any] | None = None,
) -> str:
    """Register the selected model while preserving the checked-in defaults."""
    selected = model_id or selected_model_id()
    extra = configured_extra_body() if extra_body is None else normalize_extra_body(extra_body)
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

    model_config = models[selected]
    if not isinstance(model_config, dict):
        raise ValueError("OpenCode selected model configuration must be an object")
    model_config["tool_call"] = True

    model_reference = f"openai/{selected}"
    if extra:
        if provider.get("npm", COMPATIBLE_PROVIDER_NPM) != COMPATIBLE_PROVIDER_NPM:
            raise ValueError("Parameter passthrough requires @ai-sdk/openai-compatible")
        model_provider = model_config.get("provider", {})
        if not isinstance(model_provider, dict) or model_provider.get("npm", COMPATIBLE_PROVIDER_NPM) != COMPATIBLE_PROVIDER_NPM:
            raise ValueError("Parameter passthrough requires @ai-sdk/openai-compatible")
        _validate_thinking_overrides(provider.get("options", {}), extra, model_reference)
        _validate_thinking_overrides(model_config.get("variants", {}), extra, model_reference)
        for key in ("agent", "mode"):
            _validate_thinking_overrides(
                config.get(key, {}), extra, model_reference, check_model=True
            )
        options = model_config.setdefault("options", {})
        if not isinstance(options, dict):
            raise ValueError("OpenCode selected model options must be an object")
        if "chat_template_kwargs" in extra:
            template_kwargs = options.setdefault("chat_template_kwargs", {})
            if not isinstance(template_kwargs, dict):
                raise ValueError("OpenCode model chat_template_kwargs must be an object")
            template_kwargs["enable_thinking"] = extra["chat_template_kwargs"]["enable_thinking"]
        if "reasoning_effort" in extra:
            options["reasoningEffort"] = extra["reasoning_effort"]
        for key in SUPPORTED_SAMPLING_KEYS:
            if key in extra:
                options[key] = extra[key]
    config["model"] = model_reference
    config["small_model"] = model_reference

    return json.dumps(config, ensure_ascii=False, indent=2) + "\n"


def sync_runtime_opencode_config(
    sandbox: Any,
    config_path: Path,
    model_id: str | None = None,
    extra_body: dict[str, Any] | None = None,
) -> None:
    """Write the selected model configuration directly into the sandbox."""
    sandbox.files.write(
        SANDBOX_OPENCODE_CONFIG,
        render_runtime_opencode_config(config_path, model_id, extra_body),
    )
