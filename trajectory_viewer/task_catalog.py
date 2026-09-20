"""Load standalone sandbox task definitions for read-only browsing."""

from __future__ import annotations

import hashlib
import json
import threading
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any, Iterable


class TaskCatalogError(ValueError):
    pass


@dataclass(frozen=True)
class TaskEntry:
    entry_id: str
    record: dict[str, Any]
    source_path: Path
    line_number: int


@dataclass(frozen=True)
class TaskFileReference:
    logical_path: str
    local_path: Path
    expected_sha256: str | None
    actual_sha256: str

    def read_bytes(self) -> bytes:
        return self.local_path.read_bytes()


def _as_list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _safe_relative(value: str) -> PurePosixPath:
    path = PurePosixPath(value)
    if path.is_absolute() or not path.parts or any(part in ("", ".", "..") for part in path.parts):
        raise TaskCatalogError(f"unsafe task file path: {value}")
    return path


class TaskCatalog:
    def __init__(self, paths: Iterable[Path] | None = None, *, project_root: Path):
        self.paths = tuple(Path(path).expanduser().resolve() for path in (paths or ()))
        self.project_root = project_root.expanduser().resolve()
        self._entries: list[TaskEntry] = []
        self._by_id: dict[str, TaskEntry] = {}
        self._errors: list[dict[str, Any]] = []
        self._loaded_at = ""
        self._signature: tuple[tuple[str, int, int], ...] = ()
        self._lock = threading.RLock()
        self.load()

    @staticmethod
    def _records(path: Path) -> Iterable[tuple[int, Any]]:
        if path.suffix.lower() == ".jsonl":
            with path.open("r", encoding="utf-8") as handle:
                for line_number, line in enumerate(handle, 1):
                    if not line.strip():
                        continue
                    try:
                        yield line_number, json.loads(line)
                    except json.JSONDecodeError as exc:
                        yield line_number, exc
            return

        payload = json.loads(path.read_text(encoding="utf-8"))
        records = payload if isinstance(payload, list) else [payload]
        for line_number, record in enumerate(records, 1):
            yield line_number, record

    def _file_signature(self) -> tuple[tuple[str, int, int], ...]:
        signature = []
        for path in self.paths:
            stat = path.stat()
            signature.append((str(path), stat.st_mtime_ns, stat.st_size))
        return tuple(signature)

    @staticmethod
    def _validate(record: Any) -> dict[str, Any]:
        if not isinstance(record, dict):
            raise TaskCatalogError("top-level task record must be a JSON object")
        if record.get("schema_version") != "sandbox_task.v1":
            raise TaskCatalogError("unsupported task schema")
        if not isinstance(record.get("task_id"), str) or not record["task_id"].strip():
            raise TaskCatalogError("task record is missing task_id")
        turns = record.get("turns")
        if not isinstance(turns, list) or not turns:
            raise TaskCatalogError(f"{record['task_id']}: turns must be a non-empty array")
        return record

    def load(self) -> None:
        entries: list[TaskEntry] = []
        errors: list[dict[str, Any]] = []
        for path in self.paths:
            if not path.is_file():
                raise FileNotFoundError(path)
            try:
                for line_number, value in self._records(path):
                    if isinstance(value, json.JSONDecodeError):
                        errors.append({
                            "source_name": path.name,
                            "source_line": line_number,
                            "error": str(value),
                        })
                        continue
                    try:
                        record = self._validate(value)
                    except TaskCatalogError as exc:
                        errors.append({
                            "source_name": path.name,
                            "source_line": line_number,
                            "error": str(exc),
                        })
                        continue
                    identity = f"{path}\0{line_number}".encode("utf-8")
                    entry_id = f"q_{hashlib.sha256(identity).hexdigest()[:16]}"
                    entries.append(TaskEntry(entry_id, record, path, line_number))
            except (OSError, json.JSONDecodeError) as exc:
                errors.append({"source_name": path.name, "source_line": None, "error": str(exc)})

        if not entries and errors and self.paths:
            joined = "; ".join(f"{item['source_name']}: {item['error']}" for item in errors)
            raise TaskCatalogError(f"no valid task records found: {joined}")

        with self._lock:
            self._entries = entries
            self._by_id = {entry.entry_id: entry for entry in entries}
            self._errors = errors
            self._loaded_at = datetime.now().astimezone().isoformat()
            self._signature = self._file_signature()

    def refresh_if_changed(self) -> bool:
        try:
            signature = self._file_signature()
        except OSError:
            return False
        with self._lock:
            if signature == self._signature:
                return False
        self.load()
        return True

    @staticmethod
    def _summary(entry: TaskEntry) -> dict[str, Any]:
        record = entry.record
        turns = [turn for turn in _as_list(record.get("turns")) if isinstance(turn, dict)]
        workspace_files = [item for item in _as_list(record.get("workspace_files")) if isinstance(item, dict)]
        first_query = str(turns[0].get("user_message") or "") if turns else ""
        return {
            "id": entry.entry_id,
            "task_id": record["task_id"],
            "title": record["task_id"],
            "first_user_message": first_query,
            "turn_count": len(turns),
            "input_file_count": len(workspace_files),
            "expected_artifact_count": len(_as_list(record.get("expected_artifacts"))),
            "source_name": entry.source_path.name,
            "source_line": entry.line_number,
        }

    def listing(self) -> dict[str, Any]:
        with self._lock:
            return {
                "items": [self._summary(entry) for entry in self._entries],
                "meta": {
                    "count": len(self._entries),
                    "sources": [str(path) for path in self.paths],
                    "loaded_at": self._loaded_at,
                    "load_errors": list(self._errors),
                },
            }

    def get(self, entry_id: str) -> TaskEntry | None:
        with self._lock:
            return self._by_id.get(entry_id)

    def detail(self, entry_id: str) -> dict[str, Any] | None:
        entry = self.get(entry_id)
        if entry is None:
            return None
        rubrics = entry.record.get("rubrics")
        return {
            **self._summary(entry),
            "schema_version": entry.record.get("schema_version"),
            "turns": _as_list(entry.record.get("turns")),
            "workspace_files": _as_list(entry.record.get("workspace_files")),
            "expected_artifacts": _as_list(entry.record.get("expected_artifacts")),
            "rubrics": rubrics if isinstance(rubrics, dict) else None,
            "run_status": "not_run",
        }

    def resolve_file(self, entry_id: str, logical_path: str) -> TaskFileReference | None:
        entry = self.get(entry_id)
        if entry is None:
            return None
        logical = _safe_relative(logical_path)
        file_record = next(
            (
                item
                for item in _as_list(entry.record.get("workspace_files"))
                if isinstance(item, dict) and str(item.get("path") or "") == logical_path
            ),
            None,
        )
        if file_record is None:
            raise TaskCatalogError(f"task input file is not declared: {logical_path}")

        stored = str(file_record.get("source_path") or "")
        source = _safe_relative(stored) if stored else PurePosixPath(
            "task_assets", str(entry.record["task_id"]), *logical.parts
        )
        search_roots = (entry.source_path.parent.resolve(), self.project_root)
        candidate = None
        for root in search_roots:
            located = root.joinpath(*source.parts).resolve()
            try:
                located.relative_to(root)
            except ValueError as exc:
                raise TaskCatalogError(
                    f"unsafe task file path: {stored or logical_path}"
                ) from exc
            if located.is_file():
                candidate = located
                break
        if candidate is None:
            return None
        data = candidate.read_bytes()
        actual = hashlib.sha256(data).hexdigest()
        expected = str(file_record.get("sha256") or "") or None
        return TaskFileReference(logical_path, candidate, expected, actual)
