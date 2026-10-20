#!/usr/bin/env python3
"""Serve exported leaderboard and optional analysis HTML with fixed routes."""

from __future__ import annotations

import argparse
import gzip
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import re
import sys
from threading import Lock
from urllib.parse import urlsplit


def _content_encoding(value: str | None) -> str | None:
    """Choose an available representation; None means none is acceptable."""
    if not value or not value.strip():
        return "identity"
    qualities = {}
    for entry in value.split(","):
        parts = [part.strip() for part in entry.split(";")]
        coding = parts[0].lower()
        if not coding:
            continue
        quality = 1.0
        for parameter in parts[1:]:
            name, separator, weight = parameter.partition("=")
            if name.strip().lower() == "q":
                weight = weight.strip()
                quality = float(weight) if separator and re.fullmatch(r"(?:0(?:\.\d{0,3})?|1(?:\.0{0,3})?)", weight) else 0.0
        qualities[coding] = max(qualities.get(coding, 0.0), quality)
    compressed = qualities.get("gzip", qualities.get("*", 0.0))
    identity = qualities.get("identity", 0.0 if qualities.get("*") == 0 else 1.0)
    if compressed > 0 and ("identity" not in qualities or compressed >= identity):
        return "gzip"
    if identity > 0:
        return "identity"
    return "gzip" if compressed > 0 else None


def create_server(html_path: Path, host: str, port: int, *, analysis_path: Path | None = None) -> ThreadingHTTPServer:
    report = html_path.expanduser().resolve()
    routes = {route: report for route in ("/", "/index.html", "/leaderboard.html")}
    if analysis_path is not None:
        routes["/report.html"] = analysis_path.expanduser().resolve()
    for selected in set(routes.values()):
        if selected.suffix.lower() not in {".html", ".htm"} or not selected.is_file():
            raise ValueError(f"Expected an existing HTML file: {selected}")
        # Check readability before binding; each request checks for atomic exports.
        with selected.open("rb"):
            pass

    representations = {}
    cache_lock = Lock()

    def report_bytes(selected: Path, encoding: str) -> bytes:
        # Serialize compression so concurrent requests reuse a single immutable file version.
        with cache_lock:
            with selected.open("rb") as stream:
                stat = os.fstat(stream.fileno())
                version = (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
                cached = representations.get(selected)
                if cached is None or cached[0] != version:
                    body = stream.read()
                    cached = (version, body, None)
                if encoding == "gzip" and cached[2] is None:
                    cached = (cached[0], cached[1], gzip.compress(cached[1], compresslevel=6, mtime=0))
                representations[selected] = cached
                return cached[2] if encoding == "gzip" else cached[1]

    class ReportHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            self.serve_report()

        def do_HEAD(self) -> None:  # noqa: N802
            self.serve_report(head_only=True)

        def serve_report(self, *, head_only: bool = False) -> None:
            encoding = "identity"
            try:
                path = urlsplit(self.path).path
            except ValueError:
                path = ""
            if path not in routes:
                status, body, mime = 404, b"Not found\n", "text/plain; charset=utf-8"
            else:
                accepted = self.headers.get_all("Accept-Encoding")
                chosen = _content_encoding(",".join(accepted) if accepted else None)
                if chosen is None:
                    status, body, mime = 406, b"No acceptable content encoding\n", "text/plain; charset=utf-8"
                else:
                    try:
                        body = report_bytes(routes[path], chosen)
                        status, mime, encoding = 200, "text/html; charset=utf-8", chosen
                    except OSError:
                        status, body, mime = 503, b"Report unavailable\n", "text/plain; charset=utf-8"
            self.send_response(status)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Vary", "Accept-Encoding")
            if encoding == "gzip":
                self.send_header("Content-Encoding", "gzip")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            if not head_only:
                self.wfile.write(body)

    return ThreadingHTTPServer((host, port), ReportHandler)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--html", required=True, type=Path, help="exported standalone HTML report")
    parser.add_argument("--report-html", type=Path, help="optional analysis report at /report.html")
    parser.add_argument("--host", default="127.0.0.1", help="listen address; use 0.0.0.0 for cluster ingress")
    parser.add_argument("--port", type=int, default=8766, help="listen port (default: 8766)")
    args = parser.parse_args(argv)
    if not 0 <= args.port <= 65535:
        parser.error("port must be between 0 and 65535")
    try:
        server = create_server(args.html, args.host, args.port, analysis_path=args.report_html)
    except (OSError, ValueError) as exc:
        print(f"Cannot start leaderboard server: {exc}", file=sys.stderr)
        return 2
    port = server.server_address[1]
    print(f"Report: {args.html.expanduser().resolve()}", flush=True)
    print(f"Listening on {args.host}:{port}", flush=True)
    print(f"Local URL: http://127.0.0.1:{port}/", flush=True)
    if args.report_html:
        print(f"Analysis URL: http://127.0.0.1:{port}/report.html", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
