#!/usr/bin/env python3
"""Sandbox-local HTTP endpoint backed by an E2B filesystem request queue."""

from __future__ import annotations

import argparse
import base64
import json
import os
import tempfile
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any


DEFAULT_SPOOL_DIR = "/tmp/e2b-model-relay"
MAX_REQUEST_BYTES = 32 * 1024 * 1024


def atomic_write_json(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=False, separators=(",", ":"))
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, 0o644)
        os.replace(temporary, path)
    except Exception:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
        raise


class RelayRequestHandler(BaseHTTPRequestHandler):
    server_version = "E2BModelRelay/1"
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:
        print(f"[{self.log_date_time_string()}] {format % args}", flush=True)

    @property
    def spool_dir(self) -> Path:
        return self.server.spool_dir

    @property
    def request_timeout(self) -> float:
        return self.server.request_timeout

    def send_payload(
        self,
        status: int,
        body: bytes,
        headers: dict[str, str] | None = None,
    ) -> None:
        self.send_response(status)
        outgoing = headers or {}
        lower_names = {name.lower() for name in outgoing}
        for name, value in outgoing.items():
            if name.lower() not in {
                "connection",
                "content-length",
                "content-encoding",
                "transfer-encoding",
            }:
                self.send_header(name, value)
        if "content-type" not in lower_names:
            self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        if body:
            self.wfile.write(body)

    def send_json_error(self, status: int, message: str) -> None:
        body = json.dumps(
            {"error": {"type": "e2b_model_relay", "message": message}},
            ensure_ascii=False,
        ).encode("utf-8")
        self.send_payload(status, body)

    def do_GET(self) -> None:  # noqa: N802
        if self.path.rstrip("/") in {"", "/health"}:
            self.send_payload(200, b'{"status":"ok"}')
            return
        self.exchange(b"")

    def do_POST(self) -> None:  # noqa: N802
        raw_length = self.headers.get("Content-Length", "0")
        try:
            length = int(raw_length)
        except ValueError:
            self.send_json_error(400, "invalid Content-Length")
            return
        if length < 0 or length > MAX_REQUEST_BYTES:
            self.send_json_error(413, "request body is too large")
            return
        self.exchange(self.rfile.read(length))

    def exchange(self, body: bytes) -> None:
        request_id = uuid.uuid4().hex
        request_path = self.spool_dir / f"{request_id}.request.json"
        response_path = self.spool_dir / f"{request_id}.response.json"
        envelope = {
            "schema_version": "e2b_model_relay.request.v1",
            "request_id": request_id,
            "method": self.command,
            "path": self.path,
            "headers": {
                name: value
                for name, value in self.headers.items()
                if name.lower() in {"accept", "content-type"}
            },
            "body_base64": base64.b64encode(body).decode("ascii"),
            "created_at": time.time(),
        }
        try:
            atomic_write_json(request_path, envelope)
            deadline = time.monotonic() + self.request_timeout
            while time.monotonic() < deadline:
                if response_path.is_file():
                    response = json.loads(response_path.read_text(encoding="utf-8"))
                    response_body = base64.b64decode(response.get("body_base64", ""))
                    self.send_payload(
                        int(response.get("status", 502)),
                        response_body,
                        response.get("headers") or {},
                    )
                    return
                time.sleep(0.2)
            self.send_json_error(504, "host relay timed out")
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as exc:  # noqa: BLE001
            self.send_json_error(502, f"relay exchange failed: {type(exc).__name__}")
        finally:
            for path in (request_path, response_path):
                try:
                    path.unlink()
                except FileNotFoundError:
                    pass


class RelayHTTPServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(
        self,
        address: tuple[str, int],
        spool_dir: str | Path,
        request_timeout: float,
    ) -> None:
        self.spool_dir = Path(spool_dir)
        self.spool_dir.mkdir(parents=True, exist_ok=True)
        self.request_timeout = request_timeout
        super().__init__(address, RelayRequestHandler)


def main() -> int:
    parser = argparse.ArgumentParser(description="Sandbox side of the E2B model relay")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=18080)
    parser.add_argument("--spool", default=DEFAULT_SPOOL_DIR)
    parser.add_argument("--request-timeout", type=float, default=3600)
    args = parser.parse_args()

    server = RelayHTTPServer(
        (args.host, args.port),
        args.spool,
        args.request_timeout,
    )
    print(
        f"sandbox model relay listening on http://{args.host}:{args.port} "
        f"spool={args.spool}",
        flush=True,
    )
    try:
        server.serve_forever(poll_interval=0.2)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
