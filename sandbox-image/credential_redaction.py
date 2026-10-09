"""Shared host/sandbox secrets-v1 redaction; no sandbox or network imports."""
from __future__ import annotations
import os
import re
from typing import Any, Dict, List

REDACTION_POLICY = "secrets-v1"
REDACTION_REPLACEMENT = "[REDACTED]"
REDACTION_FAILURE_REPLACEMENT = "[REDACTION_FAILED]"
MIN_RUNTIME_SECRET_LENGTH = 8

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
    """确认安全文本里没有已知运行时凭据，不对序列化 JSON 再次做模式脱敏。"""
    text = value if isinstance(value, str) else str(value)
    for secret in runtime_secret_values():
        if secret in text:
            raise RedactionError("known runtime secret remains after redaction")


