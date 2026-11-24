"""Load and validate the canonical, shared rubric for a trajectory task."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Iterable


class RubricError(ValueError):
    """A rubric is missing required fields or cannot be used safely."""


def rubric_digest(rubric: dict[str, Any]) -> str:
    canonical = json.dumps(
        rubric,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def validate_rubric(task_id: str, rubric: Any) -> dict[str, Any]:
    if not task_id:
        raise RubricError("rubric record is missing task.task_id")
    if not isinstance(rubric, dict):
        raise RubricError(f"{task_id}: rubrics must be a JSON object")
    if rubric.get("schema_version") != "turn_rubrics.v1":
        raise RubricError(f"{task_id}: unsupported rubric schema")

    turns = rubric.get("turns")
    if not isinstance(turns, list) or not turns:
        raise RubricError(f"{task_id}: rubric turns must be a non-empty array")

    turn_ids: set[int] = set()
    checkpoint_ids: set[str] = set()
    for turn in turns:
        if not isinstance(turn, dict):
            raise RubricError(f"{task_id}: each rubric turn must be an object")
        turn_index = turn.get("turn_index")
        if not isinstance(turn_index, int) or isinstance(turn_index, bool) or turn_index < 1:
            raise RubricError(f"{task_id}: invalid rubric turn_index")
        if turn_index in turn_ids:
            raise RubricError(f"{task_id}: duplicate rubric turn {turn_index}")
        turn_ids.add(turn_index)

        checkpoints = turn.get("checkpoints")
        if not isinstance(checkpoints, list) or not checkpoints:
            raise RubricError(f"{task_id}: turn {turn_index} has no checkpoints")
        for checkpoint in checkpoints:
            if not isinstance(checkpoint, dict):
                raise RubricError(f"{task_id}: checkpoint must be an object")
            checkpoint_id = checkpoint.get("id")
            if not isinstance(checkpoint_id, str) or not checkpoint_id.strip():
                raise RubricError(f"{task_id}: checkpoint is missing id")
            if checkpoint_id in checkpoint_ids:
                raise RubricError(f"{task_id}: duplicate checkpoint id {checkpoint_id}")
            if not isinstance(checkpoint.get("question"), str) or not checkpoint["question"].strip():
                raise RubricError(f"{task_id}: checkpoint {checkpoint_id} is missing question")
            checkpoint_ids.add(checkpoint_id)
    return rubric


class RubricCatalog:
    """Prefer an explicitly configured rubric; otherwise inspect embedded copies."""

    def __init__(self, path: Path | None = None):
        self.path = path.expanduser().resolve() if path is not None else None
        self._rubrics: dict[str, dict[str, Any]] = {}
        if self.path is not None:
            self.load()

    @staticmethod
    def _records(path: Path) -> Iterable[dict[str, Any]]:
        text = path.read_text(encoding="utf-8")
        if path.suffix.lower() == ".jsonl":
            for line_number, line in enumerate(text.splitlines(), 1):
                if not line.strip():
                    continue
                try:
                    record = json.loads(line)
                except json.JSONDecodeError as exc:
                    raise RubricError(f"{path}:{line_number}: {exc}") from exc
                if not isinstance(record, dict):
                    raise RubricError(f"{path}:{line_number}: record must be an object")
                yield record
            return

        payload = json.loads(text)
        records = payload if isinstance(payload, list) else [payload]
        for record in records:
            if not isinstance(record, dict):
                raise RubricError(f"{path}: record must be an object")
            yield record

    def load(self) -> None:
        if self.path is None:
            return
        rubrics: dict[str, dict[str, Any]] = {}
        for record in self._records(self.path):
            task = record.get("task")
            task_id = (
                str(task.get("task_id") or "")
                if isinstance(task, dict)
                else str(record.get("task_id") or "")
            )
            rubric = validate_rubric(task_id, record.get("rubrics"))
            previous = rubrics.get(task_id)
            if previous is not None and rubric_digest(previous) != rubric_digest(rubric):
                raise RubricError(f"{task_id}: conflicting rubrics in {self.path}")
            rubrics[task_id] = rubric
        if not rubrics:
            raise RubricError(f"no usable rubrics found in {self.path}")
        self._rubrics = rubrics

    def resolve(self, task_id: str, left_record: dict[str, Any], right_record: dict[str, Any]) -> dict[str, Any]:
        configured = self._rubrics.get(task_id)
        if configured is not None:
            return {
                "status": "available",
                "source": str(self.path),
                "sha256": rubric_digest(configured),
                "rubric": configured,
            }

        embedded: list[tuple[str, dict[str, Any]]] = []
        for side, record in (("left", left_record), ("right", right_record)):
            rubric = record.get("rubrics")
            if rubric is None:
                continue
            try:
                embedded.append((side, validate_rubric(task_id, rubric)))
            except RubricError as exc:
                return {"status": "invalid", "message": str(exc), "source": side, "rubric": None}

        if not embedded:
            message = "当前任务没有可用 Rubric，仍可正常查看轨迹。"
            if self.path is not None:
                message = "指定 Rubric 文件没有包含当前任务，仍可正常查看轨迹。"
            return {"status": "missing", "message": message, "rubric": None}

        if len(embedded) > 1 and rubric_digest(embedded[0][1]) != rubric_digest(embedded[1][1]):
            return {
                "status": "conflict",
                "message": "两个运行内嵌的 Rubric 不一致，请使用 --rubrics 指定同一份标准。",
                "rubric": None,
            }

        side, rubric = embedded[0]
        return {
            "status": "available",
            "source": f"trajectory:{side}",
            "sha256": rubric_digest(rubric),
            "rubric": rubric,
        }
