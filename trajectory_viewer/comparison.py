"""Normalize and align two independent trajectory runs."""

from __future__ import annotations

from collections import defaultdict
from typing import Any, Iterable

try:  # Support both ``python -m trajectory_viewer.server`` and ``python server.py``.
    from .run_bundle import RunBundle, as_dict, as_list
except ImportError:  # pragma: no cover - exercised by the standalone entry point
    from run_bundle import RunBundle, as_dict, as_list


def _assistant_reply(turn_log: dict[str, Any]) -> str:
    chunks = [str(item).strip() for item in as_list(turn_log.get("assistant_text"))]
    chunks = [item for item in chunks if item]
    return chunks[-1] if chunks else ""


def _workspace_diff(turn_log: dict[str, Any]) -> dict[str, list[str]]:
    raw = as_dict(turn_log.get("workspace_diff"))
    return {
        kind: sorted(str(path) for path in as_list(raw.get(kind)))
        for kind in ("created", "modified", "deleted")
    }


def _change_rows(turn_log: dict[str, Any]) -> list[dict[str, str]]:
    diff = _workspace_diff(turn_log)
    return [
        {"path": path, "status": status}
        for status in ("created", "modified", "deleted")
        for path in diff[status]
    ]


def _turn_evidence(bundle: RunBundle, turn_idx: int) -> dict[str, Any]:
    turn = bundle.turn(turn_idx)
    log = bundle.turn_log(turn_idx)
    tools = []
    for item in as_list(log.get("tools")):
        if not isinstance(item, dict):
            continue
        tools.append(
            {
                "tool": str(item.get("tool") or "unknown"),
                "call_id": item.get("call_id"),
                "status": str(item.get("status") or "unknown"),
                "title": str(item.get("title") or ""),
                "input": item.get("input"),
                "output": item.get("output"),
                "error": item.get("error"),
            }
        )
    return {
        "assistant": _assistant_reply(log),
        "tools_recorded": "tools" in log,
        "tools": tools,
        "attachments": [str(path) for path in as_list(turn.get("attachments"))],
        "input_files": _input_files(bundle, turn_idx),
        "changes_recorded": isinstance(log.get("workspace_diff"), dict),
        "changes": _change_rows(log),
        "snapshot_recorded": bool(as_dict(log.get("workspace_snapshot"))),
    }


def _run_payload(bundle: RunBundle) -> dict[str, Any]:
    snapshot_turns = sum(1 for log in bundle.turn_logs if as_dict(log.get("workspace_snapshot")))
    return {
        "id": bundle.run_id,
        "model_id": bundle.model_id,
        "provider_id": as_dict(bundle.record.get("model")).get("provider_id"),
        "status": bundle.record.get("run_status") or "unknown",
        "captured_at": bundle.record.get("captured_at"),
        "source_name": bundle.summary.get("source_name"),
        "source_path": str(bundle.source_path),
        "turn_count": bundle.summary.get("turn_count") or len(bundle.turns),
        "snapshot_turn_count": snapshot_turns,
        "input_file_count": len(as_list(bundle.task.get("workspace_files"))),
    }


def build_task_groups(entries: Iterable[Any], *, project_root: Any) -> list[dict[str, Any]]:
    groups: dict[str, list[RunBundle]] = defaultdict(list)
    for entry in entries:
        bundle = RunBundle(
            run_id=entry.entry_id,
            record=entry.record,
            summary=entry.summary,
            source_path=entry.source_path,
            project_root=project_root,
        )
        groups[bundle.task_id].append(bundle)

    payload: list[dict[str, Any]] = []
    for task_id, runs in groups.items():
        runs.sort(key=lambda run: (str(run.record.get("captured_at") or ""), run.run_id))
        payload.append(
            {
                "task_id": task_id,
                "title": str(runs[0].summary.get("title") or task_id or "未命名任务"),
                "first_user_message": str(runs[0].summary.get("first_user_message") or ""),
                "runs": [_run_payload(run) for run in runs],
            }
        )
    return sorted(payload, key=lambda item: (item["title"], item["task_id"]))


def _initial_input_paths(bundle: RunBundle) -> set[str]:
    all_files = {
        str(item.get("path"))
        for item in as_list(bundle.task.get("workspace_files"))
        if isinstance(item, dict) and item.get("path")
    }
    attached = {
        str(path)
        for turn in bundle.turns
        for path in as_list(turn.get("attachments"))
    }
    return all_files - attached


def _input_files(bundle: RunBundle, turn_idx: int) -> list[dict[str, Any]]:
    turn = bundle.turn(turn_idx)
    paths = [str(path) for path in as_list(turn.get("attachments"))]
    if turn_idx == min((int(item.get("idx") or 0) for item in bundle.turns), default=turn_idx):
        paths = sorted(_initial_input_paths(bundle)) + paths

    sizes = {
        str(item.get("path")): item.get("bytes")
        for item in as_list(bundle.task.get("workspace_files"))
        if isinstance(item, dict) and item.get("path")
    }
    seen: set[str] = set()
    return [
        {"path": path, "bytes": sizes.get(path)}
        for path in paths
        if not (path in seen or seen.add(path))
    ]


def build_comparison(left: RunBundle, right: RunBundle) -> dict[str, Any]:
    if not left.task_id or left.task_id != right.task_id:
        raise ValueError("only runs with the same task_id can be compared")
    if left.run_id == right.run_id:
        raise ValueError("choose two independent trajectory runs")

    turn_ids = sorted(
        {int(item.get("idx") or 0) for item in left.turns + right.turns if item.get("idx")}
    )
    turns: list[dict[str, Any]] = []
    for idx in turn_ids:
        left_turn = left.turn(idx)
        right_turn = right.turn(idx)
        left_log = left.turn_log(idx)
        right_log = right.turn_log(idx)
        turns.append(
            {
                "idx": idx,
                "aligned": bool(left_turn and right_turn),
                "user_query": str(left_turn.get("user_message") or left_log.get("user_message") or ""),
                "input_files": _input_files(left, idx),
                "assistant": {
                    "left": _assistant_reply(left_log),
                    "right": _assistant_reply(right_log),
                },
                "changes": {
                    "left": _change_rows(left_log),
                    "right": _change_rows(right_log),
                },
                "evidence": {
                    "left": _turn_evidence(left, idx),
                    "right": _turn_evidence(right, idx),
                },
            }
        )

    return {
        "task_id": left.task_id,
        "title": str(left.summary.get("title") or left.task_id),
        "aligned": all(item["aligned"] for item in turns),
        "left": _run_payload(left),
        "right": _run_payload(right),
        "turns": turns,
    }


def build_run_view(bundle: RunBundle) -> dict[str, Any]:
    """Normalize one trajectory for the browse page's single-run view."""

    turn_ids = sorted(
        {int(item.get("idx") or 0) for item in bundle.turns + bundle.turn_logs if item.get("idx")}
    )
    turns: list[dict[str, Any]] = []
    for idx in turn_ids:
        turn = bundle.turn(idx)
        log = bundle.turn_log(idx)
        evidence = _turn_evidence(bundle, idx)
        turns.append(
            {
                "idx": idx,
                "user_query": str(turn.get("user_message") or log.get("user_message") or ""),
                "user_message": str(turn.get("user_message") or log.get("user_message") or ""),
                "attachments": [str(path) for path in as_list(turn.get("attachments"))],
                "input_files": _input_files(bundle, idx),
                "assistant": _assistant_reply(log),
                "changes": _change_rows(log),
                "evidence": evidence,
            }
        )

    return {
        "kind": "trajectory",
        "task_id": bundle.task_id,
        "title": str(bundle.summary.get("title") or bundle.task_id),
        "run": _run_payload(bundle),
        "turns": turns,
        "workspace_files": as_list(bundle.task.get("workspace_files")),
        "expected_artifacts": as_list(bundle.task.get("expected_artifacts")),
    }
