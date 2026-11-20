#!/usr/bin/env python3
"""Generate multi-turn task rubrics using one fully rendered user message.

The model is only required to produce usable checkpoint content. Turn alignment,
canonical ids, and schema fields are normalized by this script before writing.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence


PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_PROMPT_PATH = Path(__file__).resolve().parent / "rubric_generation_prompt_zh.txt"
TASK_PLACEHOLDER = "{{task_json}}"
ALLOWED_DIMENSIONS = {
    "task_fulfillment",
    "constraint_adherence",
    "accuracy",
    "reasoning",
    "grounding",
    "feasibility",
    "context_consistency",
    "tool_use",
    "format",
    "interaction",
    "safety",
    "user_experience",
}


class RubricGenerationError(Exception):
    """An expected configuration, response, or validation failure."""


class NonRetryableAPIError(RubricGenerationError):
    """An API error that another identical request cannot resolve."""


def positive_integer(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("必须是正整数") from exc
    if parsed <= 0:
        raise argparse.ArgumentTypeError("必须是正整数")
    return parsed


def nonnegative_integer(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("必须是非负整数") from exc
    if parsed < 0:
        raise argparse.ArgumentTypeError("必须是非负整数")
    return parsed


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "为多轮任务 JSONL 批量生成 rubric；"
            "完整 prompt 渲染后仅作为一个 user message 发送。"
        )
    )
    parser.add_argument("--input", required=True, type=Path, help="待打标 JSONL 文件")
    parser.add_argument(
        "--output",
        type=Path,
        help="输出 JSONL，默认在输入文件名后添加 _with_rubrics",
    )
    parser.add_argument(
        "--prompt",
        type=Path,
        default=DEFAULT_PROMPT_PATH,
        help="包含 {{task_json}} 占位符的 prompt 模板",
    )
    parser.add_argument(
        "--limit",
        type=positive_integer,
        help="本次最多新生成的任务数量；已完成任务不计入",
    )
    parser.add_argument(
        "--model",
        help="模型名称；默认读取 RUBRIC_MODEL 或 EVAL_LLM_MODEL",
    )
    parser.add_argument(
        "--base-url",
        help="API 地址；默认读取 RUBRIC_API_BASE_URL 等环境变量",
    )
    parser.add_argument(
        "--api-format",
        choices=("auto", "openai", "gemini", "anthropic"),
        default="auto",
        help="API 协议格式；默认根据地址自动识别 Gemini 或 Anthropic",
    )
    parser.add_argument(
        "--api-key-env",
        default="RUBRIC_API_KEY",
        help="保存 API key 的环境变量名，默认 RUBRIC_API_KEY",
    )
    parser.add_argument(
        "--max-tokens",
        type=positive_integer,
        default=8192,
        help="单条任务返回的最大 tokens，默认 8192",
    )
    parser.add_argument(
        "--temperature",
        type=float,
        default=0.2,
        help="采样温度，默认 0.2",
    )
    parser.add_argument(
        "--timeout",
        type=positive_integer,
        default=180,
        help="单次 API 请求超时秒数，默认 180",
    )
    parser.add_argument(
        "--retries",
        type=nonnegative_integer,
        default=3,
        help="单条任务失败后的最多重试次数，默认 3",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="只检查输入、模板和消息结构；不调用 API、不写入文件",
    )
    return parser.parse_args(argv)


def read_jsonl(path: Path, label: str) -> List[Dict[str, Any]]:
    if not path.is_file():
        raise RubricGenerationError(f"{label}不存在或不是文件：{path}")

    records: List[Dict[str, Any]] = []
    task_ids = set()
    with path.open("r", encoding="utf-8") as stream:
        for line_number, line in enumerate(stream, start=1):
            if not line.strip():
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError as exc:
                raise RubricGenerationError(
                    f"{label}第 {line_number} 行不是合法 JSON：{exc}"
                ) from exc
            if not isinstance(record, dict):
                raise RubricGenerationError(f"{label}第 {line_number} 行不是 JSON 对象")
            task_id = record.get("task_id")
            if not isinstance(task_id, str) or not task_id.strip():
                raise RubricGenerationError(
                    f"{label}第 {line_number} 行缺少非空字符串 task_id"
                )
            if task_id in task_ids:
                raise RubricGenerationError(f"{label}存在重复 task_id：{task_id}")
            task_ids.add(task_id)
            records.append(record)
    return records


def build_model_input(task: Dict[str, Any]) -> Dict[str, Any]:
    task_id = task["task_id"]
    workspace_files = task.get("workspace_files", [])
    turns = task.get("turns")
    expected_artifacts = task.get("expected_artifacts", [])

    if not isinstance(workspace_files, list):
        raise RubricGenerationError(f"任务 {task_id} 的 workspace_files 必须是数组")
    if not isinstance(turns, list) or not turns:
        raise RubricGenerationError(f"任务 {task_id} 的 turns 必须是非空数组")
    if not isinstance(expected_artifacts, list):
        raise RubricGenerationError(f"任务 {task_id} 的 expected_artifacts 必须是数组")

    attachment_names = []
    for file_index, attachment in enumerate(workspace_files, start=1):
        if not isinstance(attachment, dict) or not isinstance(attachment.get("path"), str):
            raise RubricGenerationError(
                f"任务 {task_id} 的第 {file_index} 个 workspace_file 缺少字符串 path"
            )
        attachment_names.append({"path": attachment["path"]})

    model_turns = []
    turn_indices = set()
    for position, turn in enumerate(turns, start=1):
        if not isinstance(turn, dict):
            raise RubricGenerationError(f"任务 {task_id} 的第 {position} 轮不是对象")
        turn_index = turn.get("idx")
        user_message = turn.get("user_message")
        attachments = turn.get("attachments") or []
        if isinstance(turn_index, bool) or not isinstance(turn_index, int) or turn_index <= 0:
            raise RubricGenerationError(f"任务 {task_id} 的第 {position} 轮 idx 无效")
        if turn_index in turn_indices:
            raise RubricGenerationError(f"任务 {task_id} 存在重复轮次 idx：{turn_index}")
        if not isinstance(user_message, str):
            raise RubricGenerationError(
                f"任务 {task_id} 的第 {turn_index} 轮 user_message 必须是字符串"
            )
        if not isinstance(attachments, list):
            raise RubricGenerationError(
                f"任务 {task_id} 的第 {turn_index} 轮 attachments 必须是数组"
            )
        turn_indices.add(turn_index)
        model_turns.append(
            {
                "idx": turn_index,
                "user_message": user_message,
                "attachments": attachments,
            }
        )

    return {
        "task_id": task_id,
        "workspace_files": attachment_names,
        "turns": model_turns,
        "expected_artifacts": expected_artifacts,
    }


def load_prompt_template(path: Path) -> str:
    if not path.is_file():
        raise RubricGenerationError(f"prompt 模板不存在或不是文件：{path}")
    template = path.read_text(encoding="utf-8")
    placeholder_count = template.count(TASK_PLACEHOLDER)
    if placeholder_count != 1:
        raise RubricGenerationError(
            f"prompt 模板必须恰好包含一个 {TASK_PLACEHOLDER}；"
            f"实际找到 {placeholder_count} 个"
        )
    return template


def render_prompt(template: str, model_input: Dict[str, Any]) -> str:
    task_json = json.dumps(model_input, ensure_ascii=False, indent=2)
    return template.replace(TASK_PLACEHOLDER, task_json)


def build_messages(rendered_prompt: str) -> List[Dict[str, str]]:
    return [{"role": "user", "content": rendered_prompt}]


def coerce_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)
    return ""


def unique_flags(flags: Sequence[str]) -> List[str]:
    ordered: List[str] = []
    seen = set()
    for flag in flags:
        if flag not in seen:
            seen.add(flag)
            ordered.append(flag)
    return ordered


def describe_raw_rubrics(raw: Any) -> str:
    if not isinstance(raw, dict):
        return f"类型={type(raw).__name__}"
    turns = raw.get("turns")
    nested = raw.get("rubrics")
    if not isinstance(turns, list) and isinstance(nested, dict):
        turns = nested.get("turns")
    if not isinstance(turns, list):
        return f"顶层字段={sorted(raw)}"
    parts = []
    for turn in turns:
        if not isinstance(turn, dict):
            parts.append("非对象轮次")
            continue
        turn_index = turn.get("turn_index", turn.get("idx"))
        checkpoints = turn.get("checkpoints")
        if not isinstance(checkpoints, list):
            parts.append(f"t{turn_index}:checkpoints={type(checkpoints).__name__}")
            continue
        original_ids = [
            checkpoint.get("id")
            for checkpoint in checkpoints
            if isinstance(checkpoint, dict)
        ]
        parts.append(f"t{turn_index}:{len(checkpoints)}条 ids={original_ids}")
    return "；".join(parts) if parts else "turns为空"


def extract_output_turns(raw: Dict[str, Any]) -> List[Any]:
    if isinstance(raw.get("turns"), list):
        return raw["turns"]
    nested = raw.get("rubrics")
    if isinstance(nested, dict) and isinstance(nested.get("turns"), list):
        return nested["turns"]
    raise RubricGenerationError(
        f"模型输出缺少 turns 数组；原始结构：{describe_raw_rubrics(raw)}"
    )


def align_output_turns(
    source_turns: List[Dict[str, Any]],
    output_turns: List[Any],
    task_id: str,
    raw: Any,
) -> List[tuple]:
    output_dicts = [turn for turn in output_turns if isinstance(turn, dict)]
    if not output_dicts:
        raise RubricGenerationError(
            f"任务 {task_id} 的模型输出没有可对齐的轮次；原始结构：{describe_raw_rubrics(raw)}"
        )

    by_index: Dict[int, Dict[str, Any]] = {}
    leftovers: List[Dict[str, Any]] = []
    for turn in output_dicts:
        turn_index = turn.get("turn_index", turn.get("idx"))
        if (
            isinstance(turn_index, int)
            and not isinstance(turn_index, bool)
            and turn_index not in by_index
        ):
            by_index[turn_index] = turn
        else:
            leftovers.append(turn)

    matched_count = sum(1 for source in source_turns if source["idx"] in by_index)
    if matched_count == 0:
        return [
            (source, output_dicts[index] if index < len(output_dicts) else None)
            for index, source in enumerate(source_turns)
        ]

    leftover_iter = iter(leftovers)
    aligned = []
    for source in source_turns:
        matched = by_index.pop(source["idx"], None)
        if matched is None:
            matched = next(leftover_iter, None)
        aligned.append((source, matched))
    return aligned


def normalize_checkpoint(
    checkpoint: Dict[str, Any],
    task_id: str,
    turn_index: int,
    rubric_index: int,
) -> Optional[Dict[str, Any]]:
    question = coerce_text(checkpoint.get("question")).strip()
    if not question:
        return None

    review_flags: List[str] = []
    raw_flags = checkpoint.get("review_flags")
    if isinstance(raw_flags, list):
        for flag in raw_flags:
            if isinstance(flag, str) and flag.strip():
                review_flags.append(flag.strip())

    dimension = coerce_text(checkpoint.get("dimension")).strip()
    if dimension not in ALLOWED_DIMENSIONS:
        if dimension:
            review_flags.append("normalized_dimension")
        dimension = "task_fulfillment"

    yes_when = coerce_text(checkpoint.get("yes_when"))
    no_when = coerce_text(checkpoint.get("no_when"))
    unknown_when = coerce_text(checkpoint.get("unknown_when"))
    if not yes_when.strip() or not no_when.strip() or not unknown_when.strip():
        review_flags.append("needs_review")

    return {
        "id": f"{task_id}.t{turn_index}.rubric_{rubric_index}",
        "dimension": dimension,
        "question": question,
        "yes_when": yes_when,
        "no_when": no_when,
        "unknown_when": unknown_when,
        "review_flags": unique_flags(review_flags),
    }


def normalize_rubrics(raw: Any, model_input: Dict[str, Any]) -> Dict[str, Any]:
    task_id = model_input["task_id"]
    if not isinstance(raw, dict):
        raise RubricGenerationError(
            f"任务 {task_id} 的模型输出不是 JSON 对象；原始结构：{describe_raw_rubrics(raw)}"
        )

    aligned = align_output_turns(
        model_input["turns"],
        extract_output_turns(raw),
        task_id,
        raw,
    )
    normalized_turns: List[Dict[str, Any]] = []

    for source_turn, output_turn in aligned:
        turn_index = source_turn["idx"]
        turn_label = f"任务 {task_id} 第 {turn_index} 轮"
        raw_checkpoints: List[Any] = []
        if isinstance(output_turn, dict):
            maybe_checkpoints = output_turn.get("checkpoints")
            if isinstance(maybe_checkpoints, list):
                raw_checkpoints = maybe_checkpoints
            elif maybe_checkpoints is not None:
                raise RubricGenerationError(
                    f"{turn_label}的 checkpoints 不是数组；原始结构：{describe_raw_rubrics(raw)}"
                )
        elif source_turn["user_message"].strip():
            raise RubricGenerationError(
                f"{turn_label}无法与模型输出对齐；原始结构：{describe_raw_rubrics(raw)}"
            )

        if not source_turn["user_message"].strip():
            checkpoints: List[Dict[str, Any]] = []
        else:
            checkpoints = []
            for item in raw_checkpoints:
                if not isinstance(item, dict):
                    continue
                normalized = normalize_checkpoint(
                    item,
                    task_id,
                    turn_index,
                    len(checkpoints) + 1,
                )
                if normalized is not None:
                    checkpoints.append(normalized)
            if not checkpoints:
                raise RubricGenerationError(
                    f"{turn_label}规范化后没有可用 rubric；原始结构：{describe_raw_rubrics(raw)}"
                )
            if not any(item["dimension"] == "task_fulfillment" for item in checkpoints):
                if "missing_task_fulfillment" not in checkpoints[0]["review_flags"]:
                    checkpoints[0]["review_flags"].append("missing_task_fulfillment")
            if len(checkpoints) < 3 and "sparse_turn" not in checkpoints[0]["review_flags"]:
                checkpoints[0]["review_flags"].append("sparse_turn")

        normalized_turns.append(
            {
                "turn_index": turn_index,
                "user_message": source_turn["user_message"],
                "attachments": source_turn["attachments"],
                "checkpoints": checkpoints,
            }
        )

    return {
        "schema_version": "turn_rubrics.v1",
        "generated_by": "rubric_generation_api_v1",
        "review_status": "draft",
        "turns": normalized_turns,
    }


def checkpoint_counts(rubrics: Dict[str, Any]) -> List[int]:
    return [len(turn.get("checkpoints") or []) for turn in rubrics.get("turns") or []]


def resolve_api_format(base_url: str, requested_format: str) -> str:
    if requested_format != "auto":
        return requested_format
    parsed_path = urllib.parse.urlparse(base_url).path
    if ":generateContent" in parsed_path:
        return "gemini"
    if parsed_path.rstrip("/").endswith("/messages"):
        return "anthropic"
    return "openai"


def endpoint_from_base_url(base_url: str, api_format: str = "openai") -> str:
    normalized = base_url.rstrip("/")
    parsed = urllib.parse.urlparse(normalized)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise RubricGenerationError(f"API 地址不是合法的 HTTP(S) URL：{base_url}")
    if api_format == "gemini":
        if not parsed.path.endswith(":generateContent"):
            raise RubricGenerationError(
                "Gemini API 地址必须是完整的 generateContent URL，"
                "例如 https://example.com/v1beta/models/model-name:generateContent"
            )
        return normalized
    if api_format == "anthropic":
        if normalized.endswith("/messages"):
            return normalized
        if normalized.endswith("/v1"):
            return normalized + "/messages"
        return normalized + "/v1/messages"
    if normalized.endswith("/chat/completions"):
        return normalized
    if normalized.endswith("/v1"):
        return normalized + "/chat/completions"
    return normalized + "/v1/chat/completions"


def extract_response_content(response: Dict[str, Any], api_format: str = "openai") -> str:
    if api_format == "anthropic":
        parts = response.get("content")
        if not isinstance(parts, list):
            raise RubricGenerationError("Anthropic API 返回缺少 content 数组")
        fragments = [
            part["text"]
            for part in parts
            if isinstance(part, dict)
            and isinstance(part.get("text"), str)
            and part.get("type", "text") == "text"
        ]
        if not fragments:
            raise RubricGenerationError("Anthropic API 返回的 content 缺少文本")
        return "".join(fragments)

    if api_format == "gemini":
        try:
            parts = response["candidates"][0]["content"]["parts"]
        except (KeyError, IndexError, TypeError) as exc:
            raise RubricGenerationError(
                "Gemini API 返回缺少 candidates[0].content.parts"
            ) from exc
        if not isinstance(parts, list):
            raise RubricGenerationError("Gemini API 返回的 content.parts 不是数组")
        fragments = [
            part["text"]
            for part in parts
            if isinstance(part, dict)
            and isinstance(part.get("text"), str)
            and not part.get("thought")
        ]
        if not fragments:
            raise RubricGenerationError("Gemini API 返回的 content.parts 缺少文本")
        return "".join(fragments)

    try:
        message = response["choices"][0]["message"]
        content = message["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise RubricGenerationError("API 返回缺少 choices[0].message.content") from exc

    if isinstance(content, str):
        return content
    if isinstance(content, dict):
        return json.dumps(content, ensure_ascii=False)
    if isinstance(content, list):
        fragments = []
        for fragment in content:
            if isinstance(fragment, dict) and isinstance(fragment.get("text"), str):
                fragments.append(fragment["text"])
        if fragments:
            return "".join(fragments)
    raise RubricGenerationError("API 返回的 message.content 不是可解析文本")


def parse_model_output(content: str) -> Dict[str, Any]:
    stripped = content.strip()
    if stripped.startswith("```"):
        lines = stripped.splitlines()
        if len(lines) >= 2 and lines[-1].strip() == "```":
            stripped = "\n".join(lines[1:-1]).strip()
    try:
        parsed = json.loads(stripped)
    except json.JSONDecodeError as exc:
        raise RubricGenerationError(f"模型输出不是合法 JSON：{exc}") from exc
    if not isinstance(parsed, dict):
        raise RubricGenerationError("模型输出的 JSON 顶层必须是对象")
    return parsed


def request_rubrics(
    endpoint: str,
    api_key: str,
    model: Optional[str],
    rendered_prompt: str,
    max_tokens: int,
    temperature: float,
    timeout: int,
    api_format: str = "openai",
) -> Dict[str, Any]:
    if api_format == "gemini":
        request_body = {
            "contents": [{"parts": [{"text": rendered_prompt}]}],
            "generationConfig": {
                "temperature": temperature,
                "maxOutputTokens": max_tokens,
            },
        }
    elif api_format == "anthropic":
        request_body = {
            "model": model,
            "messages": build_messages(rendered_prompt),
            "max_tokens": max_tokens,
        }
    else:
        request_body = {
            "model": model,
            "messages": build_messages(rendered_prompt),
            "temperature": temperature,
            "max_tokens": max_tokens,
        }

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    if api_format == "anthropic":
        headers["x-api-key"] = api_key
        headers["anthropic-version"] = "2023-06-01"

    request = urllib.request.Request(
        endpoint,
        data=json.dumps(request_body, ensure_ascii=False).encode("utf-8"),
        headers=headers,
        method="POST",
    )

    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw_response = response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        error_detail = exc.read().decode("utf-8", errors="replace")[:1200]
        message = f"API 请求失败：HTTP {exc.code}，{error_detail}"
        if exc.code in {400, 401, 403, 404, 405, 422}:
            raise NonRetryableAPIError(message) from exc
        raise RubricGenerationError(message) from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise RubricGenerationError(f"API 请求失败：{exc}") from exc

    try:
        response_json = json.loads(raw_response)
    except json.JSONDecodeError as exc:
        raise RubricGenerationError(f"API 响应不是合法 JSON：{exc}") from exc
    if not isinstance(response_json, dict):
        raise RubricGenerationError("API 响应的 JSON 顶层必须是对象")
    return parse_model_output(extract_response_content(response_json, api_format))


def first_environment_value(names: Sequence[str]) -> Optional[str]:
    for name in names:
        value = os.environ.get(name)
        if value and value.strip():
            return value.strip()
    return None


def resolve_output_path(input_path: Path, explicit_output: Optional[Path]) -> Path:
    if explicit_output is not None:
        return explicit_output.expanduser().resolve()
    return input_path.with_name(input_path.stem + "_with_rubrics.jsonl")


def summarize_dry_run(
    input_path: Path,
    output_path: Path,
    prompt_path: Path,
    input_tasks: List[Dict[str, Any]],
    completed_count: int,
    selected_tasks: List[Dict[str, Any]],
    template: str,
) -> None:
    print(f"输入文件：{input_path}")
    print(f"输出文件：{output_path}")
    print(f"prompt 模板：{prompt_path}")
    print(f"输入任务总数：{len(input_tasks)}")
    print(f"已有打标任务：{completed_count}")
    print(f"本次计划生成：{len(selected_tasks)}")
    for task in selected_tasks:
        model_input = build_model_input(task)
        rendered_prompt = render_prompt(template, model_input)
        messages = build_messages(rendered_prompt)
        print(
            f"  - {task['task_id']}：{len(model_input['turns'])} 轮，"
            f"{len(model_input['workspace_files'])} 个附件名，"
            f"prompt {len(rendered_prompt)} 字符，"
            f"messages roles={[message['role'] for message in messages]}"
        )
    print("dry-run 完成：未调用 API，也未创建或修改输出文件。")


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)
    input_path = args.input.expanduser().resolve()
    output_path = resolve_output_path(input_path, args.output)
    prompt_path = args.prompt.expanduser().resolve()

    if output_path == input_path:
        raise RubricGenerationError("输出文件不能与输入文件相同，以避免覆盖原始数据")
    if output_path == prompt_path:
        raise RubricGenerationError("输出文件不能与 prompt 模板相同")

    template = load_prompt_template(prompt_path)
    input_tasks = read_jsonl(input_path, "输入 JSONL")
    if not input_tasks:
        raise RubricGenerationError(f"输入 JSONL 没有任务：{input_path}")

    completed_tasks: List[Dict[str, Any]] = []
    if output_path.exists():
        completed_tasks = read_jsonl(output_path, "已有输出 JSONL")
        input_task_ids = {task["task_id"] for task in input_tasks}
        for completed_task in completed_tasks:
            completed_task_id = completed_task["task_id"]
            if completed_task_id not in input_task_ids:
                raise RubricGenerationError(
                    f"已有输出包含不属于当前输入的 task_id：{completed_task_id}"
                )
            if not isinstance(completed_task.get("rubrics"), dict):
                raise RubricGenerationError(
                    f"已有输出任务缺少有效 rubrics 字段：{completed_task_id}"
                )

    completed_ids = {task["task_id"] for task in completed_tasks}
    pending_tasks = [task for task in input_tasks if task["task_id"] not in completed_ids]
    selected_tasks = pending_tasks[: args.limit] if args.limit is not None else pending_tasks

    if args.dry_run:
        summarize_dry_run(
            input_path,
            output_path,
            prompt_path,
            input_tasks,
            len(completed_tasks),
            selected_tasks,
            template,
        )
        return 0

    if not selected_tasks:
        print(f"没有待生成的任务：全部 {len(input_tasks)} 条任务已完成。")
        return 0

    base_url = args.base_url or first_environment_value(
        [
            "RUBRIC_API_BASE_URL",
            "RUBRIC_BASE_URL",
            "RUBRIC_API_URL",
            "EVAL_LLM_BASE_URL",
            "BASE_URL",
        ]
    )
    if not base_url:
        raise RubricGenerationError(
            "未指定 API 地址；请传入 --base-url，或设置 RUBRIC_API_BASE_URL"
        )
    api_format = resolve_api_format(base_url, args.api_format)
    endpoint = endpoint_from_base_url(base_url, api_format)

    model = args.model or first_environment_value(["RUBRIC_MODEL", "EVAL_LLM_MODEL"])
    if api_format in {"openai", "anthropic"} and not model:
        raise RubricGenerationError("未指定模型；请传入 --model，或设置 RUBRIC_MODEL")

    api_key = (
        first_environment_value(
            [args.api_key_env, "RUBRIC_API_KEY", "EVAL_LLM_API_KEY", "API_KEY", "OPENAI_API_KEY"]
        )
    )
    if not api_key:
        raise RubricGenerationError(
            f"没有找到 API key；请设置环境变量 {args.api_key_env}"
        )

    print(
        f"输入共 {len(input_tasks)} 条，已完成 {len(completed_tasks)} 条，"
        f"本次计划新生成 {len(selected_tasks)} 条，API 格式：{api_format}。",
        flush=True,
    )
    generated_count = 0
    for task in selected_tasks:
        task_id = task["task_id"]
        model_input = build_model_input(task)
        rendered_prompt = render_prompt(template, model_input)
        rubrics = None
        candidate = None

        for attempt in range(args.retries + 1):
            try:
                candidate = request_rubrics(
                    endpoint=endpoint,
                    api_key=api_key,
                    model=model,
                    rendered_prompt=rendered_prompt,
                    max_tokens=args.max_tokens,
                    temperature=args.temperature,
                    timeout=args.timeout,
                    api_format=api_format,
                )
                rubrics = normalize_rubrics(candidate, model_input)
                break
            except NonRetryableAPIError:
                raise
            except RubricGenerationError as exc:
                if attempt >= args.retries:
                    raise RubricGenerationError(
                        f"任务 {task_id} 在 {attempt + 1} 次尝试后仍然失败：{exc}"
                    ) from exc
                retry_delay = min(2**attempt, 8)
                print(
                    f"任务 {task_id} 第 {attempt + 1} 次失败：{exc}；"
                    f"{retry_delay} 秒后重试。",
                    file=sys.stderr,
                    flush=True,
                )
                time.sleep(retry_delay)

        if rubrics is None:
            raise RubricGenerationError(f"任务 {task_id} 未生成 rubric")

        output_record = dict(task)
        output_record["rubrics"] = rubrics
        output_path.parent.mkdir(parents=True, exist_ok=True)
        with output_path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(output_record, ensure_ascii=False) + "\n")
            stream.flush()
            os.fsync(stream.fileno())

        generated_count += 1
        print(
            f"[{generated_count}/{len(selected_tasks)}] 已完成 {task_id}，"
            f"{len(model_input['turns'])} 轮，每轮条数={checkpoint_counts(rubrics)}；"
            f"原始结构：{describe_raw_rubrics(candidate)}；已写入 {output_path}",
            flush=True,
        )

    print(
        f"打标完成：本次新生成 {generated_count} 条，"
        f"输出累计 {len(completed_tasks) + generated_count} 条：{output_path}"
    )
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except RubricGenerationError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        raise SystemExit(1)
    except KeyboardInterrupt:
        print("\n已中断；已经成功写入的任务可以在下次运行时继续跳过。", file=sys.stderr)
        raise SystemExit(130)
