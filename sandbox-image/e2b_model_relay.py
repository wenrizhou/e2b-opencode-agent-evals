#!/usr/bin/env python3
"""Host-side bridge from an E2B filesystem queue to an OpenAI-compatible API."""

from __future__ import annotations

import base64
import copy
import hashlib
import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, Mapping

from opencode_runtime_config import configured_extra_body, normalize_extra_body, selected_model_id
from lfm_tool_adapter import adapt_response, configured_profile, metadata, normalize_profile
from credential_redaction import sanitize


DEFAULT_SPOOL_DIR = "/tmp/e2b-model-relay"
SANDBOX_SERVER_PATH = "/tmp/sandbox_model_relay_server.py"
SANDBOX_PID_PATH = "/tmp/e2b-model-relay.pid"
SANDBOX_LOG_PATH = "/tmp/e2b-model-relay.log"


class RequestParameterError(ValueError):
    """An inference request must not cross the configured model boundary."""


def relay_enabled(environ: Mapping[str, str] | None = None) -> bool:
    values = os.environ if environ is None else environ
    return values.get("E2B_MODEL_RELAY", "0").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def require_request_params(environ: Mapping[str, str] | None = None) -> bool:
    values = os.environ if environ is None else environ
    value = values.get("EVAL_LLM_REQUIRE_REQUEST_PARAMS", "0").strip().lower()
    if value not in {"0", "1", "false", "true"}:
        raise ValueError("EVAL_LLM_REQUIRE_REQUEST_PARAMS must be a boolean flag")
    return value in {"1", "true"}


def response_evidence(body: bytes, content_type: str) -> dict[str, Any]:
    """Summarize observable reasoning without retaining model text or credentials."""
    evidence: dict[str, Any] = {"usage": [], "reasoning_fields": {},
                                "finish_reasons": [], "sse_done": False,
                                "parse_errors": 0, "content_think_tag": False}
    text = body.decode("utf-8", errors="replace")
    events = []
    if "text/event-stream" in content_type:
        for line in text.splitlines():
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                evidence["sse_done"] = True
                continue
            try:
                events.append(json.loads(data))
            except ValueError:
                evidence["parse_errors"] += 1
    else:
        try:
            events.append(json.loads(text))
        except ValueError:
            evidence["parse_errors"] += 1
    content_tail = ""
    for event in events:
        if not isinstance(event, dict):
            evidence["parse_errors"] += 1
            continue
        if isinstance(event.get("usage"), dict):
            # Keep token counts only; arbitrary upstream extension fields may contain text.
            usage = event["usage"]
            evidence["usage"].append({key: usage[key] for key in (
                "prompt_tokens", "completion_tokens", "total_tokens", "reasoning_tokens",
            ) if type(usage.get(key)) in (int, float)})
            details = usage.get("completion_tokens_details")
            if isinstance(details, dict) and type(details.get("reasoning_tokens")) is int:
                evidence["usage"][-1]["completion_tokens_details"] = {
                    "reasoning_tokens": details["reasoning_tokens"]}
        for choice in event.get("choices") or []:
            if not isinstance(choice, dict):
                continue
            if isinstance(choice.get("finish_reason"), str):
                evidence["finish_reasons"].append(choice["finish_reason"])
            delta = choice.get("delta") or choice.get("message") or {}
            if not isinstance(delta, dict):
                continue
            for name in ("reasoning_content", "reasoning", "reasoning_details"):
                value = delta.get(name)
                state = ("missing" if name not in delta else "null" if value is None
                         else "empty" if value in ("", [], {}) else "nonempty")
                counts = evidence["reasoning_fields"].setdefault(name, {})
                counts[state] = counts.get(state, 0) + 1
            content = delta.get("content")
            if isinstance(content, str):
                joined = content_tail + content.lower()
                evidence["content_think_tag"] |= "<think>" in joined or "</think>" in joined
                content_tail = joined[-16:]
    return evidence


def upstream_url(base_url: str, request_path: str) -> str:
    parsed = urllib.parse.urlsplit(request_path)
    path = parsed.path or "/"
    base = base_url.rstrip("/")
    if base.endswith("/v1") and path.startswith("/v1/"):
        path = path[3:]
    url = f"{base}/{path.lstrip('/')}"
    if parsed.query:
        url = f"{url}?{parsed.query}"
    return url


def entry_path(entry: Any) -> str:
    if isinstance(entry, dict):
        return str(entry.get("path") or entry.get("name") or "")
    return str(getattr(entry, "path", None) or getattr(entry, "name", None) or "")


def safe_response_headers(headers: Any) -> dict[str, str]:
    allowed = {"content-type", "cache-control", "x-request-id"}
    return {
        str(name): str(value)
        for name, value in headers.items()
        if str(name).lower() in allowed
    }


class E2BModelRelay:
    def __init__(
        self,
        sandbox: Any,
        upstream_base_url: str,
        upstream_api_key: str,
        *,
        port: int = 18080,
        spool_dir: str = DEFAULT_SPOOL_DIR,
        upstream_timeout: float = 1800,
        poll_interval: float = 0.5,
        log: Callable[[str], None] | None = None,
        extra_body: dict[str, Any] | None = None,
        require_params: bool = False,
        model_id: str | None = None,
        tool_adapter_profile: str = "",
    ) -> None:
        if not upstream_base_url:
            raise ValueError("model relay requires an upstream base URL")
        if not upstream_api_key:
            raise ValueError("model relay requires an upstream API key")
        self.sandbox = sandbox
        self.upstream_base_url = upstream_base_url
        self.upstream_api_key = upstream_api_key
        self.port = port
        self.spool_dir = spool_dir.rstrip("/")
        self.upstream_timeout = upstream_timeout
        self.poll_interval = poll_interval
        self.log = log or (lambda message: print(message, flush=True))
        self.stop_event = threading.Event()
        self.thread: threading.Thread | None = None
        self.processed: set[str] = set()
        self.last_error: str | None = None
        self.request_count = 0
        self.extra_body = normalize_extra_body(extra_body if extra_body is not None else {})
        self.require_params = require_params
        self.model_id = model_id
        self.tool_adapter_profile = normalize_profile(tool_adapter_profile, model_id)
        if require_params and (not self.extra_body or not model_id):
            raise ValueError("strict model relay requires explicit request parameters and model ID")
        self.audit_lock = threading.Lock()
        self.audit_requests: list[dict[str, Any]] = []

    def request_audit(self) -> dict[str, Any]:
        with self.audit_lock:
            entries = copy.deepcopy(self.audit_requests)
        posts = [entry for entry in entries if entry["method"] == "POST"]
        return {"tool_adapter": metadata(self.tool_adapter_profile) if self.tool_adapter_profile else None,
                "strict": self.require_params, "expected_extra_body": copy.deepcopy(self.extra_body),
                "checked_requests": len(posts),
                "forwarded_requests": sum(bool(entry["forwarded"]) for entry in posts),
                "rejected_requests": sum(bool(entry.get("rejected")) for entry in posts),
                "requests": entries}

    def wait_until_idle(self, timeout: float = 30) -> None:
        deadline = time.monotonic() + timeout
        idle_since = None
        while time.monotonic() < deadline:
            with self.audit_lock:
                pending = any(not entry.get("complete") for entry in self.audit_requests)
            queued = any(entry_path(entry).endswith(".request.json")
                         for entry in self.sandbox.files.list(self.spool_dir, depth=1))
            if not pending and not queued:
                idle_since = idle_since or time.monotonic()
                if time.monotonic() - idle_since >= max(1, self.poll_interval * 2):
                    return
            else:
                idle_since = None
            self.stop_event.wait(0.1)
        raise RuntimeError("model relay still has an unfinished inference request")

    def update_audit(self, event: dict[str, Any], **values: Any) -> None:
        with self.audit_lock:
            event.update(values)

    @property
    def local_base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}/v1"

    def client_envs(self, original: Mapping[str, str]) -> dict[str, str]:
        values = dict(original)
        values["EVAL_LLM_BASE_URL"] = self.local_base_url
        values["EVAL_LLM_API_KEY"] = "e2b-local-relay"
        values["OPENAI_API_KEY"] = "e2b-local-relay"
        return values

    def start(self) -> "E2BModelRelay":
        server_source = Path(__file__).with_name(
            "sandbox_model_relay_server.py"
        ).read_text(encoding="utf-8")
        self.sandbox.commands.run(
            f"rm -rf {self.spool_dir}; mkdir -p {self.spool_dir}; "
            f"chmod 777 {self.spool_dir}; "
            f"if test -f {SANDBOX_PID_PATH}; then "
            f"kill $(cat {SANDBOX_PID_PATH}) 2>/dev/null || true; fi",
            user="root",
            timeout=20,
        )
        self.sandbox.files.write(SANDBOX_SERVER_PATH, server_source)
        request_timeout = max(self.upstream_timeout + 120, 300)
        self.sandbox.commands.run(
            f"nohup python3 {SANDBOX_SERVER_PATH} "
            f"--host 127.0.0.1 --port {self.port} "
            f"--spool {self.spool_dir} --request-timeout {request_timeout} "
            f"> {SANDBOX_LOG_PATH} 2>&1 & echo $! > {SANDBOX_PID_PATH}",
            user="root",
            background=True,
            timeout=0,
        )
        self.wait_until_ready()
        self.thread = threading.Thread(
            target=self.run_loop,
            name="e2b-model-relay",
            daemon=True,
        )
        self.thread.start()
        self.log(
            f"model relay started: sandbox={self.local_base_url} "
            f"upstream={self.upstream_base_url}"
        )
        return self

    def wait_until_ready(self) -> None:
        deadline = time.monotonic() + 30
        last_output = ""
        while time.monotonic() < deadline:
            result = self.sandbox.commands.run(
                f"curl -sS --connect-timeout 1 --max-time 2 "
                f"http://127.0.0.1:{self.port}/health || true",
                user="root",
                timeout=5,
            )
            last_output = result.stdout or ""
            if '"status":"ok"' in last_output:
                return
            time.sleep(0.5)
        try:
            log_tail = self.sandbox.files.read(SANDBOX_LOG_PATH)
        except Exception:  # noqa: BLE001
            log_tail = ""
        raise RuntimeError(
            f"sandbox model relay did not become ready: {last_output} {log_tail[-1000:]}"
        )

    def stop(self) -> None:
        self.stop_event.set()
        if self.thread is not None:
            self.thread.join(timeout=10)
        try:
            self.sandbox.commands.run(
                f"if test -f {SANDBOX_PID_PATH}; then "
                f"kill $(cat {SANDBOX_PID_PATH}) 2>/dev/null || true; fi",
                user="root",
                timeout=10,
            )
        except Exception:  # noqa: BLE001
            pass

    def run_loop(self) -> None:
        consecutive_errors = 0
        while not self.stop_event.is_set():
            try:
                entries = self.sandbox.files.list(self.spool_dir, depth=1)
                request_paths = sorted(
                    path
                    for path in (entry_path(entry) for entry in entries)
                    if path.endswith(".request.json")
                )
                for request_path in request_paths:
                    if not request_path.startswith("/"):
                        request_path = f"{self.spool_dir}/{request_path}"
                    request_id = Path(request_path).name.removesuffix(".request.json")
                    if request_id in self.processed:
                        continue
                    self.process_request(request_id, request_path)
                    self.processed.add(request_id)
                consecutive_errors = 0
            except Exception as exc:  # noqa: BLE001
                consecutive_errors += 1
                self.last_error = f"{type(exc).__name__}: {exc}"
                if consecutive_errors in {1, 5, 10}:
                    self.log(f"model relay queue error #{consecutive_errors}: {self.last_error}")
            self.stop_event.wait(self.poll_interval)

    def process_request(self, request_id: str, request_path: str) -> None:
        try:
            raw_request = self.sandbox.files.read(request_path)
            envelope = json.loads(raw_request)
            response = self.forward(envelope)
        except Exception as exc:  # noqa: BLE001
            self.last_error = f"{type(exc).__name__}: {exc}"
            body = json.dumps(
                {
                    "error": {
                        "type": "e2b_model_relay",
                        "message": "host relay failed",
                    }
                }
            ).encode("utf-8")
            response = {
                "status": 400 if isinstance(exc, RequestParameterError) else 502,
                "headers": {"Content-Type": "application/json"},
                "body_base64": base64.b64encode(body).decode("ascii"),
            }
            self.log(f"model relay request {request_id} failed: {self.last_error}")
        response["schema_version"] = "e2b_model_relay.response.v1"
        response["request_id"] = request_id
        temporary_response_path = f"{self.spool_dir}/{request_id}.response.tmp"
        final_response_path = f"{self.spool_dir}/{request_id}.response.json"
        self.sandbox.files.write(
            temporary_response_path,
            json.dumps(response, ensure_ascii=False, separators=(",", ":")),
        )
        self.sandbox.commands.run(
            f"mv {temporary_response_path} {final_response_path}",
            user="root",
            timeout=10,
        )
        self.request_count += 1

    def forward(self, envelope: dict[str, Any]) -> dict[str, Any]:
        method = str(envelope.get("method") or "POST").upper()
        if method not in {"GET", "POST"}:
            raise ValueError(f"unsupported relay method: {method}")
        request_path = str(envelope.get("path") or "/")
        url = upstream_url(self.upstream_base_url, request_path)
        body = base64.b64decode(envelope.get("body_base64") or "")
        event: dict[str, Any] = {"sequence": 0, "method": method,
                                 "path": urllib.parse.urlsplit(request_path).path,
                                 "incoming_sha256": hashlib.sha256(body).hexdigest(),
                                 "incoming_bytes": len(body), "parameter_match": None,
                                 "forwarded": False, "rejected": False, "complete": False}
        with self.audit_lock:
            event["sequence"] = len(self.audit_requests) + 1
            self.audit_requests.append(event)
        payload = None
        if method == "POST":
            try:
                payload = json.loads(body)
                expected_template = self.extra_body.get("chat_template_kwargs", {})
                expected_effort = self.extra_body.get("reasoning_effort")
                actual = payload.get("chat_template_kwargs") if isinstance(payload, dict) else None
                matched = True if self.extra_body else None
                if expected_template:
                    matched = matched and isinstance(actual, dict) and all(
                        type(actual.get(key)) is type(value) and actual.get(key) == value
                        for key, value in expected_template.items())
                if expected_effort is not None:
                    actual_effort = payload.get("reasoning_effort") if isinstance(payload, dict) else None
                    matched = matched and (
                        isinstance(actual_effort, str) and actual_effort == expected_effort
                    )

                observed_extra_body: dict[str, Any] = {}
                if isinstance(actual, dict) and type(actual.get("enable_thinking")) is bool:
                    observed_extra_body["chat_template_kwargs"] = {
                        "enable_thinking": actual["enable_thinking"]
                    }
                if (
                    isinstance(payload, dict)
                    and isinstance(payload.get("reasoning_effort"), str)
                ):
                    observed_extra_body["reasoning_effort"] = payload["reasoning_effort"]
                if observed_extra_body:
                    self.update_audit(event, observed_extra_body=observed_extra_body)
                if isinstance(payload, dict) and isinstance(payload.get("model"), str):
                    messages = payload.get("messages") or []
                    self.update_audit(event, model=payload["model"],
                        user_messages=sum(isinstance(m, dict) and m.get("role") == "user" for m in messages),
                        tool_results=sum(isinstance(m, dict) and m.get("role") == "tool" for m in messages),
                        assistant_tool_calls=sum(isinstance(m, dict) and bool(m.get("tool_calls")) for m in messages),
                        tool_definitions=len(payload.get("tools") or []))
                self.update_audit(event, parameter_match=matched)
            except (ValueError, TypeError):
                self.update_audit(event, parameter_match=False)
            if self.require_params and (
                event["path"] not in {"/v1/chat/completions", "/chat/completions"}
                or event["parameter_match"] is not True
                or event.get("model") != self.model_id
            ):
                self.update_audit(event, rejected=True, status=400, complete=True)
                raise RequestParameterError("model request parameters or endpoint do not match the experiment")
        elif self.require_params and event["path"] not in {"/v1/models", "/models"}:
            self.update_audit(event, rejected=True, status=400, complete=True)
            raise RequestParameterError("unsupported endpoint in strict model relay")
        if self.tool_adapter_profile and method == "POST" and (
            event["path"] not in {"/v1/chat/completions", "/chat/completions"}
            or not isinstance(payload, dict) or payload.get("model") != self.model_id
        ):
            self.update_audit(event, rejected=True, status=400, complete=True)
            raise RequestParameterError("LFM adapter request must match the configured model and chat endpoint")
        headers = {
            "Authorization": f"Bearer {self.upstream_api_key}",
            "Content-Type": "application/json",
        }
        incoming_headers = envelope.get("headers") or {}
        # Anthropic Messages 用 x-api-key；凭据仍由宿主替换，绝不转发占位 key。
        if os.getenv('EVAL_LLM_PROTOCOL', 'openai') == 'anthropic':
            headers['x-api-key'] = self.upstream_api_key
            headers['anthropic-version'] = '2023-06-01'
            for name, value in incoming_headers.items():
                if name.lower() == 'anthropic-version':
                    headers['anthropic-version'] = str(value)
        if incoming_headers.get("Accept"):
            headers["Accept"] = str(incoming_headers["Accept"])
        request = urllib.request.Request(
            url,
            data=body if method == "POST" else None,
            headers=headers,
            method=method,
        )
        # Validate the body first, then forward the original bytes without injecting fields.
        self.update_audit(event, forwarded_sha256=hashlib.sha256(body).hexdigest(),
                          forwarded_bytes=len(body), forwarded=True)
        # beijing-router must bypass the Cybertron whitelist proxy.
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(request, timeout=self.upstream_timeout) as upstream:
                response_body = upstream.read()
                status = upstream.status
                response_headers = safe_response_headers(upstream.headers)
        except urllib.error.HTTPError as exc:
            response_body = exc.read()
            status = exc.code
            response_headers = safe_response_headers(exc.headers)
        except Exception as exc:
            self.update_audit(event, transport_error=type(exc).__name__, complete=True)
            raise
        response_summary = None
        if method == "POST":
            content_type = next((value for key, value in response_headers.items()
                                 if key.lower() == "content-type"), "")
            try:
                response_summary = response_evidence(response_body, content_type)
            except Exception as exc:
                response_summary = {"parse_errors": 1, "evidence_error": type(exc).__name__, "usage": []}
        if self.tool_adapter_profile and method == "POST" and 200 <= status < 300:
            response_body, adapter_audit = adapt_response(
                response_body, content_type, payload,
                seed=str(envelope.get("request_id") or event["sequence"]),
            )
            # The returned response is untouched by redaction; only persisted audit
            # copies are sanitized, like all other trajectory/log material.
            self.update_audit(event, tool_adapter=sanitize(adapter_audit))
        self.update_audit(event, status=status, response=response_summary, complete=True)
        return {
            "status": status,
            "headers": response_headers,
            "body_base64": base64.b64encode(response_body).decode("ascii"),
        }


def start_model_relay_from_env(
    sandbox: Any,
    *,
    log: Callable[[str], None] | None = None,
) -> E2BModelRelay:
    return E2BModelRelay(
        sandbox,
        os.environ.get("EVAL_LLM_BASE_URL", ""),
        os.environ.get("EVAL_LLM_API_KEY", ""),
        port=int(os.environ.get("E2B_MODEL_RELAY_PORT", "18080")),
        upstream_timeout=float(
            os.environ.get("E2B_MODEL_RELAY_UPSTREAM_TIMEOUT", "1800")
        ),
        poll_interval=float(os.environ.get("E2B_MODEL_RELAY_POLL_INTERVAL", "0.5")),
        log=log,
        extra_body=configured_extra_body(),
        require_params=require_request_params(),
        model_id=selected_model_id(),
        tool_adapter_profile=configured_profile(),
    ).start()
