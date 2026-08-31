"""Run-local metadata for comparing independent trajectory captures."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any


def as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def as_list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


@dataclass(frozen=True)
class RunBundle:
    """A trajectory and the files that belong to that exact run."""

    run_id: str
    record: dict[str, Any]
    summary: dict[str, Any]
    source_path: Path
    project_root: Path

    @property
    def task(self) -> dict[str, Any]:
        return as_dict(self.record.get("task"))

    @property
    def task_id(self) -> str:
        return str(self.task.get("task_id") or "")

    @property
    def model_id(self) -> str:
        return str(as_dict(self.record.get("model")).get("model_id") or "unknown")

    @property
    def turns(self) -> list[dict[str, Any]]:
        return [item for item in as_list(self.task.get("turns")) if isinstance(item, dict)]

    @property
    def turn_logs(self) -> list[dict[str, Any]]:
        return [item for item in as_list(self.record.get("turn_logs")) if isinstance(item, dict)]

    def turn(self, turn_idx: int) -> dict[str, Any]:
        return next((item for item in self.turns if int(item.get("idx") or 0) == turn_idx), {})

    def turn_log(self, turn_idx: int) -> dict[str, Any]:
        return next(
            (item for item in self.turn_logs if int(item.get("idx") or 0) == turn_idx),
            {},
        )

