#!/usr/bin/env python3
"""Batch extraction of concrete loser reasons from existing judge explanations."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import random
import re
import time
import unicodedata
import urllib.error
import urllib.request

from build_leaderboard import load_config

ROOT = Path(__file__).resolve().parents[1]
ARENA = ROOT / "arena"
PROMPT_PATH = ARENA / "prompts/reason_discovery_v1.md"


def dumps(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def make_batches(rows: list[dict], batch_size: int) -> list[list[dict]]:
    if batch_size < 1:
        raise ValueError("batch_size must be positive")
    return [rows[i:i + batch_size] for i in range(0, len(rows), batch_size)]


def _prompt(batch_id: str, rows: list[dict]) -> str:
    payload = [{"uid": row["uid"], "loser_model": row.get("loser_model"),
                "reason": row["reason"]} for row in rows]
    return PROMPT_PATH.read_text(encoding="utf-8") + "\n\n本批次 batch_id: " + batch_id + "\n输入数据:\n" + dumps(payload) + "\n"


def write_batch_files(rows: list[dict], out: Path, batch_size: int = 20) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    batches = make_batches(rows, batch_size)
    entries = []
    for index, batch in enumerate(batches, 1):
        batch_id = f"batch_{index:04d}"
        input_path = out / f"{batch_id}.input.json"
        prompt_path = out / f"{batch_id}.prompt.txt"
        input_path.write_text(json.dumps(batch, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        prompt_path.write_text(_prompt(batch_id, batch), encoding="utf-8")
        entries.append({"batch_id": batch_id, "count": len(batch),
                        "input": input_path.name, "prompt": prompt_path.name,
                        "input_sha256": file_sha256(input_path),
                        "prompt_sha256": file_sha256(prompt_path),
                        "result": f"{batch_id}.result.json"})
    manifest = {
        "schema_version": "reason_discovery_batches.v1",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "source_row_count": len(rows), "batch_size": batch_size,
        "batch_count": len(entries), "prompt": str(PROMPT_PATH.resolve()),
        "prompt_sha256": file_sha256(PROMPT_PATH), "batches": entries,
    }
    (out / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return manifest


def _parse_content(content: str) -> dict:
    cleaned = re.sub(r"^\s*```(?:json)?\s*|\s*```\s*$", "", content or "", flags=re.I).strip()
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        start, end = cleaned.find("{"), cleaned.rfind("}")
        if start < 0 or end <= start:
            raise ValueError("judge response is not JSON")
        try:
            return json.loads(cleaned[start:end + 1])
        except json.JSONDecodeError as exc:
            raise ValueError("judge response JSON is invalid") from exc


def _canonical_with_map(text: str) -> tuple[str, list[int]]:
    chars, mapping = [], []
    for index, char in enumerate(text):
        normalized = unicodedata.normalize("NFKC", char)
        normalized = normalized.translate(str.maketrans({"“": '"', "”": '"', "‘": "'", "’": "'"}))
        for item in normalized:
            if item.isspace():
                continue
            chars.append(item)
            mapping.append(index)
    return "".join(chars), mapping


def _recover_quote(source: str, quote: str) -> str | None:
    if quote in source:
        return quote
    source_key, source_map = _canonical_with_map(source)
    quote_key, _ = _canonical_with_map(quote)
    if not quote_key:
        return None
    start = source_key.find(quote_key)
    if start < 0:
        return None
    end = start + len(quote_key) - 1
    return source[source_map[start]:source_map[end] + 1]


def validate_result(answer: dict, batch: list[dict]) -> dict:
    if not isinstance(answer, dict) or not isinstance(answer.get("items"), list):
        raise ValueError("result must contain items")
    source = {row["uid"]: row for row in batch}
    seen = set()
    checked = []
    for item in answer["items"]:
        if not isinstance(item, dict) or item.get("uid") not in source:
            raise ValueError("unknown or missing uid")
        uid = item["uid"]
        if uid in seen or not isinstance(item.get("reasons"), list):
            raise ValueError("duplicate uid or invalid reasons")
        seen.add(uid)
        reasons, labels = [], set()
        for reason in item["reasons"]:
            if not isinstance(reason, dict):
                raise ValueError("invalid reason item")
            label, quote = reason.get("label"), reason.get("quote")
            if not isinstance(label, str) or not label.strip() or not isinstance(quote, str) or not quote:
                raise ValueError("reason requires label and quote")
            recovered_quote = _recover_quote(str(source[uid].get("reason", "")), quote)
            if recovered_quote is None:
                raise ValueError("quote is not verbatim evidence")
            if label in labels:
                raise ValueError("duplicate label in one record")
            labels.add(label)
            reasons.append({"label": label.strip(), "quote": recovered_quote})
        checked.append({"uid": uid, "reasons": reasons})
    if seen != set(source):
        raise ValueError("judge did not return every batch uid exactly once")
    return {"items": checked}


def _load_env_file(path: Path) -> None:
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            if key.strip() and key.strip() not in os.environ:
                os.environ[key.strip()] = value.strip().strip('"').strip("'")


def call_judge(prompt: str, cfg: dict, base_url: str, api_key: str) -> dict:
    body = json.dumps({"model": cfg["model"], "messages": [{"role": "user", "content": prompt}], "temperature": 0}).encode()
    last = None
    for attempt in range(int(cfg.get("max_retries", 1)) + 1):
        request = urllib.request.Request(base_url.rstrip("/") + "/chat/completions", data=body,
                                         headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"})
        try:
            with urllib.request.urlopen(request, timeout=float(cfg.get("timeout", 300))) as response:
                payload = json.loads(response.read().decode("utf-8"))
            content = ((payload.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
            if not content.strip():
                raise ValueError("empty judge response")
            return {"content": content, "usage": payload.get("usage")}
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError, ValueError) as exc:
            last = exc
            if attempt < int(cfg.get("max_retries", 1)):
                time.sleep(min(2 ** attempt, 30) + random.random())
    raise RuntimeError(f"judge call failed: {type(last).__name__}")


def run_batches(out: Path, config_path: Path, limit: int | None = None, workers: int = 1) -> tuple[int, int]:
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    cfg = load_config(config_path)
    _load_env_file(ARENA / ".env")
    judge_cfg = cfg["judge"]
    base_url = os.environ.get(judge_cfg["base_url_env"], "").strip()
    api_key = os.environ.get(judge_cfg["api_key_env"], "").strip()
    if not base_url or not api_key:
        raise ValueError("judge credentials are missing")
    if workers < 1:
        raise ValueError("workers must be positive")
    todo = []
    for entry in manifest["batches"]:
        result_path = out / entry["result"]
        if result_path.exists():
            try:
                old = json.loads(result_path.read_text(encoding="utf-8"))
                if old.get("status") == "ok" and old.get("prompt_sha256") == entry["prompt_sha256"]:
                    continue
            except (OSError, json.JSONDecodeError):
                pass
        todo.append(entry)
    if limit is not None:
        todo = todo[:limit]

    def process(entry):
        result_path = out / entry["result"]
        batch = json.loads((out / entry["input"]).read_text(encoding="utf-8"))
        prompt = (out / entry["prompt"]).read_text(encoding="utf-8")
        record = {"schema_version": "reason_discovery_result.v1", "batch_id": entry["batch_id"],
                  "prompt_sha256": entry["prompt_sha256"], "created_at": datetime.now(timezone.utc).isoformat()}
        try:
            response = call_judge(prompt, judge_cfg, base_url, api_key)
            record.update(status="ok", result=validate_result(_parse_content(response["content"]), batch),
                          usage=response.get("usage"))
        except Exception as exc:
            # Keep only a short local validation class/detail; never persist the
            # raw model response, URL, headers, or credential-bearing exception.
            detail = str(exc).replace("\n", " ")[:240]
            record.update(status="error", error_type=type(exc).__name__, error_detail=detail)
        result_path.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return entry["batch_id"], record["status"]

    failed = 0
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(process, entry) for entry in todo]
        for future in as_completed(futures):
            batch_id, status = future.result()
            if status != "ok":
                failed += 1
            print(f"{batch_id} {status}", flush=True)
    return len(todo), failed


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--batch-size", type=int, default=20)
    parser.add_argument("--prepare-only", action="store_true")
    parser.add_argument("--run", action="store_true")
    parser.add_argument("--config", type=Path, default=ARENA / "config.json")
    parser.add_argument("--limit", type=int)
    parser.add_argument("--workers", type=int, default=1)
    args = parser.parse_args(argv)
    if args.run and args.prepare_only:
        raise SystemExit("--run and --prepare-only are mutually exclusive")
    rows = [json.loads(line) for line in args.input.read_text(encoding="utf-8").splitlines() if line.strip()]
    write_batch_files(rows, args.out_dir, args.batch_size)
    if args.run:
        pending, failed = run_batches(args.out_dir, args.config, args.limit, args.workers)
        print(json.dumps({"submitted": pending, "failed": failed}, ensure_ascii=False))
        return 3 if failed else 0
    print(json.dumps({"prepared": True, "batches": len(make_batches(rows, args.batch_size)),
                      "out_dir": str(args.out_dir.resolve())}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
