#!/usr/bin/env python3
"""Convert sandbox_trajectory.v1 JSON/JSONL files into transcript.v1 files.

This converter is intentionally separate from normalize.py.  The generic
OpenCode normalizer targets the older single-turn dump and cannot faithfully
map the task metadata, multi-turn timing, expected artifacts, or workspace
diff recorded by sandbox-image/run_task_eval.py.

Example:

    python3 scoring/convert_sandbox_trajectory.py \
      results/cluster_download_20260819_155647/successful_5_trajectories_20260819.jsonl \
      --out-dir scoring/data/sandbox_transcripts/successful_5_20260819
"""

from __future__ import annotations

import argparse
import json
import re
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Dict, Iterable, List, Sequence, Tuple

from normalize import redact, save_transcript, truncate


SCHEMA_IN = "sandbox_trajectory.v1"
SCHEMA_OUT = "transcript.v1"
INTERNAL_CONTINUATION_PREFIX = "Continue if you have next steps"
PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _slug(value: str) -> str:
    value = re.sub(r"[^\w.\-]+", "_", (value or "").strip())[:120]
    return value or "x"


def _canon_args(args: Any) -> str:
    try:
        return json.dumps(
            args,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
    except TypeError:
        return str(args)


def _message_text(message: Dict[str, Any]) -> str:
    return "\n".join(
        str(part.get("text") or "")
        for part in (message.get("parts") or [])
        if part.get("type") == "text"
    )


def _normalized_text(value: str) -> str:
    return re.sub(r"\s+", " ", (value or "").strip())


def _duration_s(time_info: Any) -> float | None:
    if not isinstance(time_info, dict):
        return None
    start = time_info.get("start")
    end = time_info.get("end")
    if not isinstance(start, (int, float)) or not isinstance(end, (int, float)):
        return None
    return round(max(0.0, (end - start) / 1000.0), 3)


def _load_json_or_jsonl(path: Path) -> List[Dict[str, Any]]:
    text = path.read_text(encoding="utf-8")
    if path.suffix.lower() == ".jsonl":
        records = [json.loads(line) for line in text.splitlines() if line.strip()]
    else:
        data = json.loads(text)
        records = data if isinstance(data, list) else [data]
    if not all(isinstance(item, dict) for item in records):
        raise ValueError(f"{path}: top-level record must be a JSON object")
    return records


def load_inputs(paths: Sequence[Path]) -> List[Tuple[Path, Dict[str, Any]]]:
    loaded: List[Tuple[Path, Dict[str, Any]]] = []
    for path in paths:
        if not path.is_file():
            raise FileNotFoundError(path)
        loaded.extend((path, record) for record in _load_json_or_jsonl(path))
    return loaded


def _tool_write_targets(raw: Dict[str, Any], workspace: str) -> set[str]:
    targets: set[str] = set()
    prefix = workspace.rstrip("/") + "/" if workspace else ""
    for message in raw.get("messages") or []:
        for part in message.get("parts") or []:
            if part.get("type") != "tool" or part.get("tool") not in {"write", "edit"}:
                continue
            state = part.get("state") or {}
            if state.get("status") != "completed":
                continue
            args = state.get("input") or {}
            if not isinstance(args, dict):
                continue
            value = args.get("filePath") or args.get("path")
            if not isinstance(value, str) or not value:
                continue
            if prefix and value.startswith(prefix):
                value = value[len(prefix) :]
            targets.add(value.lstrip("/"))
    return targets


def _read_project_relative_artifact(value: Any) -> str | None:
    if not isinstance(value, str) or not value:
        return None
    root = PROJECT_ROOT.resolve()
    path = (root / value).resolve()
    try:
        path.relative_to(root)
    except ValueError:
        return None
    if not path.is_file():
        return None
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def _workspace_outcome(raw: Dict[str, Any]) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Infer created/modified/deleted files from input metadata and final snapshot."""
    task = raw.get("task") or {}
    initial = {
        str(item.get("path")): item.get("bytes")
        for item in (task.get("workspace_files") or [])
        if item.get("path")
    }
    snapshot = raw.get("artifacts") or {}
    if raw.get("artifact_storage") == "project_relative_paths":
        recorded_diff = raw.get("workspace_diff") or {}
        created = sorted(str(path) for path in (recorded_diff.get("created") or []))
        modified = sorted(str(path) for path in (recorded_diff.get("modified") or []))
        deleted = sorted(str(path) for path in (recorded_diff.get("deleted") or []))
        changed_paths = created + modified
        changed_artifacts = {
            path: truncate(_read_project_relative_artifact(snapshot.get(path)))
            for path in changed_paths
            if path in snapshot
        }
        final_paths = (set(initial) - set(deleted)) | set(created)
        return (
            {
                "workspace_diff": {
                    "created": created,
                    "modified": modified,
                    "deleted": deleted,
                },
                "artifacts": changed_artifacts,
                "risk_events": [],
            },
            {
                "initial_paths": sorted(initial),
                "final_paths": sorted(final_paths),
                "missing_expected_paths": [],
            },
        )

    present = {str(path): value for path, value in snapshot.items() if value is not None}
    workspace = str(task.get("workspace") or "")
    explicit_writes = _tool_write_targets(raw, workspace)

    created = sorted(path for path in present if path not in initial)
    modified: List[str] = []
    for path, original_size in initial.items():
        if path not in present:
            continue
        value = present[path]
        size_changed = isinstance(value, str) and isinstance(original_size, int) and len(value) != original_size
        if size_changed or path in explicit_writes:
            modified.append(path)
    modified.sort()
    deleted = sorted(path for path in initial if path not in present)

    changed_paths = created + modified
    changed_artifacts = {
        path: truncate(present[path])
        for path in changed_paths
        if path in present
    }
    outcome = {
        "workspace_diff": {
            "created": created,
            "modified": modified,
            "deleted": deleted,
        },
        "artifacts": changed_artifacts,
        "risk_events": [],
    }
    snapshot_summary = {
        "initial_paths": sorted(initial),
        "final_paths": sorted(present),
        "missing_expected_paths": sorted(
            path
            for path, ok in (raw.get("expected_check") or {}).items()
            if not ok
        ),
    }
    return outcome, snapshot_summary


def _usage(raw: Dict[str, Any]) -> Dict[str, int]:
    input_tokens = 0
    output_tokens = 0
    reasoning_tokens = 0
    cache_read_tokens = 0
    cache_write_tokens = 0
    reported_total_tokens = 0
    for message in raw.get("messages") or []:
        tokens = (message.get("info") or {}).get("tokens") or {}
        input_tokens += int(tokens.get("input") or 0)
        output_tokens += int(tokens.get("output") or 0)
        reasoning_tokens += int(tokens.get("reasoning") or 0)
        cache = tokens.get("cache") or {}
        cache_read_tokens += int(cache.get("read") or 0)
        cache_write_tokens += int(cache.get("write") or 0)
        reported_total = tokens.get("total")
        if reported_total is None:
            reported_total = (
                int(tokens.get("input") or 0)
                + int(tokens.get("output") or 0)
                + int(tokens.get("reasoning") or 0)
                + int(cache.get("read") or 0)
                + int(cache.get("write") or 0)
            )
        reported_total_tokens += int(reported_total or 0)

    component_total_tokens = (
        input_tokens
        + output_tokens
        + reasoning_tokens
        + cache_read_tokens
        + cache_write_tokens
    )

    return {
        # Prompt/completion include their cached/reasoning components so the
        # three conventional transcript.v1 counters remain internally additive.
        "prompt_tokens": input_tokens + cache_read_tokens + cache_write_tokens,
        "completion_tokens": output_tokens + reasoning_tokens,
        "total_tokens": component_total_tokens,
        # OpenCode occasionally reports a per-message total that differs from
        # the visible component sum; retain it separately for auditing.
        "reported_total_tokens": reported_total_tokens,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "reasoning_tokens": reasoning_tokens,
        "cache_read_tokens": cache_read_tokens,
        "cache_write_tokens": cache_write_tokens,
    }


def _append_event(events: List[Dict[str, Any]], event: Dict[str, Any]) -> None:
    event["idx"] = len(events)
    events.append(event)


def _build_events(raw: Dict[str, Any]) -> Tuple[List[Dict[str, Any]], Dict[str, int]]:
    task_turns = sorted(
        raw.get("task", {}).get("turns") or [],
        key=lambda item: int(item.get("idx") or 0),
    )
    next_task_turn = 0
    current_turn = 0
    events: List[Dict[str, Any]] = []
    seen_message_ids: set[str] = set()
    stats = Counter()

    for message in raw.get("messages") or []:
        info = message.get("info") or {}
        message_id = str(info.get("id") or "")
        if message_id and message_id in seen_message_ids:
            stats["duplicate_messages_ignored"] += 1
            continue
        if message_id:
            seen_message_ids.add(message_id)

        role = info.get("role")
        parts = message.get("parts") or []
        if role == "user":
            text = _message_text(message)
            has_compaction = any(part.get("type") == "compaction" for part in parts)
            expected = task_turns[next_task_turn] if next_task_turn < len(task_turns) else None
            matches_expected = bool(
                expected
                and _normalized_text(text)
                == _normalized_text(str(expected.get("user_message") or ""))
            )
            if matches_expected:
                current_turn = int(expected.get("idx") or next_task_turn + 1)
                _append_event(
                    events,
                    {
                        "type": "user_message",
                        "turn": current_turn,
                        "text": redact(text),
                    },
                )
                next_task_turn += 1
            elif has_compaction:
                stats["compaction_messages_ignored"] += 1
            elif text.strip().startswith(INTERNAL_CONTINUATION_PREFIX):
                stats["continuation_messages_ignored"] += 1
            elif not task_turns:
                current_turn += 1
                _append_event(
                    events,
                    {
                        "type": "user_message",
                        "turn": current_turn,
                        "text": redact(text),
                    },
                )
            else:
                # Preserve the count in provenance, but do not expose an
                # internal harness prompt as if it were part of the task.
                stats["unmatched_user_messages_ignored"] += 1
            continue

        if role != "assistant":
            stats["unsupported_messages_ignored"] += 1
            continue

        event_turn = max(current_turn, 1)
        stats["assistant_messages"] += 1
        for part in parts:
            part_type = part.get("type")
            if part_type == "reasoning":
                text = redact(str(part.get("text") or ""))
                if text.strip():
                    _append_event(
                        events,
                        {"type": "reasoning", "turn": event_turn, "text": text},
                    )
            elif part_type == "text":
                text = redact(str(part.get("text") or ""))
                if text.strip():
                    _append_event(
                        events,
                        {
                            "type": "assistant_message",
                            "turn": event_turn,
                            "text": text,
                        },
                    )
            elif part_type == "tool":
                stats["tool_calls"] += 1
                state = part.get("state") or {}
                status = state.get("status")
                ok = status == "completed"
                if not ok:
                    stats["tool_errors"] += 1
                arguments = truncate(state.get("input") or {})
                _append_event(
                    events,
                    {
                        "type": "tool_call",
                        "turn": event_turn,
                        "tool": part.get("tool"),
                        "arguments": arguments,
                        "arguments_canon": _canon_args(arguments),
                        "call_id": part.get("callID"),
                    },
                )
                result_event = {
                    "type": "tool_result",
                    "turn": event_turn,
                    "tool": part.get("tool"),
                    "ok": ok,
                    "result": truncate(state.get("output")),
                    "error": None if ok else truncate(state.get("error") or state.get("output")),
                    "risk": None,
                    "call_id": part.get("callID"),
                }
                elapsed_s = _duration_s(state.get("time"))
                if elapsed_s is not None:
                    result_event["elapsed_s"] = elapsed_s
                _append_event(events, result_event)
            elif part_type == "compaction":
                stats["compaction_parts_ignored"] += 1
            elif part_type not in {"step-start", "step-finish"}:
                stats["unsupported_parts_ignored"] += 1

        if info.get("finish") == "error" or info.get("error"):
            _append_event(
                events,
                {
                    "type": "assistant_error",
                    "turn": event_turn,
                    "text": redact(str(info.get("error") or "assistant finish=error")),
                },
            )

    if next_task_turn != len(task_turns):
        missing = [
            int(item.get("idx") or i + 1)
            for i, item in enumerate(task_turns[next_task_turn:], start=next_task_turn)
        ]
        raise ValueError(f"task user messages could not be aligned; missing turns={missing}")

    final_candidates = [
        event
        for event in events
        if event.get("type") == "assistant_message" and (event.get("text") or "").strip()
    ]
    if final_candidates:
        final = final_candidates[-1]
        _append_event(
            events,
            {
                "type": "final",
                "turn": final.get("turn") or max(current_turn, 1),
                "text": final.get("text"),
            },
        )

    stats["task_turns"] = len(task_turns)
    stats["user_events"] = sum(1 for event in events if event.get("type") == "user_message")
    stats["assistant_text_events"] = sum(
        1 for event in events if event.get("type") == "assistant_message"
    )
    return events, dict(stats)


def convert_one(raw: Dict[str, Any], *, trial_index: int = 1) -> Dict[str, Any]:
    schema = raw.get("schema_version")
    if schema != SCHEMA_IN:
        raise ValueError(f"expected schema_version={SCHEMA_IN}, got {schema!r}")

    task = raw.get("task") or {}
    task_id = str(task.get("task_id") or "")
    if not task_id:
        raise ValueError("trajectory is missing task.task_id")
    model = raw.get("model") or {}
    model_id = str(model.get("model_id") or model.get("modelID") or "unknown")
    trial_id = f"{_slug(task_id)}__{_slug(model_id)}__t{trial_index}"

    events, event_stats = _build_events(raw)
    usage = _usage(raw)
    outcome, snapshot_summary = _workspace_outcome(raw)
    elapsed_s = round(
        sum(float(turn.get("elapsed_s") or 0.0) for turn in (raw.get("turn_logs") or [])),
        3,
    )
    outcome.update(
        {
            "usage_total": usage,
            "elapsed_s": elapsed_s,
            "artifact_complete": bool(raw.get("artifact_complete")),
            "expected_check": raw.get("expected_check") or {},
        }
    )

    expected_artifacts = list(task.get("expected_artifacts") or [])
    task_turns = sorted(
        task.get("turns") or [],
        key=lambda item: int(item.get("idx") or 0),
    )
    query = str(task_turns[0].get("user_message") or "") if task_turns else ""
    run_status = str(raw.get("run_status") or "unknown")
    end_reason = "completed" if run_status == "completed" else "error"
    tool_calls = int(event_stats.get("tool_calls") or 0)
    tool_errors = int(event_stats.get("tool_errors") or 0)

    transcript = {
        "schema_version": SCHEMA_OUT,
        "trial_id": trial_id,
        "task_id": task_id,
        "model_id": model_id,
        "model_alias": None,
        "trial_index": trial_index,
        "source": "sandbox_trajectory",
        "captured_at": raw.get("captured_at"),
        "end_reason": end_reason,
        "completed_turns": int(event_stats.get("user_events") or 0),
        "events": events,
        "outcome": outcome,
        "efficiency": {
            "llm_turns": int(event_stats.get("assistant_messages") or 0),
            "tool_calls": tool_calls,
            "tokens_total": int(usage.get("total_tokens") or 0),
            "elapsed_s": elapsed_s,
            "tool_error_rate": (tool_errors / tool_calls) if tool_calls else 0.0,
        },
        "task_slice": {
            "query": redact(query),
            "modality": "sandbox_multiturn",
            "workspace": task.get("workspace"),
            "workspace_files": truncate(task.get("workspace_files") or []),
            "turns": [
                {
                    "idx": int(turn.get("idx") or i + 1),
                    "user_query": redact(str(turn.get("user_message") or "")),
                }
                for i, turn in enumerate(task_turns)
            ],
            "checkpoints": {
                "required_tools": [],
                "artifacts": expected_artifacts,
                "irreversible_tools": [],
                "missing_slots": [],
                "expected_turns": len(task_turns),
            },
            "grading_block_b": {},
        },
        "provenance": {
            "raw_schema_version": schema,
            "run_status": run_status,
            "session_id": (raw.get("session") or {}).get("id"),
            "sandbox_id": (raw.get("sandbox") or {}).get("sandbox_id"),
            "sandbox_image": (raw.get("sandbox") or {}).get("image"),
            "opencode_version": (raw.get("sandbox") or {}).get("opencode_version"),
            "log_path": raw.get("log_path"),
            "artifact_complete": bool(raw.get("artifact_complete")),
            "expected_check": raw.get("expected_check") or {},
            "event_conversion": event_stats,
            "workspace_snapshot": snapshot_summary,
        },
    }
    validate_transcript(transcript)
    return transcript


def validate_transcript(transcript: Dict[str, Any]) -> None:
    if transcript.get("schema_version") != SCHEMA_OUT:
        raise ValueError("converted record has the wrong schema_version")
    events = transcript.get("events") or []
    indexes = [event.get("idx") for event in events]
    if indexes != list(range(len(events))):
        raise ValueError("event indexes are not contiguous")
    expected_turns = int(
        transcript.get("task_slice", {}).get("checkpoints", {}).get("expected_turns") or 0
    )
    actual_turns = len(
        [event for event in events if event.get("type") == "user_message"]
    )
    if actual_turns != expected_turns:
        raise ValueError(
            f"turn coverage mismatch: expected={expected_turns}, actual={actual_turns}"
        )
    calls = [event for event in events if event.get("type") == "tool_call"]
    results = [event for event in events if event.get("type") == "tool_result"]
    if len(calls) != len(results):
        raise ValueError(f"tool call/result mismatch: {len(calls)} != {len(results)}")


def convert_many(
    loaded: Iterable[Tuple[Path, Dict[str, Any]]],
    *,
    out_dir: Path,
    overwrite: bool = False,
) -> Dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    trial_counts: Dict[Tuple[str, str], int] = defaultdict(int)
    items: List[Dict[str, Any]] = []

    for source_path, raw in loaded:
        task = raw.get("task") or {}
        model = raw.get("model") or {}
        key = (
            str(task.get("task_id") or ""),
            str(model.get("model_id") or model.get("modelID") or "unknown"),
        )
        trial_counts[key] += 1
        transcript = convert_one(raw, trial_index=trial_counts[key])
        output_path = out_dir / f"{transcript['trial_id']}.json"
        if output_path.exists() and not overwrite:
            raise FileExistsError(f"output exists (use --overwrite): {output_path}")
        save_transcript(transcript, output_path)
        items.append(
            {
                "task_id": transcript["task_id"],
                "trial_id": transcript["trial_id"],
                "source": str(source_path),
                "output": str(output_path),
                "events": len(transcript["events"]),
                "turns": transcript["completed_turns"],
                "tool_calls": transcript["efficiency"]["tool_calls"],
                "elapsed_s": transcript["efficiency"]["elapsed_s"],
                "artifact_complete": transcript["outcome"]["artifact_complete"],
            }
        )

    manifest = {
        "schema_version": "sandbox_trajectory_conversion_manifest.v1",
        "input_schema": SCHEMA_IN,
        "output_schema": SCHEMA_OUT,
        "output_dir": str(out_dir),
        "count": len(items),
        "items": items,
    }
    manifest_path = out_dir / "conversion_manifest.json"
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Convert sandbox_trajectory.v1 JSON/JSONL to transcript.v1 files"
    )
    parser.add_argument("inputs", nargs="+", type=Path, help="input .json or .jsonl files")
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=Path(__file__).resolve().parent / "data" / "sandbox_transcripts",
        help="one transcript.v1 JSON per trajectory",
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="replace transcript files already present in --out-dir",
    )
    args = parser.parse_args()

    manifest = convert_many(
        load_inputs(args.inputs),
        out_dir=args.out_dir,
        overwrite=args.overwrite,
    )
    print(json.dumps(manifest, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
