#!/usr/bin/env python3
"""Portable trajectory comparison viewer with separately persisted reviews.

The server intentionally uses only the Python standard library so the complete
``trajectory_viewer/`` directory can be copied to another machine and started
without installing dependencies.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import mimetypes
import re
import threading
import webbrowser
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import parse_qs, urlencode, urlparse

try:
    from .annotation_store import AnnotationError, AnnotationStore, comparison_identity, public_annotation
    from .battle_results import (
        BattleResultCatalog,
        BattleResultError,
        HumanAnnotationCatalog,
        HumanAnnotationError,
    )
    from .browse import TRAJECTORY_SCHEMA, build_browse_items
    from .comparison import build_comparison, build_run_view, build_task_groups
    from .file_access import FileResolutionError, FileResolver
    from .file_diff import side_by_side_rows
    from .file_preview import extract_text_details, preview_payload
    from .rubric_catalog import RubricCatalog, RubricError
    from .run_bundle import RunBundle
    from .task_catalog import TaskCatalog, TaskCatalogError
except ImportError:  # Support ``python3 server.py`` from trajectory_viewer/.
    from annotation_store import AnnotationError, AnnotationStore, comparison_identity, public_annotation
    from battle_results import (
        BattleResultCatalog,
        BattleResultError,
        HumanAnnotationCatalog,
        HumanAnnotationError,
    )
    from browse import TRAJECTORY_SCHEMA, build_browse_items
    from comparison import build_comparison, build_run_view, build_task_groups
    from file_access import FileResolutionError, FileResolver
    from file_diff import side_by_side_rows
    from file_preview import extract_text_details, preview_payload
    from rubric_catalog import RubricCatalog, RubricError
    from run_bundle import RunBundle
    from task_catalog import TaskCatalog, TaskCatalogError


ROOT = Path(__file__).resolve().parent
DEFAULT_WEB_ROOT = ROOT / "web"
DEFAULT_DATA_ROOT = ROOT / "data"
DEFAULT_SAMPLE_TRAJECTORY_DIR = (
    ROOT.parent / "data" / "10_viewer_samples"
)
DEFAULT_ANNOTATION_PATH = ROOT / "annotations" / "trajectory_pair_annotations.jsonl"
DEFAULT_PROJECT_RUBRIC_PATH = (
    ROOT.parent
    / "data"
    / "09_eval_trajectories"
    / "trajectories_education_20260824_162127_5_with_rubrics.jsonl"
)


def default_trajectory_data_root() -> Path:
    """Prefer local drop-in files, then the ignored repo sample folder."""
    local_files = [*DEFAULT_DATA_ROOT.glob("*.jsonl"), *DEFAULT_DATA_ROOT.glob("*.json")]
    if local_files:
        return DEFAULT_DATA_ROOT
    sample_files = [
        *DEFAULT_SAMPLE_TRAJECTORY_DIR.glob("*.jsonl"),
        *DEFAULT_SAMPLE_TRAJECTORY_DIR.glob("*.json"),
    ]
    if sample_files:
        return DEFAULT_SAMPLE_TRAJECTORY_DIR
    return DEFAULT_DATA_ROOT


TASK_TITLES = {
    "funcdex_meeting_minutes_actions_001_zh": "会议行动项",
    "funcdex_research_due_diligence_report_002_zh": "研究尽调报告",
    "funcdex_data_logistics_exception_report_003_zh": "物流异常报告",
    "funcdex_docs_api_spec_version_history_004_zh": "API 版本历史",
    "funcdex_project_budget_plan_change_005_zh": "预算计划变更",
    "funcdex_internal_policy_approval_supplement_006_zh": "政策审批补充",
    "funcdex_automation_monthly_backup_007_zh": "月度备份",
    "funcdex_presentation_design_review_versions_008_zh": "演示评审",
    "funcdex_external_email_schedule_revision_009_zh": "外部邮件排期",
    "funcdex_hr_candidate_interview_coordination_010_zh": "候选人面试",
    "funcdex_translation_localization_crossfile_011_zh": "日语本地化",
    "funcdex_management_vc_decision_review_012_zh": "投资决策复盘",
}


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _display_title(task_id: str) -> str:
    if task_id in TASK_TITLES:
        return TASK_TITLES[task_id]
    value = re.sub(r"^funcdex_", "", task_id)
    value = re.sub(r"_\d+_(?:zh|en)$", "", value)
    value = value.replace("_", " ").strip()
    return value or task_id or "未命名轨迹"


def _first_user_message(record: dict[str, Any]) -> str:
    task_turns = _list(_dict(record.get("task")).get("turns"))
    for turn in task_turns:
        if isinstance(turn, dict) and turn.get("user_message"):
            return str(turn["user_message"])
    for message in _list(record.get("messages")):
        info = _dict(_dict(message).get("info"))
        if info.get("role") != "user":
            continue
        text = "\n".join(
            str(_dict(part).get("text") or "")
            for part in _list(_dict(message).get("parts"))
            if _dict(part).get("type") == "text"
        ).strip()
        if text:
            return text
    return ""


def _duration_seconds(record: dict[str, Any]) -> float:
    total = 0.0
    for turn in _list(record.get("turn_logs")):
        value = _dict(turn).get("elapsed_s")
        if isinstance(value, (int, float)):
            total += float(value)
    return round(total, 3)


def _event_stats(record: dict[str, Any]) -> dict[str, Any]:
    messages = _list(record.get("messages"))
    part_counts: Counter[str] = Counter()
    tool_counts: Counter[str] = Counter()
    tool_errors = 0
    part_total = 0

    for message in messages:
        for part in _list(_dict(message).get("parts")):
            body = _dict(part)
            part_type = str(body.get("type") or "unknown")
            part_counts[part_type] += 1
            part_total += 1
            if part_type != "tool":
                continue
            tool_counts[str(body.get("tool") or "unknown")] += 1
            if _dict(body.get("state")).get("status") == "error":
                tool_errors += 1

    return {
        "message_count": len(messages),
        "part_count": part_total,
        "part_counts": dict(sorted(part_counts.items())),
        "tool_call_count": sum(tool_counts.values()),
        "tool_error_count": tool_errors,
        "tool_counts": dict(tool_counts.most_common()),
    }


def build_summary(
    record: dict[str, Any],
    *,
    entry_id: str,
    source_name: str,
    line_number: int,
    record_bytes: int,
) -> dict[str, Any]:
    task = _dict(record.get("task"))
    model = _dict(record.get("model"))
    sandbox = _dict(record.get("sandbox"))
    expected = _list(task.get("expected_artifacts"))
    expected_check = _dict(record.get("expected_check"))
    artifacts = _dict(record.get("artifacts"))
    turn_logs = _list(record.get("turn_logs"))
    task_turns = _list(task.get("turns"))
    stats = _event_stats(record)
    task_id = str(task.get("task_id") or "")
    matched = sum(1 for path in expected if expected_check.get(str(path)) is True)
    redaction = _dict(record.get("redaction"))

    return {
        "id": entry_id,
        "schema_version": record.get("schema_version"),
        "title": _display_title(task_id),
        "task_id": task_id,
        "model_provider": model.get("provider_id"),
        "model_id": model.get("model_id"),
        "run_status": record.get("run_status") or "unknown",
        "captured_at": record.get("captured_at"),
        "sandbox_id": sandbox.get("sandbox_id"),
        "artifact_complete": record.get("artifact_complete"),
        "expected_count": len(expected),
        "expected_matched": matched,
        "artifact_count": len(artifacts),
        "turn_count": len(task_turns) if task_turns else len(turn_logs),
        "turn_log_count": len(turn_logs),
        "duration_s": _duration_seconds(record),
        "first_user_message": _first_user_message(record),
        "redaction_applied": redaction.get("applied") is True,
        "source_name": source_name,
        "source_line": line_number,
        "record_bytes": record_bytes,
        **stats,
    }


@dataclass(frozen=True)
class TrajectoryEntry:
    entry_id: str
    record: dict[str, Any]
    raw_text: str
    summary: dict[str, Any]
    source_path: Path


class TrajectoryStore:
    """Thread-safe in-memory index over JSON/JSONL trajectory files.

    A directory-backed store discovers files again on every refresh, so files
    copied into ``data/`` after startup become visible without restarting the
    process. Explicit ``paths`` remain supported for one-off viewing.
    """

    def __init__(
        self,
        paths: Iterable[Path] | None = None,
        *,
        data_root: Path | None = None,
    ):
        configured_paths = tuple(Path(path).expanduser().resolve() for path in (paths or ()))
        if configured_paths and data_root is not None:
            raise ValueError("use either paths or data_root, not both")
        self.data_root = data_root.expanduser().resolve() if data_root is not None else None
        self._configured_paths = configured_paths
        self.paths: tuple[Path, ...] = ()
        self._lock = threading.RLock()
        self._reload_lock = threading.Lock()
        self._entries: list[TrajectoryEntry] = []
        self._by_id: dict[str, TrajectoryEntry] = {}
        self._errors: list[dict[str, Any]] = []
        self._loaded_at = ""
        self._signature: tuple[tuple[str, int, int], ...] = ()
        self._revision = 0
        self._refresh_error: str | None = None
        self.load()

    def _discover_paths(self) -> tuple[Path, ...]:
        if self.data_root is None:
            return self._configured_paths
        candidates = [*self.data_root.glob("*.jsonl"), *self.data_root.glob("*.json")]
        return tuple(sorted((path.resolve() for path in candidates if path.is_file()), key=str))

    @staticmethod
    def _file_signature(paths: Iterable[Path]) -> tuple[tuple[str, int, int], ...]:
        signature = []
        for path in paths:
            stat = path.stat()
            signature.append((str(path), stat.st_mtime_ns, stat.st_size))
        return tuple(signature)

    def _iter_records(self, path: Path) -> Iterable[tuple[int, str]]:
        text = path.read_text(encoding="utf-8")
        if path.suffix.lower() == ".jsonl":
            for line_number, line in enumerate(text.splitlines(), 1):
                if line.strip():
                    yield line_number, line
            return

        data = json.loads(text)
        if isinstance(data, list):
            for line_number, value in enumerate(data, 1):
                yield line_number, json.dumps(value, ensure_ascii=False)
        else:
            yield 1, json.dumps(data, ensure_ascii=False)

    def load(self) -> None:
        entries: list[TrajectoryEntry] = []
        errors: list[dict[str, Any]] = []
        paths = self._discover_paths()

        for path in paths:
            if not path.is_file():
                raise FileNotFoundError(path)
            try:
                records = self._iter_records(path)
                for line_number, raw_text in records:
                    try:
                        record = json.loads(raw_text)
                        if not isinstance(record, dict):
                            raise ValueError("top-level record must be a JSON object")
                    except (json.JSONDecodeError, ValueError) as exc:
                        errors.append(
                            {
                                "source_name": path.name,
                                "source_line": line_number,
                                "error": str(exc),
                            }
                        )
                        continue

                    source_identity = str(path)
                    if self.data_root is not None:
                        source_identity = str(path.relative_to(self.data_root))
                    identity = f"{source_identity}\0{line_number}".encode("utf-8")
                    entry_id = f"t_{hashlib.sha256(identity).hexdigest()[:16]}"
                    summary = build_summary(
                        record,
                        entry_id=entry_id,
                        source_name=path.name,
                        line_number=line_number,
                        record_bytes=len(raw_text.encode("utf-8")),
                    )
                    entries.append(TrajectoryEntry(entry_id, record, raw_text, summary, path))
            except (OSError, json.JSONDecodeError, ValueError) as exc:
                errors.append({"source_name": path.name, "source_line": None, "error": str(exc)})

        if not entries and errors and self.data_root is None:
            joined = "; ".join(f"{item['source_name']}: {item['error']}" for item in errors)
            raise ValueError(f"no valid trajectory records found: {joined}")

        signature = self._file_signature(paths)
        with self._lock:
            self.paths = paths
            self._entries = entries
            self._by_id = {entry.entry_id: entry for entry in entries}
            self._errors = errors
            self._loaded_at = datetime.now().astimezone().isoformat()
            self._signature = signature
            self._revision += 1
            self._refresh_error = None

    def refresh_if_changed(self) -> bool:
        """Reload only when the discovered files, mtimes, or sizes changed."""

        try:
            paths = self._discover_paths()
            signature = self._file_signature(paths)
        except OSError as exc:
            with self._lock:
                self._refresh_error = str(exc)
            return False
        with self._lock:
            if signature == self._signature:
                return False

        with self._reload_lock:
            try:
                paths = self._discover_paths()
                signature = self._file_signature(paths)
                with self._lock:
                    if signature == self._signature:
                        return False
                self.load()
            except (OSError, ValueError) as exc:
                with self._lock:
                    self._refresh_error = str(exc)
                return False
        return True

    def listing(self) -> dict[str, Any]:
        with self._lock:
            schema_counts = Counter(str(entry.record.get("schema_version") or "unknown") for entry in self._entries)
            return {
                "meta": {
                    "count": len(self._entries),
                    "sources": [str(path) for path in self.paths],
                    "source_names": [path.name for path in self.paths],
                    "loaded_at": self._loaded_at,
                    "revision": self._revision,
                    "auto_discovery": self.data_root is not None,
                    "data_root": str(self.data_root) if self.data_root is not None else None,
                    "refresh_error": self._refresh_error,
                    "schema_counts": dict(schema_counts),
                    "load_errors": list(self._errors),
                },
                "items": [dict(entry.summary) for entry in self._entries],
            }

    def get(self, entry_id: str) -> TrajectoryEntry | None:
        with self._lock:
            return self._by_id.get(entry_id)

    def entries(self) -> list[TrajectoryEntry]:
        with self._lock:
            return list(self._entries)


class ViewerHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class ViewerHandler(BaseHTTPRequestHandler):
    store: TrajectoryStore
    web_root: Path = DEFAULT_WEB_ROOT
    rubric_catalog: RubricCatalog | None = None
    annotation_store: AnnotationStore | None = None
    battle_result_catalog: BattleResultCatalog | None = None
    human_annotation_catalog: HumanAnnotationCatalog | None = None
    task_catalog: TaskCatalog | None = None

    def log_message(self, fmt: str, *args: Any) -> None:
        return

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        query = parse_qs(parsed.query)
        if parsed.path == "/":
            task_only = self.store.listing()["meta"]["count"] == 0 and self._tasks().listing()["meta"]["count"] > 0
            return self._serve_static("tasks.html" if task_only else "index.html")
        if parsed.path in ("/index.html", "/tasks.html", "/file.html"):
            return self._serve_static(parsed.path.lstrip("/"))
        if parsed.path == "/api/health":
            return self._json(
                200,
                {
                    "ok": True,
                    "count": self.store.listing()["meta"]["count"],
                    "task_count": self._tasks().listing()["meta"]["count"],
                },
            )
        if parsed.path == "/api/tasks":
            self._tasks().refresh_if_changed()
            return self._json(200, self._tasks().listing())
        if parsed.path == "/api/task":
            entry_id = (query.get("id") or [""])[0]
            detail = self._tasks().detail(entry_id)
            if detail is None:
                return self._json(404, {"error": "task not found"})
            return self._json(200, detail)
        if parsed.path == "/api/task/file/preview":
            return self._task_file_preview(query)
        if parsed.path == "/api/task/file/raw":
            return self._task_file_raw(query)
        if parsed.path == "/api/browse":
            return self._json(200, self._browse_listing())
        if parsed.path == "/api/browse/detail":
            return self._browse_detail(query)
        if parsed.path == "/api/trajectories":
            self.store.refresh_if_changed()
            return self._json(200, self.store.listing())
        if parsed.path == "/api/comparison-tasks":
            self.store.refresh_if_changed()
            statuses = self._annotations().task_statuses()
            items = build_task_groups(self.store.entries(), project_root=ROOT.parent)
            for item in items:
                item["annotation"] = statuses.get(
                    item["task_id"], {"confirmed_pairs": 0, "comparison_ids": []}
                )
            return self._json(
                200,
                {
                    "items": items,
                    "meta": self.store.listing()["meta"],
                },
            )
        if parsed.path == "/api/comparison":
            left = self._bundle((query.get("left") or [""])[0])
            right = self._bundle((query.get("right") or [""])[0])
            if left is None or right is None:
                return self._json(404, {"error": "trajectory run not found"})
            try:
                return self._json(200, self._comparison_payload(left, right))
            except ValueError as exc:
                return self._json(400, {"error": str(exc)})
        if parsed.path == "/api/annotation-status":
            annotations = self._annotations()
            return self._json(
                200,
                {"items": annotations.task_statuses(), "annotation_path": str(annotations.path)},
            )
        if parsed.path == "/api/annotation":
            left = self._bundle((query.get("left") or [""])[0])
            right = self._bundle((query.get("right") or [""])[0])
            if left is None or right is None:
                return self._json(404, {"error": "trajectory run not found"})
            try:
                payload = self._comparison_payload(left, right)
            except ValueError as exc:
                return self._json(400, {"error": str(exc)})
            return self._json(
                200,
                {"comparison_id": payload["comparison_id"], "annotation": payload.get("annotation")},
            )
        if parsed.path == "/api/trajectory":
            entry_id = (query.get("id") or [""])[0]
            entry = self.store.get(entry_id)
            if entry is None:
                return self._json(404, {"error": "trajectory not found"})
            return self._json(200, {"viewer": entry.summary, "trajectory": entry.record})
        if parsed.path == "/api/raw":
            entry_id = (query.get("id") or [""])[0]
            entry = self.store.get(entry_id)
            if entry is None:
                return self._json(404, {"error": "trajectory not found"})
            return self._raw_download(entry)
        if parsed.path == "/api/file/preview":
            return self._file_preview(query)
        if parsed.path == "/api/file/raw":
            return self._file_raw(query)
        if parsed.path == "/api/file/diff":
            return self._file_diff(query)
        if parsed.path.startswith("/assets/") or parsed.path.startswith("/js/"):
            return self._serve_static(parsed.path.lstrip("/"))
        return self._send(404, b"not found", "text/plain; charset=utf-8")

    def do_HEAD(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        if parsed.path in ("/", "/index.html", "/tasks.html", "/file.html"):
            static_name = parsed.path.lstrip("/")
            if not static_name:
                task_only = self.store.listing()["meta"]["count"] == 0 and self._tasks().listing()["meta"]["count"] > 0
                static_name = "tasks.html" if task_only else "index.html"
            path = self.web_root / static_name
            if not path.is_file():
                return self._send(500, b"", "text/plain; charset=utf-8")
            return self._send(200, b"", "text/html; charset=utf-8")
        if parsed.path.startswith("/assets/") or parsed.path.startswith("/js/"):
            return self._serve_static(parsed.path.lstrip("/"), head_only=True)
        if parsed.path.startswith("/api/"):
            return self._send(200, b"", "application/json; charset=utf-8")
        return self._send(404, b"", "text/plain; charset=utf-8")

    def do_POST(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        if parsed.path == "/api/reload":
            try:
                self.store.load()
                self._tasks().load()
                self._rubrics().load()
                self._annotations().refresh()
                if self.battle_result_catalog is not None:
                    self.battle_result_catalog.load()
                if self.human_annotation_catalog is not None:
                    self.human_annotation_catalog.load()
            except Exception as exc:  # noqa: BLE001
                return self._json(500, {"ok": False, "error": str(exc)})
            listing = self._browse_listing()
            return self._json(
                200,
                {
                    "ok": True,
                    "trajectory_count": self.store.listing()["meta"]["count"],
                    "task_count": self._tasks().listing()["meta"]["count"],
                    "browse_count": listing["meta"]["count"],
                },
            )
        if parsed.path == "/api/annotation/confirm":
            return self._confirm_annotation()
        return self._json(404, {"error": "not found"})

    def _rubrics(self) -> RubricCatalog:
        if self.rubric_catalog is None:
            return RubricCatalog()
        return self.rubric_catalog

    def _tasks(self) -> TaskCatalog:
        if self.task_catalog is None:
            type(self).task_catalog = TaskCatalog(project_root=ROOT.parent)
        assert self.task_catalog is not None
        return self.task_catalog

    def _browse_listing(self) -> dict[str, Any]:
        self.store.refresh_if_changed()
        self._tasks().refresh_if_changed()
        task_listing = self._tasks().listing()
        items = build_browse_items(
            task_items=task_listing["items"],
            trajectory_entries=self.store.entries(),
        )
        task_count = sum(1 for item in items if item.get("kind") == "task")
        trajectory_count = sum(1 for item in items if item.get("kind") == "trajectory")
        return {
            "items": items,
            "meta": {
                "count": len(items),
                "task_count": task_count,
                "trajectory_count": trajectory_count,
                "task_sources": task_listing["meta"].get("sources") or [],
                "trajectory_sources": self.store.listing()["meta"].get("sources") or [],
                "load_errors": [
                    *(task_listing["meta"].get("load_errors") or []),
                    *(self.store.listing()["meta"].get("load_errors") or []),
                ],
            },
        }

    def _browse_detail(self, query: dict[str, list[str]]) -> None:
        kind = (query.get("kind") or [""])[0].strip() or "task"
        entry_id = (query.get("id") or [""])[0]
        if kind == "task":
            detail = self._tasks().detail(entry_id)
            if detail is None:
                return self._json(404, {"error": "task not found"})
            detail["kind"] = "task"
            return self._json(200, detail)
        if kind == "trajectory":
            bundle = self._bundle(entry_id)
            if bundle is None or bundle.record.get("schema_version") != TRAJECTORY_SCHEMA:
                return self._json(404, {"error": "trajectory not found"})
            return self._json(200, build_run_view(bundle))
        return self._json(400, {"error": "kind must be task or trajectory"})

    def _annotations(self) -> AnnotationStore:
        if self.annotation_store is None:
            type(self).annotation_store = AnnotationStore(DEFAULT_ANNOTATION_PATH)
        assert self.annotation_store is not None
        return self.annotation_store

    def _comparison_payload(self, left: RunBundle, right: RunBundle) -> dict[str, Any]:
        payload = build_comparison(left, right)
        rubric_payload = self._rubrics().resolve(payload["task_id"], left.record, right.record)
        rubric = rubric_payload.get("rubric")
        if rubric_payload.get("status") == "available" and isinstance(rubric, dict):
            rubric_turns = {turn["turn_index"]: turn for turn in rubric.get("turns", [])}
            actual_turns = {turn["idx"] for turn in payload["turns"]}
            if set(rubric_turns) != actual_turns:
                rubric_payload = {
                    "status": "invalid",
                    "message": "Rubric 轮次与当前两条轨迹的对齐轮次不一致，不能进行确认。",
                    "rubric": None,
                }
            else:
                for turn in payload["turns"]:
                    turn["rubric"] = rubric_turns[turn["idx"]]
        payload["rubric"] = rubric_payload

        if self.battle_result_catalog is None:
            payload["battle_results"] = {
                "status": "missing",
                "message": "当前查看器没有配置人评/机评对战结果文件。",
                "battles": [],
            }
        else:
            payload["battle_results"] = self.battle_result_catalog.resolve(
                payload["task_id"], left.record, right.record
            )

        if self.human_annotation_catalog is None:
            payload["human_annotations"] = {
                "status": "missing",
                "available_count": 0,
                "total_count": len(payload.get("battle_results", {}).get("battles", [])),
                "battles": [],
                "message": "当前查看器没有配置历史人评明细文件。",
            }
        else:
            battles = payload.get("battle_results", {}).get("battles", [])
            payload["human_annotations"] = self.human_annotation_catalog.resolve_many(
                payload["task_id"],
                [battle.get("uid") for battle in battles],
                [not battle.get("same_direction", True) for battle in battles],
            )

        left_entry = self.store.get(left.run_id)
        right_entry = self.store.get(right.run_id)
        if left_entry is None or right_entry is None:
            raise ValueError("trajectory run not found")
        comparison_id = comparison_identity(payload["task_id"], left_entry, right_entry)
        payload["comparison_id"] = comparison_id
        payload["annotation"] = public_annotation(self._annotations().latest(comparison_id))
        return payload

    def _confirm_annotation(self) -> None:
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            return self._json(400, {"error": "invalid request body length"})
        if length < 1 or length > 4_000_000:
            return self._json(400, {"error": "标注请求内容为空或过大。"})
        try:
            body = json.loads(self.rfile.read(length).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return self._json(400, {"error": "标注请求必须是有效 JSON。"})
        if not isinstance(body, dict):
            return self._json(400, {"error": "标注请求必须是 JSON 对象。"})

        left_entry = self.store.get(str(body.get("left") or ""))
        right_entry = self.store.get(str(body.get("right") or ""))
        if left_entry is None or right_entry is None:
            return self._json(404, {"error": "trajectory run not found"})
        left = self._bundle(left_entry.entry_id)
        right = self._bundle(right_entry.entry_id)
        if left is None or right is None:
            return self._json(404, {"error": "trajectory run not found"})
        try:
            comparison = self._comparison_payload(left, right)
            record = self._annotations().confirm(
                body,
                comparison=comparison,
                rubric_payload=comparison["rubric"],
                left_entry=left_entry,
                right_entry=right_entry,
            )
        except (AnnotationError, OSError, ValueError) as exc:
            return self._json(400, {"error": str(exc)})
        return self._json(
            200,
            {
                "ok": True,
                "annotation": public_annotation(record),
                "annotation_path": str(self._annotations().path),
                "task_status": self._annotations().task_statuses().get(comparison["task_id"]),
            },
        )

    def _serve_static(self, relative_path: str, *, head_only: bool = False) -> None:
        rel = Path(relative_path)
        if rel.is_absolute() or ".." in rel.parts:
            return self._send(404, b"not found", "text/plain; charset=utf-8")
        path = (self.web_root / rel).resolve()
        try:
            path.relative_to(self.web_root.resolve())
        except ValueError:
            return self._send(404, b"not found", "text/plain; charset=utf-8")
        if not path.is_file():
            return self._send(404, b"not found", "text/plain; charset=utf-8")
        mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        if path.suffix == ".js":
            mime = "text/javascript"
        if path.suffix == ".html":
            mime = "text/html"
        charset = "; charset=utf-8" if mime.startswith("text/") else ""
        return self._send(200, b"" if head_only else path.read_bytes(), f"{mime}{charset}")

    def _bundle(self, run_id: str) -> RunBundle | None:
        entry = self.store.get(run_id)
        if entry is None:
            return None
        return RunBundle(run_id, entry.record, entry.summary, entry.source_path, ROOT.parent)

    @staticmethod
    def _query_int(query: dict[str, list[str]], key: str, default: int) -> int:
        try:
            return int((query.get(key) or [str(default)])[0])
        except ValueError:
            return default

    def _resolve_reference(
        self,
        query: dict[str, list[str]],
        *,
        run_key: str = "run",
        version_key: str = "version",
    ) -> tuple[RunBundle, Any, int, str, str] | None:
        run_id = (query.get(run_key) or [""])[0]
        bundle = self._bundle(run_id)
        if bundle is None:
            return None
        turn_idx = self._query_int(query, "turn", 0)
        path = (query.get("path") or [""])[0]
        version = (query.get(version_key) or ["after"])[0]
        if not path or turn_idx < 0:
            raise FileResolutionError("turn and path are required")
        reference = FileResolver(bundle).resolve(turn_idx, path, version)
        return bundle, reference, turn_idx, path, version

    def _resolve_task_file(self, query: dict[str, list[str]]) -> tuple[Any, str] | None:
        entry_id = (query.get("id") or [""])[0]
        path = (query.get("path") or [""])[0]
        if not entry_id or not path:
            raise TaskCatalogError("task id and path are required")
        if self._tasks().get(entry_id) is None:
            return None
        reference = self._tasks().resolve_file(entry_id, path)
        return reference, path

    def _task_file_preview(self, query: dict[str, list[str]]) -> None:
        try:
            resolved = self._resolve_task_file(query)
            if resolved is None:
                return self._json(404, {"error": "task not found"})
            reference, path = resolved
            if reference is None:
                return self._json(404, {"error": "task input file not available"})
            data = reference.read_bytes()
            payload = preview_payload(
                path,
                data,
                offset=self._query_int(query, "offset", 0),
                limit=self._query_int(query, "limit", 120_000),
            )
            integrity = "unchecked"
            if reference.expected_sha256:
                integrity = "match" if reference.expected_sha256 == reference.actual_sha256 else "mismatch"
            payload.update(
                {
                    "path": path,
                    "source": "task_asset",
                    "integrity": integrity,
                    "expected_sha256": reference.expected_sha256,
                    "actual_sha256": reference.actual_sha256,
                    "raw_url": "/api/task/file/raw?" + urlencode(
                        {"id": (query.get("id") or [""])[0], "path": path}
                    ),
                }
            )
            return self._json(200, payload)
        except (TaskCatalogError, OSError, ValueError) as exc:
            return self._json(400, {"error": str(exc)})

    def _task_file_raw(self, query: dict[str, list[str]]) -> None:
        try:
            resolved = self._resolve_task_file(query)
            if resolved is None:
                return self._json(404, {"error": "task not found"})
            reference, path = resolved
            if reference is None:
                return self._json(404, {"error": "task input file not available"})
            data = reference.read_bytes()
            mime = mimetypes.guess_type(path)[0] or "application/octet-stream"
            if Path(path).suffix.lower() == ".svg":
                mime = "text/plain; charset=utf-8"
            return self._send_range(data, mime)
        except (TaskCatalogError, OSError, ValueError) as exc:
            return self._json(400, {"error": str(exc)})

    def _file_preview(self, query: dict[str, list[str]]) -> None:
        try:
            resolved = self._resolve_reference(query)
            if resolved is None:
                return self._json(404, {"error": "trajectory run not found"})
            bundle, reference, turn_idx, path, version = resolved
            if reference is None:
                return self._json(404, {"error": "file version not available"})
            data = reference.read_bytes()
            offset = self._query_int(query, "offset", 0)
            limit = self._query_int(query, "limit", 120_000)
            payload = preview_payload(path, data, offset=offset, limit=limit)
            payload.update(
                {
                    "run_id": bundle.run_id,
                    "turn": turn_idx,
                    "path": path,
                    "version": version,
                    "source": reference.source,
                    "raw_url": "/api/file/raw?" + urlencode(
                        {"run": bundle.run_id, "turn": turn_idx, "path": path, "version": version}
                    ),
                }
            )
            return self._json(200, payload)
        except (FileResolutionError, OSError, ValueError) as exc:
            return self._json(400, {"error": str(exc)})

    def _file_raw(self, query: dict[str, list[str]]) -> None:
        try:
            resolved = self._resolve_reference(query)
            if resolved is None:
                return self._json(404, {"error": "trajectory run not found"})
            _, reference, _, path, _ = resolved
            if reference is None:
                return self._json(404, {"error": "file version not available"})
            data = reference.read_bytes()
            mime = mimetypes.guess_type(path)[0] or "application/octet-stream"
            if Path(path).suffix.lower() == ".svg":
                mime = "text/plain; charset=utf-8"
            return self._send_range(data, mime)
        except (FileResolutionError, OSError, ValueError) as exc:
            return self._json(400, {"error": str(exc)})

    @staticmethod
    def _side_payload(bundle: RunBundle, reference: Any, path: str, version: str, turn_idx: int) -> dict[str, Any]:
        if reference is None:
            return {"exists": False, "text": "", "version": version}
        data = reference.read_bytes()
        extraction = extract_text_details(path, data)
        return {
            "exists": True,
            "text": extraction.text,
            "textual": extraction.text is not None,
            "format_warning": extraction.format_warning,
            "bytes": len(data),
            "version": version,
            "raw_url": "/api/file/raw?" + urlencode(
                {"run": bundle.run_id, "turn": turn_idx, "path": path, "version": version}
            ),
        }

    def _file_diff(self, query: dict[str, list[str]]) -> None:
        mode = (query.get("mode") or ["intra"])[0]
        turn_idx = self._query_int(query, "turn", 0)
        path = (query.get("path") or [""])[0]
        if not path or turn_idx < 1:
            return self._json(400, {"error": "turn and path are required"})
        if mode != "intra":
            return self._json(400, {"error": "unknown diff mode"})
        try:
            bundle = self._bundle((query.get("run") or [""])[0])
            if bundle is None:
                return self._json(404, {"error": "trajectory run not found"})
            resolver = FileResolver(bundle)
            left = self._side_payload(bundle, resolver.resolve_before(turn_idx, path), path, "before", turn_idx)
            right = self._side_payload(bundle, resolver.resolve_after(turn_idx, path), path, "after", turn_idx)
            labels = {"left": "修改前", "right": "修改后"}
            textual = bool(left.get("textual", not left["exists"]) and right.get("textual", not right["exists"]))
            comparison_kind = "content" if textual else "unsupported"

            rows = side_by_side_rows(left.get("text") or "", right.get("text") or "") if textual else []
            left.pop("text", None)
            right.pop("text", None)
            return self._json(
                200,
                {
                    "mode": mode,
                    "comparison_kind": comparison_kind,
                    "path": path,
                    "turn": turn_idx,
                    "labels": labels,
                    "textual": textual,
                    "left": left,
                    "right": right,
                    "rows": rows,
                },
            )
        except (FileResolutionError, OSError, ValueError) as exc:
            return self._json(400, {"error": str(exc)})

    def _send_range(self, data: bytes, content_type: str) -> None:
        range_header = self.headers.get("Range", "")
        if not range_header.startswith("bytes="):
            return self._send(200, data, content_type, extra_headers={"Accept-Ranges": "bytes"})
        match = re.fullmatch(r"bytes=(\d*)-(\d*)", range_header.strip())
        if not match:
            return self._send(416, b"", content_type, extra_headers={"Content-Range": f"bytes */{len(data)}"})
        start_text, end_text = match.groups()
        if not start_text and not end_text:
            return self._send(416, b"", content_type, extra_headers={"Content-Range": f"bytes */{len(data)}"})
        if start_text:
            start = int(start_text)
            end = int(end_text) if end_text else len(data) - 1
        else:
            length = int(end_text)
            start = max(0, len(data) - length)
            end = len(data) - 1
        if start >= len(data) or start > end:
            return self._send(416, b"", content_type, extra_headers={"Content-Range": f"bytes */{len(data)}"})
        end = min(end, len(data) - 1)
        body = data[start : end + 1]
        return self._send(
            206,
            body,
            content_type,
            extra_headers={"Accept-Ranges": "bytes", "Content-Range": f"bytes {start}-{end}/{len(data)}"},
        )

    def _raw_download(self, entry: TrajectoryEntry) -> None:
        task_id = str(_dict(entry.record.get("task")).get("task_id") or entry.entry_id)
        filename = re.sub(r"[^A-Za-z0-9_.-]+", "_", task_id).strip("_") or "trajectory"
        body = (entry.raw_text + "\n").encode("utf-8")
        return self._send(
            200,
            body,
            "application/x-ndjson; charset=utf-8",
            extra_headers={"Content-Disposition": f'attachment; filename="{filename}.jsonl"'},
        )

    def _json(self, code: int, value: Any) -> None:
        body = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        return self._send(code, body, "application/json; charset=utf-8")

    def _send(
        self,
        code: int,
        body: bytes,
        content_type: str,
        *,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "SAMEORIGIN")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self'; style-src 'self'; "
            "img-src 'self' data: blob:; frame-src 'self'; object-src 'none'; "
            "base-uri 'none'; frame-ancestors 'self'",
        )
        for key, value in (extra_headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Portable sandbox trajectory viewer")
    parser.add_argument(
        "--data",
        nargs="+",
        type=Path,
        help="one or more trajectory .jsonl or .json files (default: data/*.jsonl)",
    )
    parser.add_argument(
        "--tasks",
        nargs="+",
        type=Path,
        help="one or more standalone sandbox_task.v1 JSON/JSONL files",
    )
    parser.add_argument("--host", default="127.0.0.1", help="listen address (default: 127.0.0.1)")
    parser.add_argument("--port", default=8765, type=int, help="listen port (default: 8765)")
    parser.add_argument(
        "--rubrics",
        type=Path,
        help="canonical trajectory JSON/JSONL containing shared turn_rubrics.v1 records",
    )
    parser.add_argument(
        "--annotations",
        type=Path,
        default=DEFAULT_ANNOTATION_PATH,
        help="append-only JSONL output for confirmed trajectory comparison reviews",
    )
    parser.add_argument(
        "--battle-results",
        type=Path,
        help="JSONL containing normalized human/machine battle outcomes keyed by session.id",
    )
    parser.add_argument(
        "--human-annotations",
        nargs="+",
        type=Path,
        help="one or more human annotation exports; later files replace duplicate rows",
    )
    parser.add_argument(
        "--scan-interval",
        default=5.0,
        type=float,
        help="seconds between data change checks; 0 disables background scanning (default: 5)",
    )
    parser.add_argument("--open", action="store_true", help="open the viewer in the default browser")
    parser.add_argument("--web-root", type=Path, default=DEFAULT_WEB_ROOT, help=argparse.SUPPRESS)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    try:
        if args.data:
            store = TrajectoryStore(args.data)
        elif args.tasks:
            store = TrajectoryStore(())
        else:
            store = TrajectoryStore(data_root=default_trajectory_data_root())
        task_catalog = TaskCatalog(args.tasks, project_root=ROOT.parent)
        rubric_path = args.rubrics
        if rubric_path is None and DEFAULT_PROJECT_RUBRIC_PATH.is_file():
            rubric_path = DEFAULT_PROJECT_RUBRIC_PATH
        rubric_catalog = RubricCatalog(rubric_path)
        annotation_store = AnnotationStore(args.annotations)
        battle_result_catalog = BattleResultCatalog(args.battle_results)
        human_annotation_catalog = HumanAnnotationCatalog(args.human_annotations)
    except (
        OSError,
        ValueError,
        RubricError,
        AnnotationError,
        BattleResultError,
        HumanAnnotationError,
        TaskCatalogError,
    ) as exc:
        print(f"Unable to load trajectory or review data: {exc}")
        return 2

    web_root = args.web_root.expanduser().resolve()
    if not (web_root / "index.html").is_file():
        print(f"Viewer page not found: {web_root / 'index.html'}")
        return 2

    ViewerHandler.store = store
    ViewerHandler.web_root = web_root
    ViewerHandler.rubric_catalog = rubric_catalog
    ViewerHandler.annotation_store = annotation_store
    ViewerHandler.battle_result_catalog = battle_result_catalog
    ViewerHandler.human_annotation_catalog = human_annotation_catalog
    ViewerHandler.task_catalog = task_catalog
    try:
        server = ViewerHTTPServer((args.host, args.port), ViewerHandler)
    except OSError as exc:
        print(f"Unable to start viewer: {exc}")
        return 2

    actual_port = int(server.server_address[1])
    url = f"http://{args.host}:{actual_port}"
    print(f"Trajectory Viewer: {url}")
    print(f"  trajectories={store.listing()['meta']['count']}")
    print(f"  standalone_tasks={task_catalog.listing()['meta']['count']}")
    print(f"  browse={'trajectories' if store.listing()['meta']['count'] else 'tasks'}")
    if store.data_root is not None:
        print(f"  watching={store.data_root}")
    else:
        for path in store.paths:
            print(f"  data={path}")
    if rubric_catalog.path is not None:
        print(f"  rubrics={rubric_catalog.path}")
    else:
        print("  rubrics=embedded trajectory records, when available")
    print(f"  annotations={annotation_store.path}")
    if human_annotation_catalog.paths:
        print(f"  human_annotations={', '.join(str(path) for path in human_annotation_catalog.paths)}")
    else:
        print("  human_annotations=not configured")
    print("Press Ctrl+C to stop.")

    if args.open:
        threading.Timer(0.25, lambda: webbrowser.open(url)).start()

    stop_watcher = threading.Event()
    watcher: threading.Thread | None = None
    if args.scan_interval > 0:
        def watch_data() -> None:
            while not stop_watcher.wait(args.scan_interval):
                trajectories_changed = store.refresh_if_changed()
                tasks_changed = task_catalog.refresh_if_changed()
                if trajectories_changed or tasks_changed:
                    print(
                        "Data refreshed: "
                        f"trajectories={store.listing()['meta']['count']} "
                        f"standalone_tasks={task_catalog.listing()['meta']['count']}"
                    )

        watcher = threading.Thread(target=watch_data, name="trajectory-data-watcher", daemon=True)
        watcher.start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped")
    finally:
        stop_watcher.set()
        if watcher is not None:
            watcher.join(timeout=1.0)
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
