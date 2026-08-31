"""Validate completed reviews and persist immutable, append-only revisions."""

from __future__ import annotations

import hashlib
import json
import os
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

try:  # The viewer primarily targets macOS and Linux; retain a Windows fallback.
    import fcntl
except ImportError:  # pragma: no cover - platform dependent
    fcntl = None  # type: ignore[assignment]


CHECKPOINT_VALUES = frozenset({"yes", "no", "unknown"})
VERDICT_VALUES = frozenset({"a_better", "b_better", "both_good", "both_bad"})


class AnnotationError(ValueError):
    """A submitted review is incomplete or no longer matches its rubric."""


def _record_digest(entry: Any) -> str:
    return hashlib.sha256(entry.raw_text.encode("utf-8")).hexdigest()


def comparison_identity(task_id: str, left_entry: Any, right_entry: Any) -> str:
    source = "\0".join(
        [task_id, left_entry.entry_id, _record_digest(left_entry), right_entry.entry_id, _record_digest(right_entry)]
    )
    return f"cmp_{hashlib.sha256(source.encode('utf-8')).hexdigest()[:24]}"


def public_annotation(record: dict[str, Any] | None) -> dict[str, Any] | None:
    if record is None:
        return None
    rubric = record.get("rubric")
    return {
        "annotation_id": record.get("annotation_id"),
        "comparison_id": record.get("comparison_id"),
        "revision": record.get("revision"),
        "status": record.get("status"),
        "reviewer_id": record.get("reviewer_id") or "",
        "rubric_sha256": rubric.get("sha256") if isinstance(rubric, dict) else None,
        "turns": record.get("turns") or [],
        "overall_verdict": record.get("overall_verdict"),
        "confirmed_at": record.get("confirmed_at"),
    }


class AnnotationStore:
    """An append-only JSONL file whose latest comparison revision is authoritative."""

    def __init__(self, path: Path):
        self.path = path.expanduser().resolve()
        self._lock = threading.RLock()
        self._latest: dict[str, dict[str, Any]] = {}
        self._signature: tuple[int, int] | None = None
        self.refresh()

    def _read_records(self, handle: Any) -> dict[str, dict[str, Any]]:
        handle.seek(0)
        latest: dict[str, dict[str, Any]] = {}
        for line_number, line in enumerate(handle, 1):
            if not line.strip():
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError as exc:
                raise AnnotationError(f"{self.path}:{line_number}: invalid annotation JSON") from exc
            if not isinstance(record, dict) or not isinstance(record.get("comparison_id"), str):
                raise AnnotationError(f"{self.path}:{line_number}: invalid annotation record")
            comparison_id = record["comparison_id"]
            previous = latest.get(comparison_id)
            revision = record.get("revision")
            if not isinstance(revision, int) or isinstance(revision, bool) or revision < 1:
                raise AnnotationError(f"{self.path}:{line_number}: invalid revision")
            if previous is None or revision > previous["revision"]:
                latest[comparison_id] = record
        return latest

    def refresh(self) -> None:
        with self._lock:
            if not self.path.exists():
                self._latest = {}
                self._signature = None
                return
            stat = self.path.stat()
            signature = (stat.st_mtime_ns, stat.st_size)
            if signature == self._signature:
                return
            with self.path.open("r", encoding="utf-8") as handle:
                self._latest = self._read_records(handle)
            self._signature = signature

    def latest(self, comparison_id: str) -> dict[str, Any] | None:
        self.refresh()
        with self._lock:
            return self._latest.get(comparison_id)

    def task_statuses(self) -> dict[str, dict[str, Any]]:
        self.refresh()
        statuses: dict[str, dict[str, Any]] = {}
        with self._lock:
            for comparison_id, record in self._latest.items():
                if record.get("status") != "confirmed":
                    continue
                task_id = str(record.get("task_id") or "")
                if not task_id:
                    continue
                item = statuses.setdefault(task_id, {"confirmed_pairs": 0, "comparison_ids": []})
                item["confirmed_pairs"] += 1
                item["comparison_ids"].append(comparison_id)
        return statuses

    @staticmethod
    def _validated_turns(
        submission: dict[str, Any],
        comparison: dict[str, Any],
        rubric_payload: dict[str, Any],
    ) -> list[dict[str, Any]]:
        rubric = rubric_payload.get("rubric")
        if rubric_payload.get("status") != "available" or not isinstance(rubric, dict):
            raise AnnotationError("当前任务没有可用的统一 Rubric，不能确认标注。")
        if submission.get("rubric_sha256") != rubric_payload.get("sha256"):
            raise AnnotationError("Rubric 已变化，请刷新页面后重新核对。")

        submitted_turns = submission.get("turns")
        if not isinstance(submitted_turns, list):
            raise AnnotationError("必须提交所有轮次的标注结果。")
        submitted_by_idx: dict[int, dict[str, Any]] = {}
        for turn in submitted_turns:
            if not isinstance(turn, dict):
                raise AnnotationError("轮次标注格式错误。")
            turn_index = turn.get("turn_index")
            if not isinstance(turn_index, int) or isinstance(turn_index, bool):
                raise AnnotationError("轮次编号格式错误。")
            if turn_index in submitted_by_idx:
                raise AnnotationError(f"第 {turn_index} 轮标注重复。")
            submitted_by_idx[turn_index] = turn

        comparison_turns = {turn["idx"]: turn for turn in comparison.get("turns", [])}
        rubric_turns = {turn["turn_index"]: turn for turn in rubric.get("turns", [])}
        if set(comparison_turns) != set(rubric_turns):
            raise AnnotationError("轨迹轮次与 Rubric 轮次不一致，不能确认标注。")
        if set(submitted_by_idx) != set(rubric_turns):
            raise AnnotationError("请先完成每一轮 Rubric 检查和单轮判定。")

        validated: list[dict[str, Any]] = []
        for turn_index in sorted(rubric_turns):
            expected_turn = rubric_turns[turn_index]
            actual_turn = comparison_turns[turn_index]
            submitted = submitted_by_idx[turn_index]
            verdict = submitted.get("turn_verdict")
            if verdict not in VERDICT_VALUES:
                raise AnnotationError(f"请先完成第 {turn_index} 轮的轨迹判定。")
            results = submitted.get("rubric_results")
            if not isinstance(results, list):
                raise AnnotationError(f"第 {turn_index} 轮缺少 Rubric 检查结果。")
            by_id: dict[str, dict[str, Any]] = {}
            for result in results:
                if not isinstance(result, dict) or not isinstance(result.get("checkpoint_id"), str):
                    raise AnnotationError(f"第 {turn_index} 轮检查项格式错误。")
                checkpoint_id = result["checkpoint_id"]
                if checkpoint_id in by_id:
                    raise AnnotationError(f"第 {turn_index} 轮检查项重复：{checkpoint_id}")
                by_id[checkpoint_id] = result

            expected_ids = [checkpoint["id"] for checkpoint in expected_turn["checkpoints"]]
            if set(by_id) != set(expected_ids):
                raise AnnotationError(f"请完成第 {turn_index} 轮所有 Rubric 检查项。")
            normalized = []
            for checkpoint_id in expected_ids:
                result = by_id[checkpoint_id]
                left = result.get("a")
                right = result.get("b")
                if left not in CHECKPOINT_VALUES or right not in CHECKPOINT_VALUES:
                    raise AnnotationError(f"第 {turn_index} 轮检查项必须分别选择 yes、no 或 unknown。")
                normalized.append({"checkpoint_id": checkpoint_id, "a": left, "b": right})
            validated.append(
                {
                    "turn_index": turn_index,
                    "user_query": actual_turn.get("user_query") or "",
                    "assistant": {
                        "a": actual_turn.get("assistant", {}).get("left") or "",
                        "b": actual_turn.get("assistant", {}).get("right") or "",
                    },
                    "rubric_results": normalized,
                    "turn_verdict": verdict,
                }
            )
        return validated

    def confirm(
        self,
        submission: dict[str, Any],
        *,
        comparison: dict[str, Any],
        rubric_payload: dict[str, Any],
        left_entry: Any,
        right_entry: Any,
    ) -> dict[str, Any]:
        if not isinstance(submission, dict):
            raise AnnotationError("标注提交必须是 JSON 对象。")
        overall = submission.get("overall_verdict")
        if overall not in VERDICT_VALUES:
            raise AnnotationError("请选择整条轨迹的最终判定。")
        validated_turns = self._validated_turns(submission, comparison, rubric_payload)
        task_id = comparison["task_id"]
        comparison_id = comparison_identity(task_id, left_entry, right_entry)
        reviewer = submission.get("reviewer_id") or ""
        if not isinstance(reviewer, str) or len(reviewer) > 120:
            raise AnnotationError("标注人员名称格式错误。")

        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a+", encoding="utf-8") as handle:
                if fcntl is not None:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
                try:
                    latest = self._read_records(handle)
                    previous = latest.get(comparison_id)
                    revision = int(previous["revision"]) + 1 if previous else 1
                    confirmed_at = datetime.now().astimezone().isoformat()
                    runs = {}
                    for side, entry in (("a", left_entry), ("b", right_entry)):
                        model = entry.record.get("model")
                        model = model if isinstance(model, dict) else {}
                        runs[side] = {
                            "run_id": entry.entry_id,
                            "model_id": model.get("model_id") or "unknown",
                            "provider_id": model.get("provider_id"),
                            "source_path": str(entry.source_path),
                            "source_line": entry.summary.get("source_line"),
                            "trajectory_sha256": _record_digest(entry),
                        }

                    record = {
                        "schema_version": "trajectory_pair_annotation.v1",
                        "annotation_id": f"{comparison_id}.r{revision}",
                        "comparison_id": comparison_id,
                        "revision": revision,
                        "status": "confirmed",
                        "reviewer_id": reviewer.strip(),
                        "task_id": task_id,
                        "original_query": validated_turns[0]["user_query"] if validated_turns else "",
                        "rubric": {
                            "schema_version": rubric_payload["rubric"].get("schema_version"),
                            "sha256": rubric_payload["sha256"],
                            "source": rubric_payload.get("source"),
                            "snapshot": rubric_payload["rubric"],
                        },
                        "runs": runs,
                        "turns": validated_turns,
                        "overall_verdict": overall,
                        "trajectory_snapshots": {"a": left_entry.record, "b": right_entry.record},
                        "confirmed_at": confirmed_at,
                    }
                    if previous is not None:
                        record["supersedes_revision"] = previous["revision"]
                    handle.seek(0, os.SEEK_END)
                    handle.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")
                    handle.flush()
                    os.fsync(handle.fileno())
                    latest[comparison_id] = record
                    self._latest = latest
                    stat = os.fstat(handle.fileno())
                    self._signature = (stat.st_mtime_ns, stat.st_size)
                    return record
                finally:
                    if fcntl is not None:
                        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

