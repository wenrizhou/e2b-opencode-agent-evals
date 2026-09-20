#!/usr/bin/env python
# encoding: utf-8
"""从 sandbox_task.v1 JSON / JSONL 驱动 e2b 沙箱，产出多轮 trajectory。

用法（集群上）:
    cd sandbox-image
    # 先冒烟
    SMOKE_LEVEL=env python create_eval_sandbox.py
    SMOKE_LEVEL=full python create_eval_sandbox.py

    # 先跑 1 题验证
    python run_task_eval.py \\
      --tasks ../funcdex_12领域_sandbox_tasks_zh.jsonl \\
      --limit 1

    # 全量 12 题
    python run_task_eval.py \\
      --tasks ../funcdex_12领域_sandbox_tasks_zh.jsonl

说明:
  - 只把 workspace_files + turns[].user_message 注入沙箱
  - 运行后只下载新增或修改的文件，并记录 created / modified / deleted
  - 当前镜像无 mock Jira/Gmail；agent 只能用 bash/读写文件完成交付物
  - 每题始终生成 *.run.log；成功生成 *.trajectory.json，失败生成 *.failure.json
  - run.log 会逐轮记录 user message、tool input/output/error 与 assistant reply
  - 每轮扫描工作区；仅在文件发生增删改时保存该轮完整快照
  - 控制台、run.log、trajectory/failure/summary 落盘前都会强制脱敏
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import shutil
import tarfile
import tempfile
import time
import traceback
from collections import Counter
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any, Dict, List, Optional

from create_eval_sandbox import DEFAULT_PATH, ROOT, create_sandbox, run
from e2b_model_relay import relay_enabled, start_model_relay_from_env
from opencode_runtime_config import selected_model_id, sync_runtime_opencode_config

try:
    from dotenv import load_dotenv

    load_dotenv(ROOT / ".env")
    load_dotenv(ROOT.parent / ".env", override=False)
except ImportError:
    pass


LOG_VALUE_LIMIT = 12_000
REDACTION_POLICY = "secrets-v1"
REDACTION_REPLACEMENT = "[REDACTED]"
REDACTION_FAILURE_REPLACEMENT = "[REDACTION_FAILED]"
MIN_RUNTIME_SECRET_LENGTH = 8
TIMEOUT_RETRY_TURN_WAIT_SECONDS = 600

# 字段名先移除大小写、下划线和连字符再比较；这样 apiKey、api_key、API-KEY
# 会走同一规则，但 prompt_tokens / total_tokens 等用量字段不会被误伤。
SENSITIVE_FIELD_NAMES = {
    "apikey",
    "accesstoken",
    "refreshtoken",
    "authtoken",
    "bearertoken",
    "token",
    "authorization",
    "password",
    "passwd",
    "secret",
    "secretkey",
    "clientsecret",
    "privatekey",
    "credential",
    "credentials",
}
SENSITIVE_ENV_SUFFIXES = tuple(sorted(SENSITIVE_FIELD_NAMES, key=len, reverse=True))

AUTHORIZATION_HEADER_RE = re.compile(
    r"(?im)(\bauthorization\s*:\s*)([^\r\n]+)"
)
BEARER_TOKEN_RE = re.compile(
    r"(?i)\b(Bearer\s+)(?!\[REDACTED\])([A-Za-z0-9._~+/=-]{8,})"
)
URL_SECRET_RE = re.compile(
    r"(?i)([?&](?:api[_-]?key|access[_-]?token|refresh[_-]?token|"
    r"auth[_-]?token|bearer[_-]?token|token|password|secret|"
    r"client[_-]?secret)=)"
    r"(?!\[REDACTED\])([^&#\s]+)"
)
ENV_SECRET_ASSIGNMENT_RE = re.compile(
    r"(?im)\b("
    r"[A-Z][A-Z0-9_]*(?:API_KEY|ACCESS_TOKEN|REFRESH_TOKEN|AUTH_TOKEN|"
    r"PASSWORD|PASSWD|SECRET(?:_KEY)?|PRIVATE_KEY|CREDENTIALS?)"
    r")(\s*[:=]\s*)(?!\[REDACTED\])"
    r"(?:\"[^\"\r\n]*\"|'[^'\r\n]*'|[^\s,;]+)"
)
TEXT_SECRET_ASSIGNMENT_RE = re.compile(
    r"(?ix)"
    r"(?P<prefix>"
    r"(?<![A-Za-z0-9_])"
    r"(?:\"|')?"
    r"(?:api[_-]?key|apikey|access[_-]?token|refresh[_-]?token|"
    r"auth[_-]?token|bearer[_-]?token|token|password|passwd|"
    r"secret|secret[_-]?key|"
    r"client[_-]?secret|private[_-]?key|credentials?)"
    r"(?:\"|')?(?![A-Za-z0-9_])\s*[:=]\s*"
    r")"
    r"(?P<quote>[\"']?)"
    r"(?P<value>(?!\[REDACTED\])[^\s,\"';}\]]+)"
    r"(?P=quote)?"
)
OPENAI_STYLE_KEY_RE = re.compile(r"\bsk-[A-Za-z0-9_-]{8,}\b")
AWS_ACCESS_KEY_RE = re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b")
GITHUB_TOKEN_RE = re.compile(r"\bgh[opusr]_[A-Za-z0-9]{20,}\b")
SLACK_TOKEN_RE = re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b")


class RedactionError(RuntimeError):
    """脱敏或安全落盘失败；异常消息本身不得包含待写入的原始值。"""


def _normalize_secret_name(name: Any) -> str:
    return re.sub(r"[^a-z0-9]", "", str(name).lower())


def is_sensitive_field_name(name: Any) -> bool:
    normalized = _normalize_secret_name(name)
    return normalized in SENSITIVE_FIELD_NAMES


def is_sensitive_env_name(name: Any) -> bool:
    normalized = _normalize_secret_name(name)
    return any(normalized.endswith(suffix) for suffix in SENSITIVE_ENV_SUFFIXES)


def runtime_secret_values() -> List[str]:
    """收集当前进程已知凭据值，优先做不依赖格式的精确替换。"""
    values = {
        value
        for name, value in os.environ.items()
        if is_sensitive_env_name(name)
        and value
        and value != REDACTION_REPLACEMENT
        and len(value) >= MIN_RUNTIME_SECRET_LENGTH
    }
    # 先替换长值，避免一个密钥恰好是另一个密钥的子串。
    return sorted(values, key=len, reverse=True)


def _replace_text_assignment(match: re.Match[str]) -> str:
    quote = match.group("quote") or ""
    return f"{match.group('prefix')}{quote}{REDACTION_REPLACEMENT}{quote}"


def _replace_authorization_header(match: re.Match[str]) -> str:
    if match.group(2).strip() == REDACTION_REPLACEMENT:
        return match.group(0)
    return f"{match.group(1)}{REDACTION_REPLACEMENT}"


def redact_text(value: Any) -> str:
    """脱敏任意文本；内部失败时绝不返回未处理的原文。"""
    try:
        text = str(value)
        for secret in runtime_secret_values():
            text = text.replace(secret, REDACTION_REPLACEMENT)

        text = AUTHORIZATION_HEADER_RE.sub(_replace_authorization_header, text)
        text = BEARER_TOKEN_RE.sub(
            lambda match: f"{match.group(1)}{REDACTION_REPLACEMENT}", text
        )
        text = URL_SECRET_RE.sub(
            lambda match: f"{match.group(1)}{REDACTION_REPLACEMENT}", text
        )
        text = ENV_SECRET_ASSIGNMENT_RE.sub(
            lambda match: (
                f"{match.group(1)}{match.group(2)}{REDACTION_REPLACEMENT}"
            ),
            text,
        )
        text = TEXT_SECRET_ASSIGNMENT_RE.sub(_replace_text_assignment, text)
        text = OPENAI_STYLE_KEY_RE.sub(REDACTION_REPLACEMENT, text)
        text = AWS_ACCESS_KEY_RE.sub(REDACTION_REPLACEMENT, text)
        text = GITHUB_TOKEN_RE.sub(REDACTION_REPLACEMENT, text)
        text = SLACK_TOKEN_RE.sub(REDACTION_REPLACEMENT, text)
        return text
    except Exception:
        return REDACTION_FAILURE_REPLACEMENT


def sanitize(value: Any, parent_key: Any = "") -> Any:
    """递归脱敏 JSON 兼容结构，同时保留正常 token 用量统计。"""
    try:
        if is_sensitive_field_name(parent_key):
            return REDACTION_REPLACEMENT
        if isinstance(value, dict):
            sanitized: Dict[Any, Any] = {}
            for key, item in value.items():
                safe_key = redact_text(key) if isinstance(key, str) else key
                sanitized[safe_key] = (
                    REDACTION_REPLACEMENT
                    if is_sensitive_field_name(key)
                    else sanitize(item, key)
                )
            return sanitized
        if isinstance(value, list):
            return [sanitize(item, parent_key) for item in value]
        if isinstance(value, tuple):
            return tuple(sanitize(item, parent_key) for item in value)
        if isinstance(value, str):
            return redact_text(value)
        return value
    except Exception:
        return REDACTION_FAILURE_REPLACEMENT


def redaction_metadata() -> Dict[str, Any]:
    return {
        "applied": True,
        "policy": REDACTION_POLICY,
        "replacement": REDACTION_REPLACEMENT,
        "fail_closed": True,
    }


def assert_no_known_secrets(value: Any) -> None:
    """确认安全文本里没有已知凭据，且再次脱敏应保持不变。"""
    text = value if isinstance(value, str) else str(value)
    for secret in runtime_secret_values():
        if secret in text:
            raise RedactionError("known runtime secret remains after redaction")
    if redact_text(text) != text:
        raise RedactionError("detectable credential remains after redaction")


def write_sanitized_json(path: Path, value: Any) -> Any:
    """强制脱敏后写 JSON；失败时只落一个不含原文的安全占位文件。"""
    try:
        safe_value = sanitize(value)
        text = json.dumps(safe_value, ensure_ascii=False, indent=2)
        assert_no_known_secrets(text)
        path.write_text(text, encoding="utf-8")
        return safe_value
    except Exception as exc:
        fallback = {
            "run_status": "redaction_failed",
            "redaction": redaction_metadata(),
            "error_type": type(exc).__name__,
            "message": "output was not persisted because mandatory redaction failed",
        }
        path.write_text(
            json.dumps(fallback, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        raise RedactionError(
            f"安全写入失败（仅已写入脱敏占位文件）: {type(exc).__name__}"
        ) from None


def safe_print(*values: Any, sep: str = " ", end: str = "\n") -> None:
    """控制台统一出口，避免异常信息绕过 TaskLogger。"""
    message = sep.join(str(value) for value in values)
    print(redact_text(message), end=end, flush=True)


def render_value(value: Any, limit: Optional[int] = LOG_VALUE_LIMIT) -> str:
    if value is None:
        return ""
    safe_value = sanitize(value)
    if isinstance(safe_value, str):
        text = safe_value
    else:
        try:
            text = json.dumps(safe_value, ensure_ascii=False, indent=2, sort_keys=True)
        except Exception:
            text = redact_text(repr(safe_value))
    text = redact_text(text)
    if limit is not None and len(text) > limit:
        return text[:limit] + f"\n…[truncated, original_chars={len(text)}]"
    return text


class TaskLogger:
    """同时写终端和宿主侧日志文件，确保沙箱销毁后仍能查看现场。"""

    def __init__(self, path: Path):
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text("", encoding="utf-8")

    def log(self, message: str = "", *, console: bool = True) -> None:
        timestamp = datetime.now().astimezone().isoformat(timespec="seconds")
        safe_message = redact_text(message)
        line = f"[{timestamp}] {safe_message}"
        with self.path.open("a", encoding="utf-8") as stream:
            stream.write(line + "\n")
        if console:
            safe_print(safe_message)

    def block(self, title: str, value: Any, *, console: bool = True) -> None:
        # 日志文件保留完整内容；终端只截断超长块，避免一次工具输出淹没实时进度。
        full_text = render_value(value, limit=None)
        full_message = f"{title}:\n{full_text}" if full_text else f"{title}: <empty>"
        self.log(full_message, console=False)
        if console:
            display_text = render_value(value)
            safe_print(
                f"{title}:\n{display_text}" if display_text else f"{title}: <empty>",
            )


class TaskRunFailed(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        stage: str,
        current_turn: Optional[int],
        failure_path: Path,
        log_path: Path,
        tool_usage: Dict[str, int],
        timed_out: bool = False,
        run_attempt: int = 0,
    ):
        super().__init__(message)
        self.stage = stage
        self.current_turn = current_turn
        self.failure_path = failure_path
        self.log_path = log_path
        self.tool_usage = tool_usage
        self.timed_out = timed_out
        self.run_attempt = run_attempt


class TurnTimeoutError(RuntimeError):
    """单轮请求被 GNU timeout 以 124 终止。"""


def message_id(message: Dict[str, Any]) -> Optional[str]:
    return (message.get("info") or {}).get("id")


def extract_turn_details(messages: List[Dict[str, Any]]) -> Dict[str, Any]:
    assistant_text: List[str] = []
    reasoning: List[str] = []
    tools: List[Dict[str, Any]] = []
    finishes: List[Dict[str, Any]] = []
    for message in messages:
        info = message.get("info") or {}
        if info.get("role") != "assistant":
            continue
        for part in message.get("parts") or []:
            part_type = part.get("type")
            if part_type == "text" and part.get("text"):
                assistant_text.append(part["text"])
            elif part_type == "reasoning" and part.get("text"):
                reasoning.append(part["text"])
            elif part_type == "tool":
                state = part.get("state") or {}
                tools.append(
                    {
                        "tool": part.get("tool"),
                        "call_id": part.get("callID"),
                        "status": state.get("status"),
                        "title": state.get("title"),
                        "input": state.get("input"),
                        "output": state.get("output"),
                        "error": state.get("error"),
                    }
                )
        finishes.append(
            {
                "message_id": info.get("id"),
                "finish": info.get("finish"),
                "error": info.get("error"),
                "tokens": info.get("tokens"),
            }
        )
    return {
        "assistant_text": assistant_text,
        "reasoning": reasoning,
        "tools": tools,
        "finishes": finishes,
    }


def log_turn_details(
    logger: TaskLogger,
    turn_idx: int,
    messages: List[Dict[str, Any]],
    *,
    partial: bool = False,
) -> Dict[str, Any]:
    details = extract_turn_details(messages)
    prefix = f"TURN {turn_idx} PARTIAL" if partial else f"TURN {turn_idx} RESULT"
    if not messages:
        logger.log(f"{prefix}: no new messages captured")
        return details

    if details["reasoning"]:
        logger.block(f"{prefix} MODEL_REASONING", details["reasoning"])
    for number, tool in enumerate(details["tools"], 1):
        logger.log(
            f"{prefix} TOOL[{number}] name={tool.get('tool')} "
            f"status={tool.get('status')} call_id={tool.get('call_id')}"
        )
        logger.block(f"{prefix} TOOL[{number}] INPUT", tool.get("input"))
        logger.block(f"{prefix} TOOL[{number}] OUTPUT", tool.get("output"))
        if tool.get("error"):
            logger.block(f"{prefix} TOOL[{number}] ERROR", tool.get("error"))
    if details["assistant_text"]:
        logger.block(f"{prefix} ASSISTANT_REPLY", details["assistant_text"])
    else:
        logger.log(f"{prefix} ASSISTANT_REPLY: <empty>")
    logger.block(f"{prefix} FINISH", details["finishes"])
    return details


def summarize_tool_usage(messages: List[Dict[str, Any]]) -> Dict[str, int]:
    counts = Counter(
        part.get("tool")
        for message in messages
        for part in (message.get("parts") or [])
        if part.get("type") == "tool" and part.get("tool")
    )
    return dict(sorted(counts.items()))


def load_tasks(path: Path) -> List[Dict[str, Any]]:
    text = path.read_text(encoding="utf-8")
    if path.suffix.lower() == ".jsonl":
        tasks = [json.loads(line) for line in text.splitlines() if line.strip()]
    else:
        data = json.loads(text)
        if isinstance(data, list):
            tasks = data
        else:
            tasks = [data]
    for t in tasks:
        t["_task_source_dir"] = str(path.resolve().parent)
        if t.get("schema_version") not in (None, "sandbox_task.v1"):
            raise ValueError(
                f"unsupported schema_version={t.get('schema_version')} "
                f"task_id={t.get('task_id')}"
            )
        if not t.get("task_id"):
            raise ValueError("task missing task_id")
        if not t.get("turns"):
            raise ValueError(f"task {t['task_id']} missing turns")
    return tasks


def llm_envs() -> Dict[str, str]:
    base = os.environ.get("EVAL_LLM_BASE_URL", "")
    key = os.environ.get("EVAL_LLM_API_KEY", "")
    if not base or not key:
        raise RuntimeError("需要 EVAL_LLM_BASE_URL 与 EVAL_LLM_API_KEY（见 sandbox-image/.env）")
    return {
        "EVAL_LLM_BASE_URL": base,
        "EVAL_LLM_API_KEY": key,
        "OPENAI_API_KEY": key,
        "OPENCODE_CONFIG": "/opt/opencode/config/opencode.json",
        "OPENCODE_MODELS_PATH": "/opt/opencode/config/models.json",
        "OPENCODE_DISABLE_MODELS_FETCH": "1",
        "OPENCODE_DISABLE_AUTOUPDATE": "1",
        "OPENCODE_DISABLE_SHARE": "1",
        "OPENCODE_DISABLE_APP_PROXY": "1",
        "OPENCODE_DISABLE_DEFAULT_PLUGINS": "1",
        "OPENCODE_DISABLE_LSP_DOWNLOAD": "1",
    }


def resolve_workspace_source(item: Dict[str, Any], source_dir: Path) -> Path:
    raw_source_path = item.get("source_path")
    if not isinstance(raw_source_path, str) or not raw_source_path:
        raise ValueError(f"workspace file missing source_path: {item.get('path')}")
    relative = Path(raw_source_path)
    if relative.is_absolute():
        raise ValueError(f"workspace source_path must be relative: {raw_source_path}")

    root = source_dir.resolve()
    source = (root / relative).resolve()
    try:
        source.relative_to(root)
    except ValueError as exc:
        raise ValueError(f"workspace source_path escapes task directory: {raw_source_path}") from exc
    if not source.is_file():
        raise ValueError(f"workspace source file not found: {raw_source_path}")
    return source


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify_workspace_source(item: Dict[str, Any], source: Path) -> None:
    expected_sha256 = item.get("sha256")
    if not expected_sha256:
        return
    actual_sha256 = sha256_file(source)
    if actual_sha256 != expected_sha256:
        raise ValueError(
            f"workspace file sha256 mismatch: {item.get('path')} "
            f"expected={expected_sha256} actual={actual_sha256}"
        )


def workspace_file_size(item: Dict[str, Any], source_dir: Path) -> int:
    if item.get("source_path"):
        return resolve_workspace_source(item, source_dir).stat().st_size
    content = item.get("content", "")
    if not isinstance(content, str):
        raise ValueError(f"workspace text file content must be a string: {item.get('path')}")
    return len(content.encode("utf-8"))


def workspace_file_sha256(item: Dict[str, Any], source_dir: Path) -> str:
    if item.get("source_path"):
        source = resolve_workspace_source(item, source_dir)
        return sha256_file(source)
    content = item.get("content", "")
    if not isinstance(content, str):
        raise ValueError(f"workspace text file content must be a string: {item.get('path')}")
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def normalize_workspace_relative_path(raw_path: str) -> str:
    if not isinstance(raw_path, str) or not raw_path:
        raise ValueError("workspace path must be a non-empty string")
    path = PurePosixPath(raw_path.lstrip("/"))
    if not path.parts or path == PurePosixPath(".") or ".." in path.parts:
        raise ValueError(f"unsafe workspace path: {raw_path!r}")
    return path.as_posix()


def record_workspace_baseline(
    baseline: Dict[str, str],
    items: List[Dict[str, Any]],
    source_dir: Path,
) -> None:
    for item in items:
        rel = normalize_workspace_relative_path(item["path"])
        baseline[rel] = workspace_file_sha256(item, source_dir)


def build_turn_user_message(turn: Dict[str, Any]) -> str:
    message = turn["user_message"]
    attachments = turn.get("attachments") or []
    if not attachments:
        return message
    attachment_lines = "\n".join(f"- {path}" for path in attachments)
    return f"{message}\n\n本轮附件已放在工作区，请先读取附件内容再回答：\n{attachment_lines}"


def workspace_files_by_path(files: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    result: Dict[str, Dict[str, Any]] = {}
    for item in files or []:
        path = item.get("path")
        if not path:
            raise ValueError("workspace file missing path")
        if path in result:
            raise ValueError(f"duplicate workspace file path: {path}")
        result[path] = item
    return result


def write_workspace_files(
    sbx,
    workdir: str,
    files: List[Dict[str, Any]],
    source_dir: Path,
) -> None:
    for item in files or []:
        rel = item["path"].lstrip("/")
        remote = f"{workdir}/{rel}"
        parent = str(Path(remote).parent)
        run(sbx, f"mkdir -p {json.dumps(parent)}")
        if item.get("source_path"):
            source = resolve_workspace_source(item, source_dir)
            verify_workspace_source(item, source)
            # e2b files.write 支持 IO；直接流式上传 sidecar 文件，无需 Base64。
            with source.open("rb") as stream:
                sbx.files.write(remote, stream)
        else:
            content = item.get("content", "")
            if not isinstance(content, str):
                raise ValueError(
                    f"workspace text file content must be a string: {item.get('path')}"
                )
            sbx.files.write(remote, content)


def write_workspace(
    sbx,
    workdir: str,
    files: List[Dict[str, Any]],
    source_dir: Path,
) -> None:
    run(sbx, f"mkdir -p {workdir} && rm -rf {workdir}/* {workdir}/.[!.]* 2>/dev/null; true")
    write_workspace_files(sbx, workdir, files, source_dir)


def initial_workspace_files(task: Dict[str, Any]) -> List[Dict[str, Any]]:
    attachment_paths = {
        path
        for turn in (task.get("turns") or [])
        for path in (turn.get("attachments") or [])
    }
    files = task.get("workspace_files") or []
    by_path = workspace_files_by_path(files)
    missing = sorted(attachment_paths - set(by_path))
    if missing:
        raise ValueError(f"turn attachments missing from workspace_files: {missing}")
    return [item for item in files if item["path"] not in attachment_paths]


def stage_turn_attachments(
    sbx,
    workdir: str,
    turn: Dict[str, Any],
    files_by_path: Dict[str, Dict[str, Any]],
    source_dir: Path,
) -> List[str]:
    paths = turn.get("attachments") or []
    missing = sorted(set(paths) - set(files_by_path))
    if missing:
        raise ValueError(f"turn attachments missing from workspace_files: {missing}")
    write_workspace_files(
        sbx,
        workdir,
        [files_by_path[path] for path in paths],
        source_dir,
    )
    return paths


def wait_serve(sbx, base: str, seconds: int = 60) -> None:
    deadline = time.time() + seconds
    attempts = 0
    last_probe = ""
    while time.time() < deadline:
        attempts += 1
        ready = run(
            sbx,
            f"timeout 4 curl -sS --connect-timeout 2 "
            f"-o /dev/null -w '%{{http_code}}' {base}/config "
            "2>/dev/null || echo 000",
            # shell 内层最多 4 秒；宿主侧再留少量余量，避免单次探针
            # 被 create_eval_sandbox.run() 的默认 300 秒超时放大。
            timeout=10,
        )
        last_probe = (ready.stdout or "").strip()
        if last_probe == "200":
            return
        time.sleep(2)
    log = run(
        sbx,
        "tail -n 80 /tmp/opencode_serve.log 2>/dev/null || true",
        timeout=10,
    )
    raise RuntimeError(
        f"opencode serve 未就绪（attempts={attempts}, last_probe={last_probe or 'empty'}）:\n"
        f"{log.stdout}"
    )


def start_serve(sbx, workdir: str, envs: Dict[str, str], port: int) -> str:
    base = f"http://127.0.0.1:{port}"
    alive = run(sbx, "pgrep -f '[o]pencode serve' >/dev/null && echo yes || echo no")
    if "yes" not in (alive.stdout or ""):
        sbx.commands.run(
            f'export PATH="{DEFAULT_PATH}"; cd {workdir} && '
            f"opencode serve --hostname 127.0.0.1 --port {port} "
            "> /tmp/opencode_serve.log 2>&1",
            user="root",
            envs=envs,
            background=True,
            timeout=0,
        )
    wait_serve(sbx, base)
    return base


def create_session(sbx, base: str) -> Dict[str, Any]:
    resp = run(
        sbx,
        f"curl -sS -X POST {base}/session "
        "-H 'Content-Type: application/json' -d '{}'",
        timeout=40,
    )
    try:
        return json.loads((resp.stdout or "").strip().splitlines()[0])
    except Exception as e:
        raise RuntimeError(
            f"建会话失败: stdout={(resp.stdout or '')[:400]} stderr={(resp.stderr or '')[:200]}"
        ) from e


def send_turn(
    sbx,
    base: str,
    workdir: str,
    session_id: str,
    turn_idx: int,
    user_message: str,
    model_id: str,
    turn_wait_s: int,
) -> None:
    request = {
        "model": {"providerID": "openai", "modelID": model_id},
        "parts": [{"type": "text", "text": user_message}],
    }
    req_path = f"/tmp/req_t{turn_idx}.json"
    out_path = f"/tmp/resp_t{turn_idx}.json"
    err_path = f"/tmp/resp_t{turn_idx}.err"
    status_path = f"/tmp/resp_t{turn_idx}.status"
    run(sbx, f"rm -f {out_path} {err_path} {status_path}")
    sbx.files.write(req_path, json.dumps(request, ensure_ascii=False))

    sbx.commands.run(
        f'export PATH="{DEFAULT_PATH}"; cd {workdir} && '
        f"timeout {turn_wait_s} curl -sS -X POST {base}/session/{session_id}/message "
        f"-H 'Content-Type: application/json' --data @{req_path} "
        f"> {out_path} 2> {err_path}; "
        f"printf '%s' $? > {status_path}",
        user="root",
        background=True,
        timeout=0,
    )

    deadline = time.time() + turn_wait_s + 30
    while time.time() < deadline:
        state = run(
            sbx,
            f"if test -f {status_path}; then "
            f"rc=$(cat {status_path}); "
            f"if test \"$rc\" = 0 && test -s {out_path}; then echo DONE; "
            f"else echo EXIT:$rc; fi; "
            "else echo RUNNING; fi",
        )
        state_text = (state.stdout or "").strip()
        if state_text == "DONE":
            raw = sbx.files.read(out_path)
            try:
                response = json.loads(raw)
            except Exception as e:
                raise RuntimeError(
                    f"turn {turn_idx} 返回了非 JSON 响应: {render_value(raw, 2000)}"
                ) from e
            if not isinstance(response, dict) or not isinstance(response.get("info"), dict):
                raise RuntimeError(
                    f"turn {turn_idx} 返回了错误响应: {render_value(response, 4000)}"
                )
            if response["info"].get("error"):
                raise RuntimeError(
                    f"turn {turn_idx} assistant error: "
                    f"{render_value(response['info']['error'], 4000)}"
                )
            return
        if state_text.startswith("EXIT:"):
            stderr = safe_remote_read(sbx, err_path, limit=4000)
            body = safe_remote_read(sbx, out_path, limit=4000)
            error_type = TurnTimeoutError if state_text == "EXIT:124" else RuntimeError
            raise error_type(
                f"turn {turn_idx} 请求提前退出（{state_text}）: "
                f"stderr={render_value(stderr, 4000)} "
                f"body={render_value(body, 4000)}"
            )
        time.sleep(3)
    err = run(
        sbx,
        f"echo '--- response stderr ---'; head -c 2000 {err_path} 2>/dev/null; "
        f"echo; echo '--- response body ---'; head -c 2000 {out_path} 2>/dev/null; "
        f"echo; echo '--- session status ---'; curl -sS {base}/session/status 2>/dev/null; "
        f"echo; echo '--- pending questions ---'; curl -sS {base}/question 2>/dev/null; "
        "echo; echo '--- opencode log ---'; tail -n 80 /tmp/opencode_serve.log 2>/dev/null",
        timeout=60,
    )
    raise RuntimeError(f"turn {turn_idx} 超时，现场诊断如下:\n{err.stdout}")


def fetch_messages(sbx, base: str, session_id: str) -> List[Dict[str, Any]]:
    resp = run(sbx, f"curl -sS {base}/session/{session_id}/message", timeout=60)
    return json.loads(resp.stdout or "[]")


def project_relative_path(path: Path, project_root: Path) -> str:
    resolved = path.resolve()
    root = project_root.resolve()
    try:
        return resolved.relative_to(root).as_posix()
    except ValueError as exc:
        raise ValueError(
            f"artifact output must be inside project root: {resolved} (root={root})"
        ) from exc


def read_workspace_file_payloads(
    sbx,
    workdir: str,
    remote_archive: str,
) -> Dict[str, bytes]:
    """归档并读取工作区中的全部普通文件；忽略 .git 与非普通文件。"""
    run(
        sbx,
        f"tar -C {json.dumps(workdir)} --exclude='./.git' "
        f"-cf {json.dumps(remote_archive)} .",
        timeout=300,
    )
    archive_bytes = sbx.files.read(remote_archive, format="bytes")
    if not isinstance(archive_bytes, (bytes, bytearray)):
        raise TypeError(
            "e2b files.read(format='bytes') returned "
            f"{type(archive_bytes).__name__}, expected bytes"
        )

    payloads: Dict[str, bytes] = {}
    with tarfile.open(fileobj=io.BytesIO(bytes(archive_bytes)), mode="r:") as archive:
        for member in archive.getmembers():
            if not member.isfile():
                continue
            rel = normalize_workspace_relative_path(member.name)
            source = archive.extractfile(member)
            if source is None:
                raise RuntimeError(f"cannot read archived workspace file: {rel}")
            payloads[rel] = source.read()
    return payloads


def workspace_payload_hashes(payloads: Dict[str, bytes]) -> Dict[str, str]:
    return {
        path: hashlib.sha256(payload).hexdigest()
        for path, payload in payloads.items()
    }


def build_workspace_diff(
    before_hashes: Dict[str, str],
    after_hashes: Dict[str, str],
) -> Dict[str, List[str]]:
    return {
        "created": sorted(path for path in after_hashes if path not in before_hashes),
        "modified": sorted(
            path
            for path, digest in after_hashes.items()
            if path in before_hashes and before_hashes[path] != digest
        ),
        "deleted": sorted(path for path in before_hashes if path not in after_hashes),
    }


def workspace_diff_has_changes(workspace_diff: Dict[str, List[str]]) -> bool:
    return any(workspace_diff.get(kind) for kind in ("created", "modified", "deleted"))


def persist_workspace_snapshot(
    payloads: Dict[str, bytes],
    snapshot_dir: Path,
    project_root: Path,
) -> Dict[str, Any]:
    """保存一轮结束时的完整普通文件副本，并返回轨迹清单。"""
    project_relative_path(snapshot_dir, project_root)
    snapshot_dir.parent.mkdir(parents=True, exist_ok=True)
    if snapshot_dir.exists():
        raise FileExistsError(f"workspace snapshot directory already exists: {snapshot_dir}")

    staging_dir = Path(
        tempfile.mkdtemp(prefix=f".{snapshot_dir.name}.", dir=snapshot_dir.parent)
    )
    files: List[Dict[str, Any]] = []
    try:
        for rel in sorted(payloads):
            payload = payloads[rel]
            local_path = staging_dir.joinpath(*PurePosixPath(rel).parts)
            local_path.parent.mkdir(parents=True, exist_ok=True)
            local_path.write_bytes(payload)
            final_path = snapshot_dir.joinpath(*PurePosixPath(rel).parts)
            files.append(
                {
                    "path": rel,
                    "bytes": len(payload),
                    "sha256": hashlib.sha256(payload).hexdigest(),
                    "snapshot_path": project_relative_path(final_path, project_root),
                }
            )
        staging_dir.rename(snapshot_dir)
    except Exception:
        shutil.rmtree(staging_dir, ignore_errors=True)
        raise

    return {
        "root": project_relative_path(snapshot_dir, project_root),
        "file_count": len(files),
        "total_bytes": sum(item["bytes"] for item in files),
        "files": files,
    }


def capture_turn_workspace(
    sbx,
    workdir: str,
    turn_idx: int,
    snapshot_dir: Path,
    project_root: Path,
    before_hashes: Dict[str, str],
) -> tuple[Optional[Dict[str, Any]], Dict[str, List[str]], Dict[str, str]]:
    """扫描一轮结束状态；仅在发生增删改时落盘完整快照。"""
    payloads = read_workspace_file_payloads(
        sbx,
        workdir,
        f"/tmp/eval-workspace-turn-{turn_idx}.tar",
    )
    after_hashes = workspace_payload_hashes(payloads)
    workspace_diff = build_workspace_diff(before_hashes, after_hashes)
    workspace_snapshot = None
    if workspace_diff_has_changes(workspace_diff):
        workspace_snapshot = persist_workspace_snapshot(
            payloads,
            snapshot_dir,
            project_root,
        )
    return workspace_snapshot, workspace_diff, after_hashes


def download_workspace_artifacts(
    sbx,
    workdir: str,
    artifact_dir: Path,
    project_root: Path,
    baseline_hashes: Dict[str, str],
) -> tuple[Dict[str, str], Dict[str, List[str]]]:
    """下载最终工作区中新增或修改的文件，并返回路径映射与工作区差异。"""
    project_relative_path(artifact_dir, project_root)
    artifact_dir.parent.mkdir(parents=True, exist_ok=True)
    if artifact_dir.exists():
        raise FileExistsError(f"artifact directory already exists: {artifact_dir}")

    file_payloads = read_workspace_file_payloads(
        sbx,
        workdir,
        "/tmp/eval-workspace-final.tar",
    )
    final_hashes = workspace_payload_hashes(file_payloads)
    workspace_diff = build_workspace_diff(baseline_hashes, final_hashes)
    created = workspace_diff["created"]
    modified = workspace_diff["modified"]

    staging_dir = Path(
        tempfile.mkdtemp(prefix=f".{artifact_dir.name}.", dir=artifact_dir.parent)
    )
    artifacts: Dict[str, str] = {}
    try:
        for rel in created + modified:
            local_path = staging_dir.joinpath(*PurePosixPath(rel).parts)
            local_path.parent.mkdir(parents=True, exist_ok=True)
            local_path.write_bytes(file_payloads[rel])
            final_path = artifact_dir.joinpath(*PurePosixPath(rel).parts)
            artifacts[rel] = project_relative_path(final_path, project_root)
        staging_dir.rename(artifact_dir)
    except Exception:
        shutil.rmtree(staging_dir, ignore_errors=True)
        raise

    return artifacts, workspace_diff


def safe_remote_read(sbx, path: str, limit: int = 200_000) -> Optional[str]:
    try:
        content = sbx.files.read(path)
        if content is None:
            return None
        if len(content) > limit:
            return content[:limit] + f"\n…[truncated, original_chars={len(content)}]"
        return content
    except Exception:
        return None


def safe_api_json(sbx, url: str) -> Any:
    try:
        # URL 里可能包含 `&` 等 shell 元字符，必须整体引用，避免参数被拆成后台命令。
        response = run(sbx, f"curl -sS {json.dumps(url)}", timeout=60)
        raw = response.stdout or ""
        return json.loads(raw) if raw.strip() else None
    except Exception as exc:
        return {"capture_error": f"{type(exc).__name__}: {exc}"}


def capture_failure_diagnostics(
    sbx,
    *,
    base: Optional[str],
    session_id: Optional[str],
    workdir: str,
    task: Dict[str, Any],
    artifact_dir: Path,
    project_root: Path,
    baseline_hashes: Dict[str, str],
    captured_artifacts: Optional[Dict[str, str]] = None,
    captured_workspace_diff: Optional[Dict[str, List[str]]] = None,
) -> Dict[str, Any]:
    diagnostics: Dict[str, Any] = {
        "messages": [],
        "session_status": None,
        "pending_questions": None,
        "child_sessions": None,
        "opencode_server_log": safe_remote_read(sbx, "/tmp/opencode_serve.log"),
        "service_log": safe_remote_read(sbx, "/tmp/eval-services.log"),
        "turn_http_files": {},
    }
    if base:
        diagnostics["session_status"] = safe_api_json(sbx, f"{base}/session/status")
        diagnostics["pending_questions"] = safe_api_json(sbx, f"{base}/question")
    if base and session_id:
        try:
            diagnostics["messages"] = fetch_messages(sbx, base, session_id)
        except Exception as exc:
            diagnostics["messages_capture_error"] = f"{type(exc).__name__}: {exc}"
        diagnostics["child_sessions"] = safe_api_json(
            sbx, f"{base}/session/{session_id}/children"
        )

    for turn in task.get("turns") or []:
        idx = int(turn.get("idx") or 0)
        diagnostics["turn_http_files"][str(idx)] = {
            "request": safe_remote_read(sbx, f"/tmp/req_t{idx}.json"),
            "response": safe_remote_read(sbx, f"/tmp/resp_t{idx}.json"),
            "stderr": safe_remote_read(sbx, f"/tmp/resp_t{idx}.err"),
            "exit_status": safe_remote_read(sbx, f"/tmp/resp_t{idx}.status"),
        }

    if captured_artifacts is not None and captured_workspace_diff is not None:
        artifacts = captured_artifacts
        workspace_diff = captured_workspace_diff
    else:
        try:
            artifacts, workspace_diff = download_workspace_artifacts(
                sbx,
                workdir,
                artifact_dir,
                project_root,
                baseline_hashes,
            )
        except Exception as exc:
            diagnostics["artifacts_capture_error"] = f"{type(exc).__name__}: {exc}"
            artifacts = {}
            workspace_diff = {"created": [], "modified": [], "deleted": []}
    diagnostics["artifacts"] = artifacts
    diagnostics["workspace_diff"] = workspace_diff
    return diagnostics


def run_one_task(
    task: Dict[str, Any],
    out_dir: Path,
    force: bool,
    turn_wait_s: int,
    keep_sandbox: bool,
    run_attempt: int = 0,
) -> Dict[str, Any]:
    task_id = task["task_id"]
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    attempt_suffix = f"__retry{run_attempt}" if run_attempt else ""
    run_name = f"{task_id}__{stamp}{attempt_suffix}"
    out_path = out_dir / f"{run_name}.trajectory.json"
    log_path = out_dir / f"{run_name}.run.log"
    failure_path = out_dir / f"{run_name}.failure.json"
    artifact_dir = out_dir / f"{run_name}.artifacts"
    snapshot_root = out_dir / f"{run_name}.snapshots"
    # 简单续跑：同 task 已有成功产物且非 force 则跳过
    if not force:
        existing = sorted(out_dir.glob(f"{task_id}__*.trajectory.json"))
        if existing:
            safe_print(f"[skip] {task_id} 已有 {existing[-1].name}（加 --force 重跑）")
            return {"path": str(existing[-1]), "skipped": True}

    out_dir.mkdir(parents=True, exist_ok=True)
    logger = TaskLogger(log_path)
    model_id = selected_model_id()
    workdir = f"/workspace/tasks/{task_id}"
    task_source_dir = Path(task.get("_task_source_dir") or Path.cwd()).resolve()
    project_root = ROOT.parent.resolve()
    port = int(os.getenv("EVAL_OPENCODE_PORT", "4096"))
    stage = "initialize"
    current_turn: Optional[int] = None
    sbx = None
    base: Optional[str] = None
    session: Optional[Dict[str, Any]] = None
    session_id: Optional[str] = None
    turn_logs: List[Dict[str, Any]] = []
    logged_message_ids: set[str] = set()
    baseline_hashes: Dict[str, str] = {}
    current_workspace_hashes: Dict[str, str] = {}
    artifacts: Dict[str, str] = {}
    workspace_diff: Dict[str, List[str]] = {
        "created": [],
        "modified": [],
        "deleted": [],
    }
    artifacts_captured = False
    model_relay = None

    logger.log(f"==== {task_id} | turns={len(task['turns'])} ====")
    logger.log(f"RUN_LOG={log_path}")
    logger.log(f"model={model_id} workdir={workdir} turn_wait_s={turn_wait_s}")
    try:
        stage = "load_llm_config"
        envs = llm_envs()
        stage = "create_sandbox"
        sbx = create_sandbox()
        logger.log(f"sandbox_id={getattr(sbx, 'sandbox_id', None)}")

        if relay_enabled():
            stage = "start_model_relay"
            model_relay = start_model_relay_from_env(sbx, log=logger.log)
            envs = model_relay.client_envs(envs)

        # 基于默认配置注册本次模型；切换模型不修改 opencode.json，也不重建镜像。
        stage = "sync_opencode_config"
        config = ROOT / "opencode.json"
        if config.exists():
            sync_runtime_opencode_config(sbx, config, model_id)

        stage = "write_workspace"
        task_workspace_files = task.get("workspace_files") or []
        task_workspace_files_by_path = workspace_files_by_path(task_workspace_files)
        initial_files = initial_workspace_files(task)
        write_workspace(
            sbx,
            workdir,
            initial_files,
            task_source_dir,
        )
        record_workspace_baseline(baseline_hashes, initial_files, task_source_dir)
        current_workspace_hashes = dict(baseline_hashes)
        logger.block(
            "WORKSPACE_INPUT_FILES",
            [item.get("path") for item in task_workspace_files],
        )

        stage = "start_opencode_serve"
        base = start_serve(sbx, workdir, envs, port)
        stage = "inspect_opencode_tools"
        tool_ids = safe_api_json(sbx, f"{base}/experimental/tool/ids")
        tool_schemas = safe_api_json(
            sbx,
            f"{base}/experimental/tool?provider=openai&model={model_id}",
        )
        mcp_status = safe_api_json(sbx, f"{base}/mcp")
        logger.block("OPENCODE_TOOL_IDS", tool_ids)
        logger.block(
            "OPENCODE_MODEL_TOOL_SCHEMA_IDS",
            [item.get("id") for item in tool_schemas]
            if isinstance(tool_schemas, list)
            else tool_schemas,
        )
        logger.block("OPENCODE_MCP_STATUS", mcp_status)

        stage = "create_session"
        session = create_session(sbx, base)
        session_id = session["id"]
        logger.log(f"session={session_id}")

        for turn in sorted(task["turns"], key=lambda t: t.get("idx", 0)):
            idx = int(turn.get("idx") or 0)
            current_turn = idx
            stage = f"turn_{idx}"
            staged_attachments = stage_turn_attachments(
                sbx,
                workdir,
                turn,
                task_workspace_files_by_path,
                task_source_dir,
            )
            if staged_attachments:
                record_workspace_baseline(
                    baseline_hashes,
                    [task_workspace_files_by_path[path] for path in staged_attachments],
                    task_source_dir,
                )
                record_workspace_baseline(
                    current_workspace_hashes,
                    [task_workspace_files_by_path[path] for path in staged_attachments],
                    task_source_dir,
                )
                logger.block(f"TURN {idx} ATTACHMENTS", staged_attachments)
            turn_workspace_before = dict(current_workspace_hashes)
            msg = build_turn_user_message(turn)
            logger.log(f"---- TURN {idx} START | user_chars={len(msg)} ----")
            logger.block(f"TURN {idx} USER_MESSAGE", msg)
            messages_before = fetch_messages(sbx, base, session_id)
            before_ids = {message_id(item) for item in messages_before if message_id(item)}
            t0 = time.time()
            send_turn(
                sbx,
                base,
                workdir,
                session_id,
                idx,
                msg,
                model_id,
                turn_wait_s,
            )
            elapsed = time.time() - t0
            messages_after = fetch_messages(sbx, base, session_id)
            new_messages = [
                item
                for item in messages_after
                if not message_id(item) or message_id(item) not in before_ids
            ]
            details = log_turn_details(logger, idx, new_messages)
            logged_message_ids.update(
                item_id for item_id in (message_id(item) for item in new_messages) if item_id
            )
            stage = f"turn_{idx}_workspace_scan"
            workspace_snapshot, turn_workspace_diff, current_workspace_hashes = (
                capture_turn_workspace(
                    sbx,
                    workdir,
                    idx,
                    snapshot_root / f"turn_{idx:03d}",
                    project_root,
                    turn_workspace_before,
                )
            )
            logger.block(f"TURN {idx} WORKSPACE_DIFF", turn_workspace_diff)
            if workspace_snapshot is not None:
                logger.block(f"TURN {idx} WORKSPACE_SNAPSHOT", workspace_snapshot)
            else:
                logger.log(f"TURN {idx} WORKSPACE_SNAPSHOT=not_saved_no_changes")
            logger.log(f"---- TURN {idx} END | elapsed_s={elapsed:.1f} ----")
            turn_logs.append(
                {
                    "idx": idx,
                    "elapsed_s": round(elapsed, 2),
                    "user_message": msg,
                    "assistant_text": details["assistant_text"],
                    "tools": details["tools"],
                    "finishes": details["finishes"],
                    "workspace_diff": turn_workspace_diff,
                    "workspace_snapshot": workspace_snapshot,
                }
            )

        stage = "fetch_final_messages"
        messages = fetch_messages(sbx, base, session_id)
        tool_usage = summarize_tool_usage(messages)
        logger.block("TOOL_USAGE_SUMMARY", tool_usage)
        stage = "download_artifacts"
        artifacts, workspace_diff = download_workspace_artifacts(
            sbx,
            workdir,
            artifact_dir,
            project_root,
            baseline_hashes,
        )
        artifacts_captured = True
        logger.block("WORKSPACE_DIFF", workspace_diff)
        logger.log(f"ARTIFACT_DIR={artifact_dir}")

        stage = "write_trajectory"
        trajectory = {
            "schema_version": "sandbox_trajectory.v1",
            "run_status": "completed",
            "captured_at": datetime.now().astimezone().isoformat(),
            "log_path": str(log_path),
            "sandbox": {
                "image": os.getenv("EVAL_IMAGE"),
                "sandbox_id": getattr(sbx, "sandbox_id", None),
                "opencode_version": "1.18.16",
            },
            "model": {"provider_id": "openai", "model_id": model_id},
            "model_transport": (
                {
                    "type": "e2b_control_relay",
                    "upstream_base_url": os.getenv("EVAL_LLM_BASE_URL"),
                    "request_count": model_relay.request_count,
                }
                if model_relay is not None
                else {"type": "direct"}
            ),
            "task": {
                "task_id": task_id,
                "schema_version": task.get("schema_version", "sandbox_task.v1"),
                "workspace": workdir,
                "workspace_files": [
                    {
                        "path": f["path"],
                        "bytes": workspace_file_size(f, task_source_dir),
                    }
                    for f in (task.get("workspace_files") or [])
                ],
                "turns": [
                    {
                        "idx": t.get("idx"),
                        "user_message": t.get("user_message"),
                        "attachments": t.get("attachments") or [],
                    }
                    for t in task.get("turns") or []
                ],
            },
            "session": session,
            "turn_logs": turn_logs,
            "messages": messages,
            "tool_usage": tool_usage,
            "artifact_storage": "project_relative_paths",
            "workspace_snapshot_storage": "project_relative_paths_when_changed",
            "artifacts": artifacts,
            "workspace_diff": workspace_diff,
            "redaction": redaction_metadata(),
        }
        write_sanitized_json(out_path, trajectory)
        logger.log(f"TRAJECTORY={out_path}")
        return {
            "path": str(out_path),
            "log_path": str(log_path),
            "artifact_dir": project_relative_path(artifact_dir, project_root),
            "skipped": False,
            "workspace_diff": workspace_diff,
            "tool_usage": tool_usage,
        }
    except Exception as exc:
        captured_traceback = traceback.format_exc()
        diagnostics: Dict[str, Any] = {
            "messages": [],
            "artifacts": {},
            "workspace_diff": {"created": [], "modified": [], "deleted": []},
            "capture_error": "sandbox was not created",
        }
        if sbx is not None:
            try:
                diagnostics = capture_failure_diagnostics(
                    sbx,
                    base=base,
                    session_id=session_id,
                    workdir=workdir,
                    task=task,
                    artifact_dir=artifact_dir,
                    project_root=project_root,
                    baseline_hashes=baseline_hashes,
                    captured_artifacts=artifacts if artifacts_captured else None,
                    captured_workspace_diff=(
                        workspace_diff if artifacts_captured else None
                    ),
                )
            except Exception as capture_exc:
                diagnostics = {
                    "messages": [],
                    "artifacts": {},
                    "workspace_diff": {
                        "created": [],
                        "modified": [],
                        "deleted": [],
                    },
                    "capture_error": f"{type(capture_exc).__name__}: {capture_exc}",
                }

        partial_messages = diagnostics.get("messages") or []
        if current_turn is not None:
            unlogged_messages = [
                item
                for item in partial_messages
                if not message_id(item) or message_id(item) not in logged_message_ids
            ]
            log_turn_details(logger, current_turn, unlogged_messages, partial=True)
        tool_usage = summarize_tool_usage(partial_messages)
        failure = {
            "schema_version": "sandbox_trajectory_failure.v1",
            "run_status": "failed",
            "captured_at": datetime.now().astimezone().isoformat(),
            "stage": stage,
            "current_turn": current_turn,
            "log_path": str(log_path),
            "error": {
                "type": type(exc).__name__,
                "message": str(exc),
                "traceback": captured_traceback,
            },
            "sandbox": {
                "image": os.getenv("EVAL_IMAGE"),
                "sandbox_id": getattr(sbx, "sandbox_id", None) if sbx else None,
                "opencode_version": "1.18.16",
            },
            "model": {"provider_id": "openai", "model_id": model_id},
            "model_transport": (
                {
                    "type": "e2b_control_relay",
                    "upstream_base_url": os.getenv("EVAL_LLM_BASE_URL"),
                    "request_count": model_relay.request_count,
                    "last_error": model_relay.last_error,
                }
                if model_relay is not None
                else {"type": "direct"}
            ),
            "task": {
                "task_id": task_id,
                "schema_version": task.get("schema_version", "sandbox_task.v1"),
                "workspace": workdir,
                "workspace_files": [
                    {
                        "path": f["path"],
                        "bytes": workspace_file_size(f, task_source_dir),
                    }
                    for f in (task.get("workspace_files") or [])
                ],
                "turns": [
                    {
                        "idx": t.get("idx"),
                        "user_message": t.get("user_message"),
                        "attachments": t.get("attachments") or [],
                    }
                    for t in task.get("turns") or []
                ],
            },
            "session": session,
            "completed_turns": turn_logs,
            "partial_messages": partial_messages,
            "tool_usage": tool_usage,
            "artifact_storage": "project_relative_paths",
            "workspace_snapshot_storage": "project_relative_paths_when_changed",
            "artifacts": diagnostics.get("artifacts") or {},
            "workspace_diff": diagnostics.get("workspace_diff") or {
                "created": [],
                "modified": [],
                "deleted": [],
            },
            "diagnostics": {
                key: value
                for key, value in diagnostics.items()
                if key not in {"messages", "artifacts", "workspace_diff"}
            },
            "redaction": redaction_metadata(),
        }
        write_sanitized_json(failure_path, failure)
        logger.log(
            f"RUN_FAILED stage={stage} current_turn={current_turn} "
            f"error={type(exc).__name__}: {exc}"
        )
        logger.block("FAILURE_TRACEBACK", captured_traceback)
        logger.block("PARTIAL_TOOL_USAGE", tool_usage)
        logger.block("PENDING_QUESTIONS", diagnostics.get("pending_questions"))
        logger.block("SESSION_STATUS", diagnostics.get("session_status"))
        logger.block("CHILD_SESSIONS", diagnostics.get("child_sessions"))
        logger.block("OPENCODE_SERVER_LOG", diagnostics.get("opencode_server_log"))
        logger.log(f"FAILURE_JSON={failure_path}")
        raise TaskRunFailed(
            str(exc),
            stage=stage,
            current_turn=current_turn,
            failure_path=failure_path,
            log_path=log_path,
            tool_usage=tool_usage,
            timed_out=isinstance(exc, TurnTimeoutError),
            run_attempt=run_attempt,
        ) from exc
    finally:
        if model_relay is not None:
            model_relay.stop()
            logger.log(
                f"model relay stopped: requests={model_relay.request_count} "
                f"last_error={model_relay.last_error or 'none'}"
            )
        if sbx is not None and keep_sandbox:
            logger.log(f"KEEP_SANDBOX=1，保留 sandbox_id={getattr(sbx, 'sandbox_id', None)}")
        elif sbx is not None:
            try:
                sbx.kill()
                logger.log(f"sandbox killed: {getattr(sbx, 'sandbox_id', None)}")
            except Exception as kill_exc:
                logger.log(f"sandbox kill failed: {type(kill_exc).__name__}: {kill_exc}")


def run_task_with_timeout_retry(
    task: Dict[str, Any],
    *,
    out_dir: Path,
    force: bool,
    initial_turn_wait_s: int,
    keep_sandbox: bool,
) -> tuple[Dict[str, Any], int]:
    """EXIT:124 时结束首次运行并用新的 sandbox 整题重跑一次。"""
    try:
        result = run_one_task(
            task,
            out_dir=out_dir,
            force=force,
            turn_wait_s=initial_turn_wait_s,
            keep_sandbox=keep_sandbox,
            run_attempt=0,
        )
        return result, 1
    except TaskRunFailed as exc:
        if not exc.timed_out:
            raise
        safe_print(
            f"[RETRY] {task.get('task_id')} 首次运行在 turn={exc.current_turn} "
            f"触发 EXIT:124；整题重跑，每轮超时改为 "
            f"{TIMEOUT_RETRY_TURN_WAIT_SECONDS} 秒"
        )
        safe_print(f"        first_failure_json={exc.failure_path}")
        safe_print(f"        first_run_log={exc.log_path}")

    result = run_one_task(
        task,
        out_dir=out_dir,
        force=force,
        turn_wait_s=TIMEOUT_RETRY_TURN_WAIT_SECONDS,
        keep_sandbox=keep_sandbox,
        run_attempt=1,
    )
    return result, 2


def main() -> int:
    ap = argparse.ArgumentParser(description="sandbox_task.v1 → e2b trajectory")
    ap.add_argument(
        "--tasks",
        required=True,
        help="sandbox_task.v1 的 .json 或 .jsonl",
    )
    ap.add_argument("--task-id", action="append", default=[], help="只跑指定 task_id，可重复")
    ap.add_argument("--limit", type=int, default=0, help="最多跑 N 题（0=全部）")
    ap.add_argument("--offset", type=int, default=0, help="跳过前 N 题")
    ap.add_argument(
        "--out",
        default=str(ROOT / "results" / "trajectories"),
        help="trajectory 输出目录",
    )
    ap.add_argument("--force", action="store_true", help="忽略已有产物强制重跑")
    ap.add_argument(
        "--turn-wait",
        type=int,
        default=int(os.getenv("OPENCODE_TURN_WAIT", "300")),
        help="首次运行每一轮 agent 最长等待秒数（默认 300；超时重跑固定为 600）",
    )
    args = ap.parse_args()

    tasks_path = Path(args.tasks).expanduser().resolve()
    if not tasks_path.exists():
        safe_print(f"找不到题库: {tasks_path}")
        return 2

    tasks = load_tasks(tasks_path)
    if args.task_id:
        want = set(args.task_id)
        tasks = [t for t in tasks if t["task_id"] in want]
    tasks = tasks[args.offset :]
    if args.limit > 0:
        tasks = tasks[: args.limit]

    if not tasks:
        safe_print("没有待跑题目")
        return 2

    keep = os.getenv("KEEP_SANDBOX", "0") == "1"
    out_dir = Path(args.out).expanduser().resolve()
    summary = []
    safe_print(f"将跑 {len(tasks)} 题 → {out_dir}")

    for task in tasks:
        try:
            result, attempts = run_task_with_timeout_retry(
                task,
                out_dir=out_dir,
                force=args.force,
                initial_turn_wait_s=args.turn_wait,
                keep_sandbox=keep,
            )
            item = {"task_id": task["task_id"], "ok": True, "attempts": attempts}
            item.update(result)
            summary.append(item)
            if result.get("skipped"):
                safe_print(f"[SKIP] {task['task_id']} path={result.get('path')}")
            else:
                safe_print(
                    f"[OK] {task['task_id']} "
                    f"tools={json.dumps(result.get('tool_usage') or {}, ensure_ascii=False)} "
                    f"log={result.get('log_path')}"
                )
        except TaskRunFailed as e:
            safe_print(
                f"[FAIL] {task.get('task_id')} stage={e.stage} "
                f"turn={e.current_turn} error={e}"
            )
            safe_print(f"       failure_json={e.failure_path}")
            safe_print(f"       run_log={e.log_path}")
            safe_print(
                "       partial_tools="
                + json.dumps(e.tool_usage, ensure_ascii=False, sort_keys=True)
            )
            summary.append(
                {
                    "task_id": task.get("task_id"),
                    "ok": False,
                    "stage": e.stage,
                    "current_turn": e.current_turn,
                    "error_type": type(e.__cause__).__name__ if e.__cause__ else type(e).__name__,
                    "error": str(e),
                    "failure_path": str(e.failure_path),
                    "log_path": str(e.log_path),
                    "tool_usage": e.tool_usage,
                    "attempts": e.run_attempt + 1,
                }
            )
        except Exception as e:
            # 理论上 run_one_task 内部异常都会包装成 TaskRunFailed；这里保留兜底，
            # 防止参数处理或宿主侧意外异常被静默压缩成一句话。
            captured_traceback = traceback.format_exc()
            safe_print(
                f"[FAIL] {task.get('task_id')} unhandled "
                f"{type(e).__name__}: {e}"
            )
            safe_print(captured_traceback)
            summary.append(
                {
                    "task_id": task.get("task_id"),
                    "ok": False,
                    "error_type": type(e).__name__,
                    "error": str(e),
                    "traceback": captured_traceback,
                }
            )

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    summary_path = out_dir / f"batch_summary_{stamp}.json"
    out_dir.mkdir(parents=True, exist_ok=True)
    write_sanitized_json(summary_path, summary)
    n_ok = sum(1 for s in summary if s.get("ok"))
    safe_print(f"\n完成 {n_ok}/{len(summary)}，summary={summary_path}")
    return 0 if n_ok == len(summary) else 1


if __name__ == "__main__":
    raise SystemExit(main())
