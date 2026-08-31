#!/usr/bin/env python
"""运行一个单轮 agent 任务，并保存完整可评轨迹。"""
import json
import os
import time
from datetime import datetime
from pathlib import Path

from create_eval_sandbox import DEFAULT_PATH, ROOT, create_sandbox, run
from opencode_runtime_config import selected_model_id, sync_runtime_opencode_config


def main():
    model_id = selected_model_id()
    sbx = create_sandbox()
    output_dir = ROOT / "results"
    output_dir.mkdir(exist_ok=True)
    try:
        config = ROOT / "opencode.json"
        sync_runtime_opencode_config(sbx, config, model_id)

        workdir = "/workspace/single-turn"
        run(
            sbx,
            f"mkdir -p {workdir} && "
            f"printf 'def add(a, b):\\n    return a + b\\n' > {workdir}/m.py",
        )

        envs = {
            "EVAL_LLM_BASE_URL": os.environ["EVAL_LLM_BASE_URL"],
            "EVAL_LLM_API_KEY": os.environ["EVAL_LLM_API_KEY"],
            "OPENAI_API_KEY": os.environ["EVAL_LLM_API_KEY"],
            "OPENCODE_CONFIG": "/opt/opencode/config/opencode.json",
            "OPENCODE_MODELS_PATH": "/opt/opencode/config/models.json",
            "OPENCODE_DISABLE_MODELS_FETCH": "1",
            "OPENCODE_DISABLE_AUTOUPDATE": "1",
            "OPENCODE_DISABLE_SHARE": "1",
            "OPENCODE_DISABLE_DEFAULT_PLUGINS": "1",
            "OPENCODE_DISABLE_LSP_DOWNLOAD": "1",
        }
        port = 4096
        base = f"http://127.0.0.1:{port}"
        sbx.commands.run(
            f'export PATH="{DEFAULT_PATH}"; cd {workdir} && '
            f"opencode serve --hostname 127.0.0.1 --port {port} "
            "> /tmp/opencode_serve.log 2>&1",
            user="root",
            envs=envs,
            background=True,
            timeout=0,
        )
        for _ in range(30):
            time.sleep(2)
            ready = run(
                sbx,
                f"curl -sS -o /dev/null -w '%{{http_code}}' {base}/config || true",
            )
            if (ready.stdout or "").strip() == "200":
                break
        else:
            raise RuntimeError("opencode serve 未就绪")

        session_response = run(
            sbx,
            f"curl -sS -X POST {base}/session "
            "-H 'Content-Type: application/json' -d '{}'",
        )
        session = json.loads(session_response.stdout)
        session_id = session["id"]

        prompt = (
            "Read m.py, then create test_m.py containing pytest unit tests for "
            "the add function. Use tools to inspect and modify the workspace."
        )
        request = {
            "model": {"providerID": "openai", "modelID": model_id},
            "parts": [{"type": "text", "text": prompt}],
        }
        sbx.files.write("/tmp/request.json", json.dumps(request))
        sbx.commands.run(
            f'export PATH="{DEFAULT_PATH}"; cd {workdir} && '
            f"timeout 300 curl -sS -X POST {base}/session/{session_id}/message "
            "-H 'Content-Type: application/json' --data @/tmp/request.json "
            "> /tmp/response.json 2> /tmp/response.err",
            user="root",
            background=True,
            timeout=0,
        )

        for _ in range(60):
            time.sleep(3)
            done = run(
                sbx,
                "test -s /tmp/response.json && echo DONE || echo RUNNING",
            )
            if "DONE" in (done.stdout or ""):
                break
        else:
            raise RuntimeError("单轮任务超时")

        messages_response = run(
            sbx,
            f"curl -sS {base}/session/{session_id}/message",
        )
        messages = json.loads(messages_response.stdout)
        artifact = sbx.files.read(f"{workdir}/test_m.py")

        trajectory = {
            "schema_version": "single-turn-v1",
            "captured_at": datetime.now().astimezone().isoformat(),
            "sandbox": {
                "image": os.getenv("EVAL_IMAGE"),
                "opencode_version": "1.18.16",
            },
            "task": {
                "workspace": workdir,
                "input_files": {"m.py": "def add(a, b):\n    return a + b\n"},
                "prompt": prompt,
            },
            "model": {"provider_id": "openai", "model_id": model_id},
            "session": session,
            "messages": messages,
            "artifacts": {"test_m.py": artifact},
        }
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        output = output_dir / f"single_turn_trajectory_{stamp}.json"
        output.write_text(
            json.dumps(trajectory, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

        tool_calls = [
            part
            for message in messages
            for part in message.get("parts", [])
            if part.get("type") == "tool"
        ]
        assistant = next(
            message["info"]
            for message in reversed(messages)
            if message.get("info", {}).get("role") == "assistant"
        )
        print(f"TRAJECTORY={output}")
        print(f"SESSION={session_id}")
        print(f"TOOLS={[part.get('tool') for part in tool_calls]}")
        print(f"FINISH={assistant.get('finish')}")
        print(f"TOKENS={json.dumps(assistant.get('tokens'), ensure_ascii=False)}")
        print("ARTIFACT_BEGIN")
        print(artifact.rstrip())
        print("ARTIFACT_END")
        return 0
    finally:
        sbx.kill()


if __name__ == "__main__":
    raise SystemExit(main())
