#!/usr/bin/env python3
"""Build a machine-readable report for generated trajectory attempts.

The generator has two retry layers:

* ``gen_trajectories.py`` creates one ``attempts/<model>/<task>/<id>``
  directory for each coordinator job.
* ``run_task_eval.py`` can write an initial ``*.failure.json`` and then a
  ``__retry1.trajectory.json`` in the same directory when the initial failure
  was a timeout.

This script reads both layers without touching the input runs.  It writes a
compact JSON report and three CSV files: one row per task, one row per failed
run, and one row per recorded turn.

Example:

    python3 arena/analyze_generation_runs.py \
      --generation-root 'Qwen3.6-35B-A3B=/path/to/run/trajectories/.generation' \
      --generation-root 'Gemma-4-26B-A4B-it=/path/to/run/trajectories/.generation' \
      --out arena/out/generation_analysis

``--generation-root`` may also point at the ``trajectories`` directory; the
``.generation`` child is selected automatically.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


SCHEMA_VERSION = "generation_analysis.v1"
RETRY_SUFFIX = re.compile(r"__retry(?P<index>\d+)(?=\.(?:trajectory|failure)\.json$)")
TURN_NUMBER = re.compile(r"\bturn\s*\d+\b", re.IGNORECASE)
EXIT_CODE = re.compile(r"\bEXIT:\s*\d+\b", re.IGNORECASE)
UUID = re.compile(r"\b[0-9a-f]{8}-[0-9a-f-]{27,}\b", re.IGNORECASE)
LONG_NUMBER = re.compile(r"\b\d{4,}\b")
ABSOLUTE_PATH = re.compile(r"(?<![A-Za-z0-9_.-])/(?:[^\s'\"),;]+)")
WHITESPACE = re.compile(r"\s+")


@dataclass(frozen=True)
class RunSpec:
    model: str
    generation_root: Path


def read_json(path: Path, warnings: list[str]) -> Any | None:
    try:
        with path.open("r", encoding="utf-8") as stream:
            return json.load(stream)
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        warnings.append(f"cannot read JSON {path}: {type(exc).__name__}: {exc}")
        return None


def write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(
        json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, path)


def safe_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def safe_float(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def normalized_attempt_ref(value: Any) -> str | None:
    if not isinstance(value, str) or not value:
        return None
    path = Path(value)
    parts = path.parts
    if parts and parts[0] == ".generation":
        path = Path(*parts[1:])
    return path.as_posix()


def parse_root_spec(value: str) -> tuple[str, Path]:
    model, separator, raw_path = value.partition("=")
    if not separator or not model.strip() or not raw_path.strip():
        raise ValueError("--generation-root must use MODEL=PATH")
    return model.strip(), Path(raw_path).expanduser().resolve()


def load_root_specs(values: list[str], roots_file: Path | None) -> list[RunSpec]:
    pairs: list[tuple[str, Path]] = [parse_root_spec(value) for value in values]
    if roots_file is not None:
        document = json.loads(roots_file.read_text(encoding="utf-8"))
        if isinstance(document, dict) and isinstance(document.get("runs"), list):
            document = document["runs"]
        elif isinstance(document, dict) and isinstance(document.get("inputs"), list):
            document = document["inputs"]
        if isinstance(document, dict):
            document = [{"model": model, "generation_root": path}
                        for model, path in document.items()]
        if not isinstance(document, list):
            raise ValueError("roots file must contain a list or a model-to-path object")
        for item in document:
            if not isinstance(item, dict):
                raise ValueError("each roots file entry must be an object")
            model = item.get("model")
            path = item.get("generation_root", item.get("path"))
            if not isinstance(model, str) or not isinstance(path, str):
                raise ValueError("roots file entries require model and generation_root")
            pairs.append((model.strip(), Path(path).expanduser().resolve()))

    if not pairs:
        raise ValueError("provide at least one --generation-root or --roots-file")

    specs: list[RunSpec] = []
    seen: set[str] = set()
    for model, path in pairs:
        if not model or model in seen:
            raise ValueError(f"duplicate or empty model label: {model!r}")
        if path.name != ".generation" and (path / ".generation").is_dir():
            path = path / ".generation"
        if not path.is_dir():
            raise ValueError(f"generation root does not exist or is not a directory: {path}")
        specs.append(RunSpec(model=model, generation_root=path))
        seen.add(model)
    return specs


def load_batch_rows(root: Path, warnings: list[str]) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    rows: list[dict[str, Any]] = []
    by_attempt: dict[str, dict[str, Any]] = {}
    for batch_path in sorted(root.glob("batch_*.json")):
        document = read_json(batch_path, warnings)
        if not isinstance(document, dict):
            warnings.append(f"batch file is not an object: {batch_path}")
            continue
        batch_rows = document.get("results")
        if not isinstance(batch_rows, list):
            warnings.append(f"batch file has no results list: {batch_path}")
            continue
        for row in batch_rows:
            if not isinstance(row, dict):
                continue
            item = dict(row)
            item["batch_path"] = str(batch_path)
            item["batch_retry_failed"] = document.get("retry_failed")
            item["batch_counts"] = document.get("counts")
            rows.append(item)
            ref = normalized_attempt_ref(row.get("attempt"))
            if ref:
                by_attempt[ref] = item
    return rows, by_attempt


def request_start_ns(attempt_dir: Path, warnings: list[str]) -> int:
    request_path = attempt_dir / "request.json"
    document = read_json(request_path, warnings) if request_path.is_file() else None
    started = safe_int(document.get("started_ns")) if isinstance(document, dict) else None
    if started is not None:
        return started
    try:
        return attempt_dir.stat().st_mtime_ns
    except OSError:
        return 0


def discover_attempt_dirs(root: Path, warnings: list[str]) -> dict[str, list[Path]]:
    attempts_root = root / "attempts"
    grouped: dict[str, list[Path]] = defaultdict(list)
    if not attempts_root.is_dir():
        return grouped
    for model_dir in sorted(p for p in attempts_root.iterdir() if p.is_dir()):
        for task_dir in sorted(p for p in model_dir.iterdir() if p.is_dir()):
            for attempt_dir in sorted(p for p in task_dir.iterdir() if p.is_dir()):
                has_signal = (
                    (attempt_dir / "request.json").is_file()
                    or any(attempt_dir.glob("*.failure.json"))
                    or any(attempt_dir.glob("*.trajectory.json"))
                    or (attempt_dir / "result.json").is_file()
                )
                if not has_signal:
                    continue
                grouped[task_dir.name].append(attempt_dir)
    for task_id in grouped:
        grouped[task_id].sort(key=lambda path: request_start_ns(path, warnings))
    return grouped


def retry_index(path: Path) -> int:
    match = RETRY_SUFFIX.search(path.name)
    return (safe_int(match.group("index")) or 0) + 1 if match else 1


def read_attempt_summary(attempt_dir: Path, warnings: list[str]) -> dict[str, Any]:
    result_path = attempt_dir / "result.json"
    result = read_json(result_path, warnings) if result_path.is_file() else {}
    if not isinstance(result, dict):
        result = {}
    summary_documents: list[dict[str, Any]] = []
    for summary_path in sorted(attempt_dir.glob("batch_summary_*.json")):
        document = read_json(summary_path, warnings)
        if isinstance(document, list):
            summary_documents.extend(item for item in document if isinstance(item, dict))
        elif isinstance(document, dict):
            summary_documents.append(document)
    summary = summary_documents[-1] if summary_documents else {}
    return {
        "result": result,
        "summary": summary,
        "runner_attempts": safe_int(result.get("runner_attempts"))
        or safe_int(summary.get("attempts")),
        "status": result.get("status") or ("completed" if summary.get("ok") is True else None),
    }


def normalize_reason(error_type: Any, message: Any, stage: Any) -> str:
    error_text = str(error_type or "UnknownError").strip()
    message_text = str(message or "").strip().splitlines()[0]
    stage_text = str(stage or "").strip()
    message_text = ABSOLUTE_PATH.sub("<PATH>", message_text)
    message_text = UUID.sub("<UUID>", message_text)
    message_text = TURN_NUMBER.sub("turn <N>", message_text)
    message_text = EXIT_CODE.sub("EXIT:<CODE>", message_text)
    message_text = LONG_NUMBER.sub("<N>", message_text)
    message_text = WHITESPACE.sub(" ", message_text).strip().lower()
    return "|".join(part for part in (stage_text.lower(), error_text.lower(), message_text) if part)


def reason_family(error_type: Any, message: Any, stage: Any) -> str | None:
    """Return a stable cause class for comparing retry failures.

    A timeout retry is intentionally emitted by the runner as a different
    exception (usually ``RuntimeError`` with diagnostic text), so comparing
    the raw exception type would incorrectly report a changed cause.  Keep
    the detailed ``reason_key`` as well, but use this family for the
    human-facing same-cause answer.
    """
    error_text = str(error_type or "").lower()
    message_text = str(message or "").lower()
    combined = f"{error_text} {message_text}"
    if (
        "timeout" in error_text
        or "timed out" in combined
        or "超时" in combined
        or "exit:124" in combined
    ):
        return "timeout"
    if "redaction" in combined or "安全写入失败" in combined:
        return "redaction_failure"
    if "expected 'id' to be a string" in combined:
        return "agent_protocol_error"
    if "tool call not allowed" in combined:
        return "agent_tool_call_error"
    if error_type or message or stage:
        return str(error_type or stage or "unknown").strip().lower()
    return None


def error_fields(record: dict[str, Any], fallback: dict[str, Any] | None = None) -> dict[str, Any]:
    fallback = fallback or {}
    error = record.get("error")
    if not isinstance(error, dict):
        error = {}
    error_type = error.get("type") or record.get("error_type") or fallback.get("error_type")
    message = error.get("message") or record.get("message") or fallback.get("error")
    stage = record.get("stage") or fallback.get("stage")
    current_turn = safe_int(record.get("current_turn"))
    if current_turn is None:
        current_turn = safe_int(fallback.get("current_turn"))
    reason_key = normalize_reason(error_type, message, stage) if (error_type or message or stage) else ""
    return {
        "error_type": str(error_type) if error_type is not None else None,
        "error_message": str(message) if message is not None else None,
        "stage": str(stage) if stage is not None else None,
        "failure_turn": current_turn,
        "reason_key": reason_key or None,
        "reason_family": reason_family(error_type, message, stage),
    }


def parse_turn_timings(record: dict[str, Any]) -> list[dict[str, Any]]:
    raw = record.get("turn_timings")
    if not isinstance(raw, list):
        return []
    turns: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        idx = safe_int(item.get("idx"))
        elapsed = safe_float(item.get("elapsed_s"))
        if idx is None:
            continue
        turns.append({
            "idx": idx,
            "elapsed_s": elapsed,
            "status": item.get("status"),
        })
    return turns


def run_records_for_attempt(
    attempt_dir: Path,
    *,
    model: str,
    task_id: str,
    outer_index: int,
    batch_row: dict[str, Any] | None,
    warnings: list[str],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    summary = read_attempt_summary(attempt_dir, warnings)
    output_paths = sorted(
        [*attempt_dir.glob("*.failure.json"), *attempt_dir.glob("*.trajectory.json")],
        key=lambda path: (retry_index(path), path.stat().st_mtime_ns if path.exists() else 0, path.name),
    )
    records: list[dict[str, Any]] = []
    for path in output_paths:
        document = read_json(path, warnings)
        if not isinstance(document, dict):
            continue
        status = document.get("run_status")
        if status not in {"completed", "failed", "redaction_failed", "invalid_output"}:
            status = "failed" if path.name.endswith(".failure.json") else status or "unknown"
        fields = error_fields(document, batch_row)
        record = {
            "model": model,
            "source_model": attempt_dir.parent.parent.name,
            "task_id": task_id,
            "outer_attempt_index": outer_index,
            "outer_attempt_id": attempt_dir.name,
            "outer_attempt_path": str(attempt_dir),
            "runner_run_index": retry_index(path),
            "is_retry_run": retry_index(path) > 1 or outer_index > 1,
            "status": status,
            "source_type": "failure" if path.name.endswith(".failure.json") else "trajectory",
            "source_path": str(path),
            "turn_timings": parse_turn_timings(document),
            **fields,
            "recorded_at": document.get("captured_at"),
        }
        records.append(record)

    if not records:
        result = summary["result"]
        fallback = dict(summary.get("summary") or {})
        fallback.update(batch_row or {})
        status = summary.get("status") or fallback.get("status") or "runner_error"
        fields = error_fields({}, fallback)
        records.append({
            "model": model,
            "source_model": attempt_dir.parent.parent.name,
            "task_id": task_id,
            "outer_attempt_index": outer_index,
            "outer_attempt_id": attempt_dir.name,
            "outer_attempt_path": str(attempt_dir),
            "runner_run_index": 1,
            "is_retry_run": outer_index > 1,
            "status": status,
            "source_type": "attempt_summary",
            "source_path": str(attempt_dir / "result.json") if (attempt_dir / "result.json").is_file() else None,
            "turn_timings": [],
            **fields,
            "recorded_at": None,
        })
        if status == "runner_error":
            warnings.append(f"no trajectory/failure JSON in runner attempt: {attempt_dir}")

    for record in records:
        record["runner_attempts_reported"] = summary.get("runner_attempts")
        record["batch_status"] = (batch_row or {}).get("status")
    return records, summary


def published_only_records(
    root: Path,
    *,
    model: str,
    task_id: str,
    warnings: list[str],
) -> list[dict[str, Any]]:
    trajectories_root = root.parent
    candidates: list[Path] = []
    model_dirs: list[Path] = []
    exact_model_dir = trajectories_root / model
    if exact_model_dir.is_dir():
        model_dirs.append(exact_model_dir)
    # The configured label and published directory can differ by a suffix such
    # as ``-think-sampling``.  Use a conservative prefix fallback only when
    # the exact directory is absent.
    if not model_dirs and trajectories_root.is_dir():
        model_dirs = [
            path for path in sorted(trajectories_root.iterdir())
            if path.is_dir() and path.name.startswith(model)
        ]
    for model_dir in model_dirs:
        candidates.extend(model_dir.glob(f"{task_id}__*.trajectory.json"))
        candidates.extend(model_dir.glob(f"{task_id}__*.failure.json"))
    if not candidates:
        warnings.append(
            f"no .generation attempt directory for {model}/{task_id}; retry history may be unavailable"
        )
        return []
    records: list[dict[str, Any]] = []
    for path in sorted(candidates):
        document = read_json(path, warnings)
        if not isinstance(document, dict):
            continue
        fields = error_fields(document)
        records.append({
            "model": model,
            "source_model": model,
            "task_id": task_id,
            "outer_attempt_index": 1,
            "outer_attempt_id": None,
            "outer_attempt_path": None,
            "runner_run_index": retry_index(path),
            "is_retry_run": retry_index(path) > 1,
            "status": document.get("run_status") or ("failed" if path.name.endswith(".failure.json") else "unknown"),
            "source_type": "published_failure" if path.name.endswith(".failure.json") else "published_trajectory",
            "source_path": str(path),
            "turn_timings": parse_turn_timings(document),
            **fields,
            "recorded_at": document.get("captured_at"),
            "runner_attempts_reported": None,
            "batch_status": None,
        })
    return records


def compare_reason(current: dict[str, Any], previous: dict[str, Any] | None) -> bool | None:
    current_family = current.get("reason_family")
    previous_family = previous.get("reason_family") if previous else None
    if not current_family or not previous_family:
        return None
    return current_family == previous_family


def make_turn_rows(runs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for run in runs:
        for timing in run.get("turn_timings") or []:
            idx = timing.get("idx")
            is_failure_turn = (
                run.get("status") == "failed"
                and (run.get("failure_turn") == idx or (
                    run.get("failure_turn") is None
                    and timing is (run.get("turn_timings") or [])[-1]
                ))
            )
            rows.append({
                "model": run["model"],
                "task_id": run["task_id"],
                "outer_attempt_index": run["outer_attempt_index"],
                "outer_attempt_id": run.get("outer_attempt_id"),
                "run_sequence": run["run_sequence"],
                "runner_run_index": run["runner_run_index"],
                "is_retry_run": run["is_retry_run"],
                "source_type": run["source_type"],
                "source_path": run["source_path"],
                "turn_idx": idx,
                "elapsed_s": timing.get("elapsed_s"),
                "turn_status": timing.get("status"),
                "is_failure_turn": is_failure_turn,
                "run_status": run["status"],
                "error_type": run.get("error_type") if is_failure_turn else None,
                "error_message": run.get("error_message") if is_failure_turn else None,
                "stage": run.get("stage") if is_failure_turn else None,
                "reason_key": run.get("reason_key") if is_failure_turn else None,
                "reason_family": run.get("reason_family") if is_failure_turn else None,
            })
    return rows


def analyze_task(
    model: str,
    task_id: str,
    attempts: list[Path],
    *,
    root: Path,
    batch_rows_by_attempt: dict[str, dict[str, Any]],
    warnings: list[str],
) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    all_runs: list[dict[str, Any]] = []
    attempt_summaries: list[dict[str, Any]] = []
    for outer_index, attempt_dir in enumerate(attempts, start=1):
        try:
            relative = attempt_dir.relative_to(root).as_posix()
        except ValueError:
            relative = str(attempt_dir)
        batch_row = batch_rows_by_attempt.get(relative)
        if batch_row is None:
            batch_row = batch_rows_by_attempt.get(
                normalized_attempt_ref(str(Path(".generation") / relative)) or ""
            )
        records, summary = run_records_for_attempt(
            attempt_dir,
            model=model,
            task_id=task_id,
            outer_index=outer_index,
            batch_row=batch_row,
            warnings=warnings,
        )
        all_runs.extend(records)
        attempt_summaries.append({
            "outer_attempt_index": outer_index,
            "outer_attempt_id": attempt_dir.name,
            "path": str(attempt_dir),
            "runner_attempts": summary.get("runner_attempts"),
            "status": summary.get("status") or (batch_row or {}).get("status"),
        })

    if not all_runs:
        all_runs = published_only_records(root, model=model, task_id=task_id, warnings=warnings)

    all_runs.sort(key=lambda item: (
        item.get("outer_attempt_index") or 0,
        item.get("runner_run_index") or 0,
        item.get("source_path") or "",
    ))
    previous_failure: dict[str, Any] | None = None
    first_failure: dict[str, Any] | None = None
    failures: list[dict[str, Any]] = []
    for sequence, run in enumerate(all_runs, start=1):
        run["run_sequence"] = sequence
        if run.get("status") != "completed":
            run["same_reason_as_previous_failure"] = compare_reason(run, previous_failure)
            run["same_reason_as_first_failure"] = compare_reason(run, first_failure)
            if first_failure is None:
                first_failure = run
            previous_failure = run
            failures.append(run)
        else:
            run["same_reason_as_previous_failure"] = None
            run["same_reason_as_first_failure"] = None

    successes = [run for run in all_runs if run.get("status") == "completed"]
    first_success_sequence = successes[0]["run_sequence"] if successes else None
    retry_failures = [run for run in failures if run["run_sequence"] > 1]
    retry_same_reason_values = [
        run["same_reason_as_previous_failure"]
        for run in retry_failures
        if run.get("same_reason_as_previous_failure") is not None
    ]
    final_run = all_runs[-1] if all_runs else None
    final_status = final_run.get("status") if final_run else "missing"
    runs_until_success = (
        all_runs[:first_success_sequence] if first_success_sequence is not None else all_runs
    )
    outer_attempts_until_success = (
        sorted({run["outer_attempt_index"] for run in runs_until_success})
        if runs_until_success else []
    )
    runner_attempts_until_success = [
        attempt.get("runner_attempts")
        for attempt in attempt_summaries
        if attempt["outer_attempt_index"] in outer_attempts_until_success
        and attempt.get("runner_attempts") is not None
    ]
    coordinator_retries_until_success = (
        len(outer_attempts_until_success) - 1 if first_success_sequence is not None else None
    )
    runner_retries_until_success = (
        sum(max(value - 1, 0) for value in runner_attempts_until_success)
        if first_success_sequence is not None else None
    )
    failed_turns = sorted({
        run["failure_turn"] for run in failures if run.get("failure_turn") is not None
    })
    task = {
        "model": model,
        "task_id": task_id,
        "final_status": final_status,
        "final_source_path": final_run.get("source_path") if final_run else None,
        "outer_attempt_count": len(attempts),
        "run_count": len(all_runs),
        "failure_count": len(failures),
        "failed_turns": failed_turns,
        "first_failure_turn": first_failure.get("failure_turn") if first_failure else None,
        "first_failure_type": first_failure.get("error_type") if first_failure else None,
        "first_failure_reason": first_failure.get("error_message") if first_failure else None,
        "first_failure_family": first_failure.get("reason_family") if first_failure else None,
        "attempts_until_success": first_success_sequence,
        "retry_count_until_success": (
            first_success_sequence - 1 if first_success_sequence is not None else None
        ),
        "outer_attempts_until_success": len(outer_attempts_until_success) or None,
        "coordinator_retries_until_success": coordinator_retries_until_success,
        "runner_attempts_until_success": runner_attempts_until_success or None,
        "runner_retries_until_success": runner_retries_until_success,
        "total_retries_until_success": (
            coordinator_retries_until_success + runner_retries_until_success
            if coordinator_retries_until_success is not None
            and runner_retries_until_success is not None else None
        ),
        "retry_failure_count": len(retry_failures),
        "retry_same_reason": (
            all(value is True for value in retry_same_reason_values)
            if retry_same_reason_values and len(retry_same_reason_values) == len(retry_failures)
            else None
        ),
        "retry_reason_comparisons": retry_same_reason_values,
        "all_failures_same_reason": (
            all(run.get("same_reason_as_first_failure") is True for run in failures[1:])
            if len(failures) > 1
            else None
        ),
        "runner_attempts_reported": (
            final_run.get("runner_attempts_reported") if final_run else None
        ),
        "attempts": attempt_summaries,
        "runs": all_runs,
    }
    failure_rows: list[dict[str, Any]] = []
    for run in failures:
        failure_rows.append({
            "model": model,
            "task_id": task_id,
            "run_sequence": run["run_sequence"],
            "outer_attempt_index": run["outer_attempt_index"],
            "outer_attempt_id": run.get("outer_attempt_id"),
            "runner_run_index": run["runner_run_index"],
            "is_retry_run": run["is_retry_run"],
            "source_type": run["source_type"],
            "source_path": run["source_path"],
            "failure_turn": run.get("failure_turn"),
            "error_type": run.get("error_type"),
            "error_message": run.get("error_message"),
            "stage": run.get("stage"),
            "reason_key": run.get("reason_key"),
            "reason_family": run.get("reason_family"),
            "same_reason_as_previous_failure": run.get("same_reason_as_previous_failure"),
            "same_reason_as_first_failure": run.get("same_reason_as_first_failure"),
            "runner_attempts_reported": run.get("runner_attempts_reported"),
        })
    return task, failure_rows, make_turn_rows(all_runs)


def csv_value(value: Any) -> Any:
    if isinstance(value, (list, dict)):
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    return value


def write_csv(path: Path, rows: list[dict[str, Any]], fieldnames: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    with temporary.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({field: csv_value(row.get(field)) for field in fieldnames})
    os.replace(temporary, path)


def analyze(specs: list[RunSpec]) -> dict[str, Any]:
    warnings: list[str] = []
    tasks: list[dict[str, Any]] = []
    failures: list[dict[str, Any]] = []
    turns: list[dict[str, Any]] = []
    input_metadata: list[dict[str, Any]] = []

    for spec in specs:
        root = spec.generation_root
        batch_rows, batch_rows_by_attempt = load_batch_rows(root, warnings)
        attempts_by_task = discover_attempt_dirs(root, warnings)
        task_ids = set(attempts_by_task)
        task_ids.update(str(row["task_id"]) for row in batch_rows if row.get("task_id"))
        for task_id in sorted(task_ids):
            task, task_failures, task_turns = analyze_task(
                spec.model,
                task_id,
                attempts_by_task.get(task_id, []),
                root=root,
                batch_rows_by_attempt=batch_rows_by_attempt,
                warnings=warnings,
            )
            tasks.append(task)
            failures.extend(task_failures)
            turns.extend(task_turns)
        manifest_path = root / "manifest.json"
        manifest = read_json(manifest_path, warnings) if manifest_path.is_file() else None
        input_metadata.append({
            "model": spec.model,
            "generation_root": str(root),
            "manifest_path": str(manifest_path) if manifest_path.is_file() else None,
            "turn_wait": manifest.get("turn_wait") if isinstance(manifest, dict) else None,
            "retry_turn_wait": manifest.get("retry_turn_wait") if isinstance(manifest, dict) else None,
            "batch_file_count": len(list(root.glob("batch_*.json"))),
            "task_count": sum(1 for task in tasks if task["model"] == spec.model),
        })

    by_model: dict[str, dict[str, Any]] = {}
    for model in sorted({task["model"] for task in tasks}):
        model_tasks = [task for task in tasks if task["model"] == model]
        status_counts = Counter(task["final_status"] for task in model_tasks)
        failure_count = sum(task["failure_count"] for task in model_tasks)
        turn_values = [
            float(row["elapsed_s"])
            for row in turns
            if row["model"] == model and row.get("elapsed_s") is not None
        ]
        by_model[model] = {
            "task_count": len(model_tasks),
            "final_status_counts": dict(sorted(status_counts.items())),
            "tasks_with_failures": sum(task["failure_count"] > 0 for task in model_tasks),
            "failure_event_count": failure_count,
            "turn_count": sum(row["model"] == model for row in turns),
            "turn_elapsed_s": {
                "count": len(turn_values),
                "total": round(sum(turn_values), 2),
                "average": round(sum(turn_values) / len(turn_values), 2) if turn_values else None,
                "max": round(max(turn_values), 2) if turn_values else None,
            },
        }

    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "inputs": input_metadata,
        "summary_by_model": by_model,
        "tasks": tasks,
        "failures": failures,
        "turns": turns,
        "warnings": sorted(set(warnings)),
    }


def output_report(report: dict[str, Any], output_dir: Path) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    write_json(output_dir / "generation_analysis.json", report)
    write_json(output_dir / "roots.json", {
        "runs": [
            {"model": item["model"], "generation_root": item["generation_root"]}
            for item in report["inputs"]
        ]
    })
    task_fields = [
        "model", "task_id", "final_status", "outer_attempt_count", "run_count",
        "failure_count", "failed_turns", "first_failure_turn", "first_failure_type",
        "first_failure_reason", "first_failure_family", "attempts_until_success", "retry_count_until_success",
        "outer_attempts_until_success", "coordinator_retries_until_success",
        "runner_attempts_until_success", "runner_retries_until_success", "total_retries_until_success",
        "retry_failure_count", "retry_same_reason", "retry_reason_comparisons",
        "all_failures_same_reason", "runner_attempts_reported", "final_source_path",
    ]
    failure_fields = [
        "model", "task_id", "run_sequence", "outer_attempt_index", "outer_attempt_id",
        "runner_run_index", "is_retry_run", "source_type", "source_path", "failure_turn",
        "error_type", "error_message", "stage", "reason_key", "reason_family",
        "same_reason_as_previous_failure", "same_reason_as_first_failure",
        "runner_attempts_reported",
    ]
    turn_fields = [
        "model", "task_id", "outer_attempt_index", "outer_attempt_id", "run_sequence",
        "runner_run_index", "is_retry_run", "source_type", "source_path", "turn_idx",
        "elapsed_s", "turn_status", "is_failure_turn", "run_status", "error_type",
        "error_message", "stage", "reason_key", "reason_family",
    ]
    write_csv(output_dir / "task_summary.csv", report["tasks"], task_fields)
    write_csv(output_dir / "failure_events.csv", report["failures"], failure_fields)
    write_csv(output_dir / "turn_timings.csv", report["turns"], turn_fields)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--generation-root", action="append", default=[], metavar="MODEL=PATH",
        help="A model label and its .generation (or trajectories) directory; repeatable.",
    )
    parser.add_argument(
        "--roots-file", type=Path,
        help="JSON list/object containing model and generation_root entries.",
    )
    parser.add_argument(
        "--out", type=Path, default=Path("arena/out/generation_analysis"),
        help="Output directory for generation_analysis.json and CSV files.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        specs = load_root_specs(args.generation_root, args.roots_file)
        report = analyze(specs)
        output_dir = args.out.expanduser().resolve()
        output_report(report, output_dir)
        print(json.dumps({
            "output": str(output_dir),
            "models": len(specs),
            "tasks": len(report["tasks"]),
            "failure_events": len(report["failures"]),
            "turn_rows": len(report["turns"]),
            "warnings": len(report["warnings"]),
        }, ensure_ascii=False))
        return 0
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"Generation analysis failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
