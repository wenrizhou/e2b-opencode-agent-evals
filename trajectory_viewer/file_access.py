"""Resolve run-scoped input, before, and after file versions safely."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

try:  # Support both package and standalone server execution.
    from .run_bundle import RunBundle, as_dict, as_list
except ImportError:  # pragma: no cover
    from run_bundle import RunBundle, as_dict, as_list


@dataclass(frozen=True)
class FileReference:
    logical_path: str
    local_path: Path
    source: str

    def read_bytes(self) -> bytes:
        return self.local_path.read_bytes()


class FileResolutionError(ValueError):
    pass


def _safe_relative(value: str) -> PurePosixPath:
    path = PurePosixPath(value)
    if path.is_absolute() or not path.parts or any(part in ("", ".", "..") for part in path.parts):
        raise FileResolutionError(f"unsafe file path: {value}")
    return path


def _existing_file(candidates: list[Path]) -> Path | None:
    for candidate in candidates:
        try:
            resolved = candidate.resolve()
        except OSError:
            continue
        if resolved.is_file():
            return resolved
    return None


class FileResolver:
    def __init__(self, bundle: RunBundle):
        self.bundle = bundle

    def _input_reference(self, logical_path: str) -> FileReference | None:
        rel = _safe_relative(logical_path)
        task_id = _safe_relative(self.bundle.task_id) if self.bundle.task_id else None
        source_dir = self.bundle.source_path.parent
        task_parts = task_id.parts if task_id else ()
        candidates = [
            self.bundle.project_root.joinpath("task_assets", *task_parts, *rel.parts),
            source_dir.joinpath("task_assets", *task_parts, *rel.parts),
            source_dir.joinpath("task_assets", *rel.parts),
            source_dir.parent.joinpath("task_assets", *task_parts, *rel.parts),
        ]
        found = _existing_file(candidates)
        return FileReference(logical_path, found, "task_assets") if found else None

    def _snapshot_reference(
        self,
        turn_idx: int,
        logical_path: str,
    ) -> FileReference | None:
        log = self.bundle.turn_log(turn_idx)
        snapshot = as_dict(log.get("workspace_snapshot"))
        for item in as_list(snapshot.get("files")):
            if not isinstance(item, dict) or str(item.get("path")) != logical_path:
                continue
            stored = str(item.get("snapshot_path") or "")
            candidates: list[Path] = []
            if stored:
                stored_rel = _safe_relative(stored)
                candidates.extend(
                    [
                        self.bundle.project_root.joinpath(*stored_rel.parts),
                        self.bundle.source_path.parent.joinpath(*stored_rel.parts),
                    ]
                )
            prefix = self.bundle.source_path.name
            for suffix in (".trajectory.json", ".failure.json", ".json"):
                if prefix.endswith(suffix):
                    prefix = prefix[: -len(suffix)]
                    break
            rel = _safe_relative(logical_path)
            candidates.extend(
                [
                    self.bundle.source_path.parent
                    / f"{prefix}.snapshots"
                    / f"turn_{turn_idx:03d}"
                    / Path(*rel.parts),
                    self.bundle.source_path.parent
                    / "snapshots"
                    / f"turn_{turn_idx:03d}"
                    / Path(*rel.parts),
                ]
            )
            found = _existing_file(candidates)
            return FileReference(logical_path, found, f"snapshot:turn_{turn_idx:03d}") if found else None
        return None

    def _latest_snapshot_idx(self, turn_idx: int) -> int | None:
        candidates = [
            int(log.get("idx") or 0)
            for log in self.bundle.turn_logs
            if int(log.get("idx") or 0) <= turn_idx and as_dict(log.get("workspace_snapshot"))
        ]
        return max(candidates) if candidates else None

    def _attached_between(self, logical_path: str, start_exclusive: int, end_inclusive: int) -> bool:
        for turn in self.bundle.turns:
            idx = int(turn.get("idx") or 0)
            if start_exclusive < idx <= end_inclusive and logical_path in {
                str(path) for path in as_list(turn.get("attachments"))
            }:
                return True
        return False

    def _is_initial_input(self, logical_path: str) -> bool:
        workspace_paths = {
            str(item.get("path"))
            for item in as_list(self.bundle.task.get("workspace_files"))
            if isinstance(item, dict) and item.get("path")
        }
        attachment_paths = {
            str(path)
            for turn in self.bundle.turns
            for path in as_list(turn.get("attachments"))
        }
        return logical_path in workspace_paths - attachment_paths

    def resolve_input(self, logical_path: str) -> FileReference | None:
        return self._input_reference(logical_path)

    def resolve_state(self, turn_idx: int, logical_path: str) -> FileReference | None:
        latest_idx = self._latest_snapshot_idx(turn_idx)
        if latest_idx is not None:
            if self._attached_between(logical_path, latest_idx, turn_idx):
                return self._input_reference(logical_path)
            return self._snapshot_reference(latest_idx, logical_path)

        if self._is_initial_input(logical_path) or self._attached_between(logical_path, 0, turn_idx):
            return self._input_reference(logical_path)
        return self._legacy_artifact(logical_path, turn_idx)

    def resolve_before(self, turn_idx: int, logical_path: str) -> FileReference | None:
        current_turn = self.bundle.turn(turn_idx)
        if logical_path in {str(path) for path in as_list(current_turn.get("attachments"))}:
            return self._input_reference(logical_path)
        return self.resolve_state(turn_idx - 1, logical_path)

    def resolve_after(self, turn_idx: int, logical_path: str) -> FileReference | None:
        return self.resolve_state(turn_idx, logical_path)

    def _legacy_artifact(self, logical_path: str, turn_idx: int) -> FileReference | None:
        if turn_idx != max((int(item.get("idx") or 0) for item in self.bundle.turns), default=turn_idx):
            return None
        stored = as_dict(self.bundle.record.get("artifacts")).get(logical_path)
        if not isinstance(stored, str):
            return None
        candidates: list[Path] = []
        try:
            rel = _safe_relative(stored)
            candidates.extend(
                [
                    self.bundle.project_root.joinpath(*rel.parts),
                    self.bundle.source_path.parent.joinpath(*rel.parts),
                ]
            )
        except FileResolutionError:
            pass
        prefix = self.bundle.source_path.name.replace(".trajectory.json", "")
        logical = _safe_relative(logical_path)
        candidates.append(
            self.bundle.source_path.parent / f"{prefix}.artifacts" / Path(*logical.parts)
        )
        found = _existing_file(candidates)
        return FileReference(logical_path, found, "artifact") if found else None

    def resolve(self, turn_idx: int, logical_path: str, version: str) -> FileReference | None:
        if version == "input":
            return self.resolve_input(logical_path)
        if version == "before":
            return self.resolve_before(turn_idx, logical_path)
        if version == "after":
            return self.resolve_after(turn_idx, logical_path)
        raise FileResolutionError(f"unknown file version: {version}")
