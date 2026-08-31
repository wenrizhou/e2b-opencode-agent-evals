#!/usr/bin/env python3
"""在独立 E2B 沙箱中冒烟测试尚未在现有轨迹中使用过的 OpenCode 工具。

默认测试当前模型已获得 Schema、但成功轨迹尚未调用过的工具。每个工具使用
独立 session，结果只记录工具是否被调用以及最终状态，不生成正式 trajectory。

用法：
    cd sandbox-image
    ALLOW_INTERNET=1 python3 test_unused_opencode_tools.py

只测试指定工具：
    python3 test_unused_opencode_tools.py --tool todowrite --tool webfetch
"""

from __future__ import annotations

import argparse
import json
import os
import time
import traceback
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List
from urllib.parse import quote

from create_eval_sandbox import ROOT, create_sandbox, run
from opencode_runtime_config import selected_model_id, sync_runtime_opencode_config
from run_task_eval import create_session, fetch_messages, llm_envs, start_serve


OBSERVED_IN_SUCCESSFUL_TRAJECTORIES = {
    "bash",
    "read",
    "write",
    "edit",
    "glob",
    "grep",
}
NEVER_INVOKE = {"invalid"}

PROMPTS = {
    "todowrite": (
        "Use the todowrite tool exactly once. Create two todos: "
        "'inspect tool' as in_progress with high priority and "
        "'report result' as pending with medium priority. "
        "After the tool completes, reply with TODOWRITE_OK."
    ),
    "webfetch": (
        "Use the webfetch tool exactly once to fetch https://example.com in text "
        "format. After the tool completes, reply with WEBFETCH_OK."
    ),
    "task": (
        "Use the task tool exactly once with subagent_type explore. Ask the subagent "
        "to read /workspace/opencode-unused-tool-smoke/marker.txt and return exactly "
        "the token UNUSED_TOOL_MARKER_FOUND if its content is 'unused-tool smoke test'. "
        "After the subagent returns, reply with TASK_OK."
    ),
    "skill": (
        "Use the skill tool exactly once with the skill name tool-smoke. "
        "After it loads, reply with SKILL_OK."
    ),
    "question": (
        "Use the question tool exactly once. Ask one single-choice question with "
        "header 'Smoke', question 'Select the smoke-test answer', and options "
        "'Alpha' and 'Beta'. Do not answer it yourself. After receiving the user's "
        "answer, reply with QUESTION_OK."
    ),
}


def api_json(sbx, command: str, timeout: int = 60) -> Any:
    response = run(sbx, command, timeout=timeout)
    text = (response.stdout or "").strip()
    if response.exit_code != 0 or not text:
        raise RuntimeError(
            f"API command failed exit={response.exit_code}: "
            f"stderr={(response.stderr or '')[:500]}"
        )
    return json.loads(text)


def tool_catalog(sbx, base: str, model_id: str) -> tuple[List[str], List[Dict[str, Any]]]:
    ids = api_json(sbx, f"curl -sS {base}/experimental/tool/ids")
    schemas = api_json(
        sbx,
        f"curl -sSG {base}/experimental/tool "
        "--data-urlencode provider=openai "
        f"--data-urlencode model={model_id}",
    )
    return list(ids), list(schemas)


def prepare_workspace(sbx, workdir: str) -> None:
    run(sbx, f"mkdir -p {workdir}/.opencode/skills/tool-smoke")
    sbx.files.write(f"{workdir}/marker.txt", "unused-tool smoke test\n")
    sbx.files.write(
        f"{workdir}/.opencode/skills/tool-smoke/SKILL.md",
        """---
name: tool-smoke
description: Minimal skill used only to verify the OpenCode skill tool.
---

When loaded, report the token TOOL_SMOKE_SKILL_LOADED.
""",
    )


def new_request(model_id: str, prompt: str, schema_ids: Iterable[str], target: str) -> Dict[str, Any]:
    return {
        "model": {"providerID": "openai", "modelID": model_id},
        "tools": {tool_id: tool_id == target for tool_id in schema_ids},
        "parts": [{"type": "text", "text": prompt}],
    }


def send_sync(
    sbx,
    base: str,
    workdir: str,
    session_id: str,
    request: Dict[str, Any],
    wait_s: int,
) -> Dict[str, Any]:
    request_path = f"/tmp/tool_smoke_{session_id}.json"
    sbx.files.write(request_path, json.dumps(request, ensure_ascii=False))
    directory = quote(workdir, safe="")
    response = run(
        sbx,
        f"timeout {wait_s} curl -sS -X POST "
        f"'{base}/session/{session_id}/message?directory={directory}' "
        "-H 'Content-Type: application/json' "
        f"--data @{request_path}",
        timeout=wait_s + 30,
    )
    return {
        "exit_code": response.exit_code,
        "stdout": (response.stdout or "")[:2000],
        "stderr": (response.stderr or "")[:2000],
    }


def send_question_and_auto_reply(
    sbx,
    base: str,
    workdir: str,
    session_id: str,
    request: Dict[str, Any],
    wait_s: int,
) -> Dict[str, Any]:
    request_path = f"/tmp/tool_smoke_question_{session_id}.json"
    reply_path = f"/tmp/tool_smoke_question_reply_{session_id}.json"
    sbx.files.write(request_path, json.dumps(request, ensure_ascii=False))
    directory = quote(workdir, safe="")

    start = run(
        sbx,
        f"curl -sS -o /tmp/tool_smoke_question_start.out -w '%{{http_code}}' "
        f"-X POST '{base}/session/{session_id}/prompt_async?directory={directory}' "
        "-H 'Content-Type: application/json' "
        f"--data @{request_path}",
        timeout=60,
    )
    start_code = (start.stdout or "").strip()
    if start.exit_code != 0 or start_code not in {"200", "204"}:
        raise RuntimeError(
            f"prompt_async failed: exit={start.exit_code} http={start_code} "
            f"stderr={(start.stderr or '')[:500]}"
        )

    deadline = time.time() + min(wait_s, 90)
    pending: Dict[str, Any] | None = None
    while time.time() < deadline:
        raw = api_json(
            sbx,
            f"curl -sS '{base}/question?directory={directory}'",
            timeout=30,
        )
        rows = raw if isinstance(raw, list) else raw.get("items", [])
        for row in rows:
            if row.get("sessionID") == session_id or row.get("sessionId") == session_id:
                pending = row
                break
        if pending:
            break
        time.sleep(2)

    if not pending:
        raise RuntimeError("question tool was not observed before timeout")

    request_id = pending.get("id") or pending.get("requestID") or pending.get("requestId")
    if not request_id:
        raise RuntimeError(f"question request has no id: {pending}")

    questions = pending.get("questions") or []
    answers = []
    for question in questions:
        options = question.get("options") or []
        answers.append([options[0]["label"]] if options else ["Smoke answer"])
    sbx.files.write(reply_path, json.dumps({"answers": answers}, ensure_ascii=False))

    reply = run(
        sbx,
        f"curl -sS -X POST "
        f"'{base}/question/{request_id}/reply?directory={directory}' "
        "-H 'Content-Type: application/json' "
        f"--data @{reply_path}",
        timeout=60,
    )
    if reply.exit_code != 0:
        raise RuntimeError(f"question reply failed: {(reply.stderr or '')[:500]}")

    deadline = time.time() + wait_s
    last_status = None
    while time.time() < deadline:
        messages = fetch_messages(sbx, base, session_id)
        parts = [part for message in messages for part in message.get("parts", [])]
        question_parts = [part for part in parts if part.get("type") == "tool" and part.get("tool") == "question"]
        if question_parts:
            last_status = (question_parts[-1].get("state") or {}).get("status")
        assistant_text = [
            part.get("text") or ""
            for message in messages
            if (message.get("info") or {}).get("role") == "assistant"
            for part in message.get("parts", [])
            if part.get("type") == "text"
        ]
        if last_status == "error":
            return {
                "request_id": request_id,
                "answers": answers,
                "status": last_status,
                "assistant_completed": False,
            }
        if last_status == "completed" and "QUESTION_OK" in "\n".join(assistant_text):
            return {
                "request_id": request_id,
                "answers": answers,
                "status": last_status,
                "assistant_completed": True,
            }
        time.sleep(2)
    raise RuntimeError(
        "question reply was sent but the session did not finish with QUESTION_OK "
        f"(last_status={last_status})"
    )


def tool_parts(messages: List[Dict[str, Any]], target: str) -> List[Dict[str, Any]]:
    return [
        part
        for message in messages
        for part in message.get("parts", [])
        if part.get("type") == "tool" and part.get("tool") == target
    ]


def _as_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def tool_outputs(parts: List[Dict[str, Any]]) -> List[str]:
    outputs: List[str] = []
    for part in parts:
        state = part.get("state") or {}
        for value in (
            state.get("output"),
            (state.get("metadata") or {}).get("output"),
            state.get("metadata"),
        ):
            text = _as_text(value)
            if text and text not in outputs:
                outputs.append(text)
    return outputs


def assistant_texts(messages: List[Dict[str, Any]]) -> List[str]:
    return [
        part.get("text")
        for message in messages
        if (message.get("info") or {}).get("role") == "assistant"
        for part in message.get("parts", [])
        if part.get("type") == "text" and part.get("text")
    ]


def semantic_checks(
    sbx,
    base: str,
    session_id: str,
    target: str,
    messages: List[Dict[str, Any]],
    transport: Dict[str, Any],
) -> List[Dict[str, Any]]:
    parts = tool_parts(messages, target)
    outputs = tool_outputs(parts)
    output_blob = "\n".join(outputs)
    text_blob = "\n".join(assistant_texts(messages))
    checks: List[Dict[str, Any]] = []

    def check(name: str, passed: bool, evidence: Any) -> None:
        checks.append(
            {
                "name": name,
                "passed": bool(passed),
                "evidence": _as_text(evidence)[:1000],
            }
        )

    if target == "question":
        check("auto_reply_selected_alpha", transport.get("answers") == [["Alpha"]], transport.get("answers"))
        check("tool_received_alpha", "Alpha" in output_blob, output_blob)
        check("assistant_resumed", "QUESTION_OK" in text_blob, text_blob)
    elif target == "task":
        check("subagent_read_marker", "UNUSED_TOOL_MARKER_FOUND" in output_blob, output_blob)
        check("assistant_finished", "TASK_OK" in text_blob, text_blob)
    elif target == "webfetch":
        check("fetched_example_domain", "Example Domain" in output_blob, output_blob)
        check("assistant_finished", "WEBFETCH_OK" in text_blob, text_blob)
    elif target == "todowrite":
        todos = api_json(sbx, f"curl -sS {base}/session/{session_id}/todo")
        normalized = {
            (item.get("content"), item.get("status"), item.get("priority"))
            for item in todos
            if isinstance(item, dict)
        }
        expected = {
            ("inspect tool", "in_progress", "high"),
            ("report result", "pending", "medium"),
        }
        check("todo_state_persisted", expected.issubset(normalized), todos)
        check("assistant_finished", "TODOWRITE_OK" in text_blob, text_blob)
    elif target == "skill":
        check("skill_content_loaded", "TOOL_SMOKE_SKILL_LOADED" in output_blob, output_blob)
        check("assistant_finished", "SKILL_OK" in text_blob, text_blob)
    return checks


def summarize_tool_run(
    target: str,
    messages: List[Dict[str, Any]],
    transport: Dict[str, Any],
) -> Dict[str, Any]:
    parts = tool_parts(messages, target)
    states = [(part.get("state") or {}).get("status") for part in parts]
    errors = [
        (part.get("state") or {}).get("error")
        for part in parts
        if (part.get("state") or {}).get("error")
    ]
    assistant_text = assistant_texts(messages)
    outputs = tool_outputs(parts)
    protocol_passed = bool(parts) and "completed" in states
    return {
        "tool": target,
        "called": bool(parts),
        "states": states,
        "errors": errors,
        "protocol_passed": protocol_passed,
        "passed": protocol_passed,
        "tool_outputs": [output[:2000] for output in outputs],
        "assistant_text": assistant_text[-3:],
        "transport": transport,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Smoke-test unused OpenCode tools in E2B")
    parser.add_argument("--tool", action="append", default=[], help="只测试指定工具，可重复")
    parser.add_argument("--turn-wait", type=int, default=240, help="每项工具测试最长等待秒数")
    parser.add_argument(
        "--out",
        default=str(ROOT / "results"),
        help="测试报告输出目录",
    )
    args = parser.parse_args()

    model_id = selected_model_id()
    workdir = "/workspace/opencode-unused-tool-smoke"
    envs = llm_envs()
    port = int(os.getenv("EVAL_OPENCODE_PORT", "4096"))
    keep_sandbox = os.getenv("KEEP_SANDBOX", "0") == "1"

    sbx = create_sandbox()
    try:
        config = ROOT / "opencode.json"
        if config.exists():
            sync_runtime_opencode_config(sbx, config, model_id)
        prepare_workspace(sbx, workdir)
        base = start_serve(sbx, workdir, envs, port)
        ids, schemas = tool_catalog(sbx, base, model_id)
        schema_ids = [item["id"] for item in schemas]

        requested = args.tool or [
            tool_id
            for tool_id in schema_ids
            if tool_id not in OBSERVED_IN_SUCCESSFUL_TRAJECTORIES
            and tool_id not in NEVER_INVOKE
        ]

        report: Dict[str, Any] = {
            "schema_version": "opencode_unused_tool_smoke.v1",
            "captured_at": datetime.now().astimezone().isoformat(),
            "sandbox_id": getattr(sbx, "sandbox_id", None),
            "model_id": model_id,
            "registered_tool_ids": ids,
            "model_schema_tool_ids": schema_ids,
            "previously_observed_tool_ids": sorted(OBSERVED_IN_SUCCESSFUL_TRAJECTORIES),
            "registered_without_model_schema": sorted(set(ids) - set(schema_ids)),
            "tests": [],
        }

        print("registered:", ids)
        print("model schemas:", schema_ids)
        print("testing:", requested)

        for target in requested:
            print(f"\n==== tool={target} ====")
            if target in NEVER_INVOKE:
                report["tests"].append(
                    {"tool": target, "passed": False, "skipped": True, "reason": "sentinel tool"}
                )
                continue
            if target not in schema_ids:
                report["tests"].append(
                    {
                        "tool": target,
                        "passed": False,
                        "skipped": True,
                        "reason": "registered but not exposed to current model",
                    }
                )
                continue
            if target not in PROMPTS:
                report["tests"].append(
                    {"tool": target, "passed": False, "skipped": True, "reason": "no smoke prompt"}
                )
                continue

            session = create_session(sbx, base)
            session_id = session["id"]
            request = new_request(model_id, PROMPTS[target], schema_ids, target)
            try:
                if target == "question":
                    transport = send_question_and_auto_reply(
                        sbx,
                        base,
                        workdir,
                        session_id,
                        request,
                        args.turn_wait,
                    )
                else:
                    transport = send_sync(
                        sbx,
                        base,
                        workdir,
                        session_id,
                        request,
                        args.turn_wait,
                    )
                messages = fetch_messages(sbx, base, session_id)
                result = summarize_tool_run(target, messages, transport)
                checks = semantic_checks(
                    sbx,
                    base,
                    session_id,
                    target,
                    messages,
                    transport,
                )
                result["semantic_checks"] = checks
                result["semantic_passed"] = bool(checks) and all(
                    check["passed"] for check in checks
                )
                result["passed"] = bool(result["protocol_passed"]) and bool(
                    result["semantic_passed"]
                )
            except Exception as exc:
                try:
                    messages = fetch_messages(sbx, base, session_id)
                except Exception:
                    messages = []
                result = summarize_tool_run(target, messages, {})
                result["semantic_checks"] = []
                result["semantic_passed"] = False
                result["runner_error"] = f"{type(exc).__name__}: {exc}"
                result["passed"] = False
            report["tests"].append(result)
            print(json.dumps(result, ensure_ascii=False, indent=2))

        out_dir = Path(args.out).expanduser().resolve()
        out_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        out_path = out_dir / f"opencode_unused_tool_smoke_{stamp}.json"
        out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\nREPORT={out_path}")
        passed = sum(1 for item in report["tests"] if item.get("passed"))
        print(f"PASSED={passed}/{len(report['tests'])}")
        return 0 if passed == len(report["tests"]) else 1
    except Exception:
        traceback.print_exc()
        return 1
    finally:
        if keep_sandbox:
            print(f"KEEP_SANDBOX=1，保留 sandbox_id={getattr(sbx, 'sandbox_id', None)}")
        else:
            try:
                sbx.kill()
            except Exception:
                pass


if __name__ == "__main__":
    raise SystemExit(main())
