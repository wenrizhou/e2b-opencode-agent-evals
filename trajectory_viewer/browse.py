"""Choose browse-page items from whichever data was actually passed in."""

from __future__ import annotations

from typing import Any, Iterable

try:
    from .run_bundle import as_list
except ImportError:  # pragma: no cover - standalone ``python3 server.py``
    from run_bundle import as_list


TRAJECTORY_SCHEMA = "sandbox_trajectory.v1"


def _as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _task_item(item: dict[str, Any]) -> dict[str, Any]:
    return {
        **item,
        "kind": "task",
        "model_id": None,
        "run_status": item.get("run_status") or "not_run",
    }


def _trajectory_item(entry: Any) -> dict[str, Any] | None:
    record = _as_dict(getattr(entry, "record", None) or entry)
    summary = _as_dict(getattr(entry, "summary", None))
    if record.get("schema_version") != TRAJECTORY_SCHEMA:
        return None
    task = _as_dict(record.get("task"))
    task_id = str(task.get("task_id") or summary.get("task_id") or "")
    entry_id = str(getattr(entry, "entry_id", "") or summary.get("id") or "")
    if not task_id or not entry_id:
        return None
    turns = [item for item in as_list(task.get("turns")) if isinstance(item, dict)]
    workspace_files = [
        item for item in as_list(task.get("workspace_files")) if isinstance(item, dict)
    ]
    first_query = str(turns[0].get("user_message") or "") if turns else ""
    model = _as_dict(record.get("model"))
    return {
        "id": entry_id,
        "kind": "trajectory",
        "task_id": task_id,
        "title": str(summary.get("title") or task_id),
        "first_user_message": str(summary.get("first_user_message") or first_query),
        "turn_count": int(summary.get("turn_count") or len(turns) or 0),
        "input_file_count": len(workspace_files),
        "expected_artifact_count": len(as_list(task.get("expected_artifacts"))),
        "model_id": str(model.get("model_id") or summary.get("model_id") or ""),
        "run_status": str(record.get("run_status") or summary.get("run_status") or "unknown"),
        "source_name": str(summary.get("source_name") or ""),
        "captured_at": record.get("captured_at") or summary.get("captured_at"),
    }


def build_browse_items(
    *,
    task_items: Iterable[dict[str, Any]],
    trajectory_entries: Iterable[Any],
) -> list[dict[str, Any]]:
    """Browse one kind of data at a time.

    If complete trajectories were passed in, the page lists those runs and the
    UI shows the full trajectory. If only task definitions were passed in, the
    page lists questions only. Trajectories win when both are present, so the
    same task is never shown twice.
    """

    trajectories: list[dict[str, Any]] = []
    for entry in trajectory_entries:
        item = _trajectory_item(entry)
        if item is not None:
            trajectories.append(item)

    if trajectories:
        trajectories.sort(
            key=lambda item: (
                str(item.get("task_id") or ""),
                str(item.get("captured_at") or ""),
                str(item.get("id") or ""),
            )
        )
        return trajectories

    items = [
        _task_item(item)
        for item in task_items
        if isinstance(item, dict) and item.get("id")
    ]
    items.sort(key=lambda item: (str(item.get("task_id") or ""), str(item.get("id") or "")))
    return items
