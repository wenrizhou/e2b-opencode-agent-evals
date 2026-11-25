"""Materialize frozen Arena turn states for the reactive Gandalf judge.

The trajectory stores a complete workspace snapshot only when the final
workspace differs from the state at the start of a turn. A judge therefore
needs two reconstructed states: ``previous`` (immediately before the turn,
including that turn's attachments) and ``current`` (immediately after it).
"""

from __future__ import annotations

import hashlib
import json
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any


class WorkspaceError(ValueError):
    """The frozen trajectory cannot be materialized safely."""


@dataclass(frozen=True)
class SnapshotSelection:
    """Backward-compatible description of the latest snapshot at a turn."""

    source_turn: int | None
    kind: str
    files: tuple[dict[str, Any], ...]
    snapshot_root: Path | None


@dataclass(frozen=True)
class StateSelection:
    """A reconstructed workspace state and its provenance."""

    state: str
    source_turn: int | None
    kind: str
    files: tuple[dict[str, Any], ...]
    snapshot_root: Path | None
    available: bool
    unavailable_reason: str | None
    applied_attachments: tuple[str, ...]


@dataclass(frozen=True)
class MaterializedWorkspace:
    root: Path
    manifest: dict[str, Any]


def _sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _safe_relative(value: Any, label: str) -> Path:
    if not isinstance(value, str) or not value:
        raise WorkspaceError(f"{label} must be a non-empty relative path")
    path = Path(value)
    if path.is_absolute() or ".." in path.parts:
        raise WorkspaceError(f"unsafe {label}: {value!r}")
    return path


def _under(path: Path, root: Path, label: str) -> Path:
    resolved = path.resolve()
    try:
        resolved.relative_to(root.resolve())
    except ValueError as exc:
        raise WorkspaceError(f"{label} escapes project root") from exc
    return resolved


def _record_logs(record: dict[str, Any]) -> list[dict[str, Any]]:
    raw = record.get("turn_logs")
    if not isinstance(raw, list):
        raw = record.get("completed_turns")
    return [item for item in (raw or []) if isinstance(item, dict)]


def _log_index(log: dict[str, Any]) -> int | None:
    try:
        value = int(log.get("idx") or 0)
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None


def _latest_snapshot(
    record: dict[str, Any],
    project_root: Path,
    max_turn: int,
) -> SnapshotSelection | None:
    if max_turn < 1:
        return None
    candidates: list[tuple[int, dict[str, Any]]] = []
    for log in _record_logs(record):
        idx = _log_index(log)
        snapshot = log.get("workspace_snapshot")
        if idx is None or idx > max_turn or not isinstance(snapshot, dict):
            continue
        if not isinstance(snapshot.get("files"), list):
            continue
        candidates.append((idx, snapshot))
    if not candidates:
        return None
    source_turn, snapshot = max(candidates, key=lambda item: item[0])
    root_value = snapshot.get("root")
    snapshot_root = None
    if isinstance(root_value, str) and root_value:
        root_path = Path(root_value)
        snapshot_root = _under(
            root_path if root_path.is_absolute() else project_root / root_path,
            project_root,
            "workspace snapshot root",
        )
    kind = "turn_snapshot" if source_turn == max_turn else "prior_turn_snapshot"
    return SnapshotSelection(
        source_turn=source_turn,
        kind=kind,
        files=tuple(item for item in snapshot["files"] if isinstance(item, dict)),
        snapshot_root=snapshot_root,
    )


def select_snapshot(
    record: dict[str, Any],
    project_root: Path,
    turn_index: int,
    task_override: dict[str, Any] | None = None,
) -> SnapshotSelection:
    """Select the latest complete snapshot available at the target turn.

    Kept for callers that only need the old current-state selection. The judge
    itself uses :func:`select_workspace_state` so it can also expose previous.
    """

    selected = _latest_snapshot(record, project_root, turn_index)
    if selected is not None:
        return selected
    task = task_override if isinstance(task_override, dict) else record.get("task")
    if not isinstance(task, dict):
        task = {}
    initial = task.get("workspace_files") if isinstance(task.get("workspace_files"), list) else []
    return SnapshotSelection(
        source_turn=None,
        kind="initial_task_workspace",
        files=tuple(item for item in initial if isinstance(item, dict)),
        snapshot_root=None,
    )


def _task_for_record(record: dict[str, Any], task_override: dict[str, Any] | None) -> tuple[dict[str, Any], bool]:
    task = task_override if isinstance(task_override, dict) else record.get("task")
    if not isinstance(task, dict):
        return {}, False
    # An explicit empty list is a known empty initial workspace. A missing
    # field in an old trajectory is insufficient evidence for later history.
    return task, isinstance(task.get("workspace_files"), list)


def _workspace_items(task: dict[str, Any]) -> dict[str, dict[str, Any]]:
    raw = task.get("workspace_files")
    if not isinstance(raw, list):
        return {}
    result: dict[str, dict[str, Any]] = {}
    for item in raw:
        if not isinstance(item, dict):
            continue
        path = item.get("path")
        if not isinstance(path, str) or not path:
            raise WorkspaceError("task workspace file has no path")
        _safe_relative(path, "task workspace file path")
        if path in result:
            raise WorkspaceError(f"duplicate task workspace file path: {path}")
        result[path] = item
    return result


def _attachment_events(task: dict[str, Any], *, after_turn: int, through_turn: int) -> list[tuple[int, str]]:
    """Return attachment writes in the same order as the task runner."""

    if through_turn <= after_turn:
        return []
    turns = task.get("turns") if isinstance(task.get("turns"), list) else []
    events: list[tuple[int, str]] = []
    for turn in turns:
        if not isinstance(turn, dict):
            continue
        try:
            idx = int(turn.get("idx") or 0)
        except (TypeError, ValueError):
            continue
        if not after_turn < idx <= through_turn:
            continue
        attachments = turn.get("attachments") if isinstance(turn.get("attachments"), list) else []
        for path in attachments:
            if isinstance(path, str) and path:
                events.append((idx, path))
    events.sort(key=lambda item: item[0])
    return events


def _annotated(item: dict[str, Any], origin: str) -> dict[str, Any]:
    row = dict(item)
    row["_judge_origin"] = origin
    return row


def select_workspace_state(
    record: dict[str, Any],
    project_root: Path,
    turn_index: int,
    *,
    state: str,
    task_override: dict[str, Any] | None = None,
) -> StateSelection:
    """Reconstruct the state immediately before or after ``turn_index``."""

    if state not in ("previous", "current"):
        raise WorkspaceError("state must be 'previous' or 'current'")
    if turn_index < 1:
        raise WorkspaceError("turn_index must be positive")
    project_root = project_root.resolve()
    task, task_known = _task_for_record(record, task_override)
    task_items = _workspace_items(task)
    snapshot_limit = turn_index if state == "current" else turn_index - 1
    snapshot = _latest_snapshot(record, project_root, snapshot_limit)

    if snapshot is not None:
        files: dict[str, dict[str, Any]] = {}
        for item in snapshot.files:
            path = item.get("path")
            if not isinstance(path, str) or not path:
                raise WorkspaceError("snapshot file has no path")
            _safe_relative(path, "snapshot file path")
            if path in files:
                raise WorkspaceError(f"duplicate snapshot file path: {path}")
            files[path] = _annotated(item, "snapshot")
        events = _attachment_events(task, after_turn=snapshot.source_turn or 0, through_turn=turn_index)
        for _, path in events:
            item = task_items.get(path)
            if item is None:
                raise WorkspaceError(f"turn attachment is missing from workspace_files: {path}")
            files[path] = _annotated(item, "task")
        return StateSelection(
            state=state,
            source_turn=snapshot.source_turn,
            kind=snapshot.kind if state == "current" else "previous_turn_snapshot",
            files=tuple(files[path] for path in sorted(files)),
            snapshot_root=snapshot.snapshot_root,
            available=True,
            unavailable_reason=None,
            applied_attachments=tuple(path for _, path in events),
        )

    if task_known:
        all_events = _attachment_events(task, after_turn=0, through_turn=turn_index)
        attachment_paths = {path for _, path in all_events}
        files = {
            path: _annotated(item, "task")
            for path, item in task_items.items()
            if path not in attachment_paths
        }
        for _, path in all_events:
            item = task_items.get(path)
            if item is None:
                raise WorkspaceError(f"turn attachment is missing from workspace_files: {path}")
            files[path] = _annotated(item, "task")
        return StateSelection(
            state=state,
            source_turn=None,
            kind="initial_task_workspace",
            files=tuple(files[path] for path in sorted(files)),
            snapshot_root=None,
            available=True,
            unavailable_reason=None,
            applied_attachments=tuple(path for _, path in all_events),
        )

    return StateSelection(
        state=state,
        source_turn=None,
        kind="unavailable",
        files=(),
        snapshot_root=None,
        available=False,
        unavailable_reason="trajectory has no usable snapshot or initial workspace_files manifest",
        applied_attachments=(),
    )


def _source_for_file(
    item: dict[str, Any],
    *,
    project_root: Path,
    task_source_root: Path | None,
    snapshot_root: Path | None,
) -> tuple[Path, str] | None:
    origin = item.get("_judge_origin")
    source_value = item.get("snapshot_path") if origin == "snapshot" else item.get("source_path")
    if not isinstance(source_value, str) or not source_value:
        return None
    source_path = Path(source_value)
    if not source_path.is_absolute():
        source_path = (task_source_root or project_root) / source_path if origin != "snapshot" else project_root / source_path
    allowed_root = snapshot_root if origin == "snapshot" and snapshot_root is not None else (task_source_root or project_root)
    source = _under(source_path, allowed_root, "workspace file")
    if origin == "snapshot" and snapshot_root is not None:
        _under(source, snapshot_root, "snapshot file")
    return source, str(origin or "task")


def _read_item(
    item: dict[str, Any],
    *,
    project_root: Path,
    task_source_root: Path | None,
    snapshot_root: Path | None,
) -> tuple[str, bytes, str]:
    logical = _safe_relative(item.get("path"), "workspace file path").as_posix()
    source_info = _source_for_file(
        item,
        project_root=project_root,
        task_source_root=task_source_root,
        snapshot_root=snapshot_root,
    )
    if source_info is not None:
        source, source_label = source_info
        if not source.is_file():
            raise WorkspaceError(f"workspace file is missing: {logical}")
        payload = source.read_bytes()
    else:
        content = item.get("content")
        if not isinstance(content, str):
            raise WorkspaceError(f"workspace file {logical} has no source_path or inline content")
        payload = content.encode("utf-8")
        source_label = "inline"
    expected_bytes = item.get("bytes")
    expected_hash = item.get("sha256")
    if isinstance(expected_bytes, int) and len(payload) != expected_bytes:
        raise WorkspaceError(f"workspace size mismatch for {logical}")
    actual_hash = _sha256_bytes(payload)
    if isinstance(expected_hash, str) and actual_hash != expected_hash:
        raise WorkspaceError(f"workspace hash mismatch for {logical}")
    return logical, payload, source_label


def _materialize_state(
    selection: StateSelection,
    *,
    project_root: Path,
    task_source_root: Path | None,
    destination: Path,
    side: str,
    turn_index: int,
) -> MaterializedWorkspace:
    root = destination.resolve()
    if root.exists():
        shutil.rmtree(root)
    root.mkdir(parents=True, exist_ok=True)
    copied: list[dict[str, Any]] = []
    for item in selection.files:
        logical, payload, source_label = _read_item(
            item,
            project_root=project_root,
            task_source_root=task_source_root,
            snapshot_root=selection.snapshot_root,
        )
        destination_file = root.joinpath(*Path(logical).parts)
        destination_file.parent.mkdir(parents=True, exist_ok=True)
        destination_file.write_bytes(payload)
        try:
            destination_file.chmod(0o666)
        except OSError:
            pass
        copied.append(
            {
                "path": logical,
                "bytes": len(payload),
                "sha256": _sha256_bytes(payload),
                "source_kind": source_label,
            }
        )
    manifest = {
        "side": side,
        "state": selection.state,
        "turn_index": turn_index,
        "available": selection.available,
        "unavailable_reason": selection.unavailable_reason,
        "source_kind": selection.kind,
        "source_turn": selection.source_turn,
        "applied_attachments": list(selection.applied_attachments),
        "file_count": len(copied),
        "total_bytes": sum(item["bytes"] for item in copied),
        "files": copied,
    }
    return MaterializedWorkspace(root=root, manifest=manifest)


def materialize_workspace(
    record: dict[str, Any],
    *,
    project_root: Path,
    turn_index: int,
    side: str,
    state: str = "current",
    destination: Path | None = None,
    task_override: dict[str, Any] | None = None,
    task_source_root: Path | None = None,
) -> MaterializedWorkspace:
    """Copy one reconstructed agent state into a temporary/private directory."""

    if side not in ("a", "b"):
        raise WorkspaceError("side must be 'a' or 'b'")
    selection = select_workspace_state(
        record,
        project_root.resolve(),
        turn_index,
        state=state,
        task_override=task_override,
    )
    root = destination or Path(tempfile.mkdtemp(prefix=f"arena_gandalf_{side}_{state}_"))
    return _materialize_state(
        selection,
        project_root=project_root.resolve(),
        task_source_root=task_source_root.resolve() if task_source_root is not None else None,
        destination=root,
        side=side,
        turn_index=turn_index,
    )


def _manifest_diff(previous: dict[str, Any], current: dict[str, Any]) -> dict[str, list[str]]:
    before = {
        str(item.get("path")): str(item.get("sha256"))
        for item in previous.get("files", [])
        if isinstance(item, dict) and item.get("path")
    }
    after = {
        str(item.get("path")): str(item.get("sha256"))
        for item in current.get("files", [])
        if isinstance(item, dict) and item.get("path")
    }
    return {
        "created": sorted(path for path in after if path not in before),
        "modified": sorted(path for path in after if path in before and before[path] != after[path]),
        "deleted": sorted(path for path in before if path not in after),
    }


def materialize_pair(
    record_a: dict[str, Any],
    record_b: dict[str, Any],
    *,
    project_root: Path,
    turn_index: int,
    destination: Path | None = None,
    task_override: dict[str, Any] | None = None,
    task_source_root: Path | None = None,
) -> tuple[Path, dict[str, Any], Path, dict[str, Any]]:
    """Create ``agent_a/{previous,current}`` and B's equivalent directories."""

    root = (destination or Path(tempfile.mkdtemp(prefix="arena_gandalf_pair_"))).resolve()
    if root.exists():
        shutil.rmtree(root)
    root.mkdir(parents=True, exist_ok=True)
    a_previous = materialize_workspace(record_a, project_root=project_root, turn_index=turn_index, side="a", state="previous", destination=root / "agent_a" / "previous", task_override=task_override, task_source_root=task_source_root)
    a_current = materialize_workspace(record_a, project_root=project_root, turn_index=turn_index, side="a", state="current", destination=root / "agent_a" / "current", task_override=task_override, task_source_root=task_source_root)
    b_previous = materialize_workspace(record_b, project_root=project_root, turn_index=turn_index, side="b", state="previous", destination=root / "agent_b" / "previous", task_override=task_override, task_source_root=task_source_root)
    b_current = materialize_workspace(record_b, project_root=project_root, turn_index=turn_index, side="b", state="current", destination=root / "agent_b" / "current", task_override=task_override, task_source_root=task_source_root)
    a_manifest = {
        "previous": a_previous.manifest,
        "current": a_current.manifest,
        "diff_available": bool(a_previous.manifest.get("available") and a_current.manifest.get("available")),
        "diff": _manifest_diff(a_previous.manifest, a_current.manifest),
    }
    b_manifest = {
        "previous": b_previous.manifest,
        "current": b_current.manifest,
        "diff_available": bool(b_previous.manifest.get("available") and b_current.manifest.get("available")),
        "diff": _manifest_diff(b_previous.manifest, b_current.manifest),
    }
    metadata = root / "metadata"
    metadata.mkdir(parents=True, exist_ok=True)
    manifest = {"schema_version": "arena.gandalf.workspace.v2", "turn_index": turn_index, "agent_a": a_manifest, "agent_b": b_manifest}
    (metadata / "turn_manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return root, a_manifest, b_current.root, b_manifest
