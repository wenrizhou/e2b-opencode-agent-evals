#!/usr/bin/env python3
"""Host-side bridge from an E2B filesystem queue to an OpenAI-compatible API."""

from __future__ import annotations

import base64
import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, Mapping


DEFAULT_SPOOL_DIR = "/tmp/e2b-model-relay"
SANDBOX_SERVER_PATH = "/tmp/sandbox_model_relay_server.py"
SANDBOX_PID_PATH = "/tmp/e2b-model-relay.pid"
SANDBOX_LOG_PATH = "/tmp/e2b-model-relay.log"


def relay_enabled(environ: Mapping[str, str] | None = None) -> bool:
    values = os.environ if environ is None else environ
    return values.get("E2B_MODEL_RELAY", "0").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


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
                "status": 502,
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
        url = upstream_url(self.upstream_base_url, str(envelope.get("path") or "/"))
        body = base64.b64decode(envelope.get("body_base64") or "")
        headers = {
            "Authorization": f"Bearer {self.upstream_api_key}",
            "Content-Type": "application/json",
        }
        incoming_headers = envelope.get("headers") or {}
        if incoming_headers.get("Accept"):
            headers["Accept"] = str(incoming_headers["Accept"])
        request = urllib.request.Request(
            url,
            data=body if method == "POST" else None,
            headers=headers,
            method=method,
        )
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
    ).start()
