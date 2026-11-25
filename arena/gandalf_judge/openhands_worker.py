"""OpenHands worker used by the Arena/Gandalf runner.

This file is intentionally imported only in live mode.  The host-side
preflight remains usable in the lightweight Arena Python environment, while a
judge image can install the pinned OpenHands dependencies at build time.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import sys
from pathlib import Path
from typing import Any


def _usage(llm: Any) -> dict[str, Any]:
    try:
        metrics = llm.metrics
        token_usage = getattr(metrics, "accumulated_token_usage", None)
        return {
            "cost_usd": getattr(metrics, "accumulated_cost", 0) or 0,
            "prompt_tokens": getattr(token_usage, "prompt_tokens", 0) if token_usage else 0,
            "completion_tokens": getattr(token_usage, "completion_tokens", 0) if token_usage else 0,
            "cache_read_tokens": getattr(token_usage, "cache_read_tokens", 0) if token_usage else 0,
        }
    except Exception:
        return {}


def run(input_path: Path, output_path: Path) -> int:
    payload = json.loads(input_path.read_text(encoding="utf-8"))
    workdir = Path(payload["workdir"]).resolve()
    verdict_path = Path(payload["verdict_path"]).resolve()
    if not verdict_path.is_relative_to(workdir):
        raise ValueError("verdict path escapes judge workspace")
    if shutil.which("tmux") is None:
        raise RuntimeError("tmux is required by the Gandalf/OpenHands judge image")
    # Keep the imports here: dry-run and schema tests do not require these
    # packages, and missing dependencies produce a clear live-mode error.
    from openhands.sdk import Agent, Conversation, LLM, Tool
    from openhands.tools.file_editor import FileEditorTool
    from openhands.tools.terminal import TerminalTool

    os.environ["HOME"] = str(workdir)
    api_key = os.environ.get("LLM_API_KEY")
    if not api_key:
        raise RuntimeError("LLM_API_KEY is not configured for the judge worker")
    llm_kwargs: dict[str, Any] = {"model": payload["model"], "api_key": api_key}
    if os.environ.get("USE_LITELLM_PROXY") == "true":
        proxy_base = os.environ.get("LITELLM_PROXY_API_BASE")
        proxy_key = os.environ.get("LITELLM_PROXY_API_KEY")
        if not proxy_base or not proxy_key:
            raise RuntimeError("LiteLLM proxy configuration is incomplete")
        if proxy_key != api_key:
            raise RuntimeError("LiteLLM proxy key does not match LLM_API_KEY")
        extra_headers = os.environ.get("LLM_EXTRA_HEADERS_JSON")
        if extra_headers:
            try:
                parsed_headers = json.loads(extra_headers)
            except json.JSONDecodeError as exc:
                raise RuntimeError("LLM_EXTRA_HEADERS_JSON is invalid") from exc
            if not isinstance(parsed_headers, dict) or any(not isinstance(k, str) or not isinstance(v, str) for k, v in parsed_headers.items()):
                raise RuntimeError("LLM_EXTRA_HEADERS_JSON must be a string mapping")
            llm_kwargs["extra_headers"] = parsed_headers
    elif os.environ.get("LLM_BASE_URL"):
        llm_kwargs["base_url"] = os.environ["LLM_BASE_URL"]
    file_tool_name = FileEditorTool.name
    try:
        # When the Gandalf package is installed, use its image-aware file
        # editor registration.  The built-in editor remains a valid fallback
        # for a minimal OpenHands judge image.
        from gandalf.file_editor import GANDALF_FILE_EDITOR_TOOL

        file_tool_name = GANDALF_FILE_EDITOR_TOOL
    except ImportError:
        pass
    llm = LLM(**llm_kwargs)
    agent = Agent(
        llm=llm,
        tools=[Tool(name=TerminalTool.name), Tool(name=file_tool_name)],
    )
    conversation = Conversation(agent=agent, workspace=str(workdir))
    cleanup_error = None
    try:
        conversation.send_message(payload["prompt"])
        conversation.run()
    finally:
        try:
            conversation.close()
        except Exception as exc:  # noqa: BLE001
            # Preserve a model/tool exception if closing also fails.  The
            # runner independently reclaims this attempt's tmux servers.
            cleanup_error = {"error_type": type(exc).__name__, "error": str(exc)[:500]}
            print(f"OpenHands conversation close failed: {type(exc).__name__}: {str(exc)[:500]}", file=sys.stderr)
    metadata = {"status": "success", "usage": _usage(llm)}
    if cleanup_error is not None:
        metadata["cleanup_error"] = cleanup_error
    output_path.write_text(
        json.dumps(metadata, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Run one Arena/Gandalf OpenHands judge session")
    parser.add_argument("--input", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()

    def terminate(signum: int, _frame: Any) -> None:
        # SystemExit unwinds run()'s finally, unlike the default SIGTERM action.
        raise SystemExit(128 + signum)

    previous_sigterm = signal.signal(signal.SIGTERM, terminate)
    try:
        return run(args.input, args.output)
    except Exception as exc:  # noqa: BLE001
        # The host records the type and bounded text.  Do not echo environment
        # variables or request payloads here.
        args.output.write_text(
            json.dumps(
                {"status": "error", "error_type": type(exc).__name__, "error": str(exc)[:500]},
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        print(f"OpenHands worker failed: {type(exc).__name__}: {str(exc)[:500]}", file=sys.stderr)
        return 1
    finally:
        signal.signal(signal.SIGTERM, previous_sigterm)


if __name__ == "__main__":
    raise SystemExit(main())
