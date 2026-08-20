#!/usr/bin/env python3
"""Serve offline annotation UI over pre-packed annotation_task.jsonl (no live agent runs)."""

from __future__ import annotations

import argparse
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs

ROOT = Path(__file__).resolve().parent
WEB = ROOT / "web"


class Handler(BaseHTTPRequestHandler):
    pack_path: Path = ROOT / "data" / "annotation_tasks" / "latest.public.jsonl"
    results_path: Path = ROOT / "data" / "results" / "annotations.jsonl"
    catalog_path: Path = ROOT / "assertions_v0.json"

    def log_message(self, *args):  # quieter
        pass

    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path in ("/", "/index.html"):
            return self._file(WEB / "index.html", "text/html; charset=utf-8")
        if parsed.path == "/api/pack":
            return self._pack()
        if parsed.path == "/api/catalog":
            return self._json_file(self.catalog_path)
        if parsed.path == "/api/item":
            qs = parse_qs(parsed.query)
            item_id = (qs.get("id") or [""])[0]
            return self._item(item_id)
        return self._send(404, b"not found", "text/plain")

    def do_POST(self):
        if self.path != "/api/result":
            return self._send(404, b"not found", "text/plain")
        length = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(length) if length else b"{}"
        try:
            obj = json.loads(raw.decode("utf-8"))
        except Exception as e:  # noqa: BLE001
            return self._send(400, json.dumps({"ok": False, "error": str(e)}).encode(), "application/json")
        self.results_path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.results_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(obj, ensure_ascii=False) + "\n")
        body = json.dumps({"ok": True, "saved_to": str(self.results_path)}, ensure_ascii=False).encode()
        return self._send(200, body, "application/json")

    def _pack(self):
        items = []
        if self.pack_path.is_file():
            for line in self.pack_path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    items.append(json.loads(line))
        # list view: strip heavy transcript bodies
        listing = []
        for it in items:
            listing.append(
                {
                    "item_id": it.get("item_id"),
                    "mode": it.get("mode"),
                    "outcome_gate_blocked": it.get("outcome_gate_blocked"),
                    "n_systems": len(it.get("systems") or []),
                    "assertions_to_fill": it.get("assertions_to_fill") or [],
                }
            )
        body = json.dumps({"pack": str(self.pack_path), "items": listing}, ensure_ascii=False).encode()
        return self._send(200, body, "application/json")

    def _item(self, item_id: str):
        if not self.pack_path.is_file():
            return self._send(404, b'{"error":"no pack"}', "application/json")
        for line in self.pack_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            obj = json.loads(line)
            if obj.get("item_id") == item_id:
                body = json.dumps(obj, ensure_ascii=False).encode()
                return self._send(200, body, "application/json")
        return self._send(404, b'{"error":"item not found"}', "application/json")

    def _json_file(self, path: Path):
        if not path.is_file():
            return self._send(404, b"{}", "application/json")
        return self._send(200, path.read_bytes(), "application/json")

    def _file(self, path: Path, ctype: str):
        if not path.is_file():
            return self._send(404, b"missing", "text/plain")
        return self._send(200, path.read_bytes(), ctype)

    def _send(self, code: int, body: bytes, ctype: str):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(body)


def main():
    ap = argparse.ArgumentParser(description="Offline trajectory annotation server")
    ap.add_argument("--pack", required=True, help="annotation_task.public.jsonl")
    ap.add_argument("--results", default=str(ROOT / "data" / "results" / "annotations.jsonl"))
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8765)
    args = ap.parse_args()

    Handler.pack_path = Path(args.pack)
    Handler.results_path = Path(args.results)
    srv = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"Offline annotation UI: http://{args.host}:{args.port}")
    print(f"  pack={Handler.pack_path}")
    print(f"  results={Handler.results_path}")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped")
        srv.server_close()


if __name__ == "__main__":
    main()
