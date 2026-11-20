#!/usr/bin/env python3
"""Export completed Arena battles to the sample trajectory_work_order.v1 ZIP."""

from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
import hashlib
import html
import io
import json
import mimetypes
from pathlib import Path, PurePosixPath
import re
import sys
import tempfile
from typing import Any, Sequence
from urllib.parse import quote, unquote, urlsplit
import zipfile
from zoneinfo import ZoneInfo

try:
    from .file_access import FileResolver
    from .rubric_catalog import rubric_digest, validate_rubric
    from .run_bundle import RunBundle
except ImportError:
    from file_access import FileResolver
    from rubric_catalog import rubric_digest, validate_rubric
    from run_bundle import RunBundle


ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "sandbox-image"))
import credential_redaction as redaction  # noqa: E402


ENUM_LIST = [
    {"value": "yes", "name": "\u662f"},
    {"value": "no", "name": "\u5426"},
    {"value": "unknown", "name": "\u65e0\u6cd5\u5224\u65ad"},
]
ATTACHMENT_NOTICE = (
    "\u672c\u8f6e\u9644\u4ef6\u5df2\u653e\u5728\u5de5\u4f5c\u533a\uff0c"
    "\u8bf7\u5148\u8bfb\u53d6\u9644\u4ef6\u5185\u5bb9\u518d\u56de\u7b54\uff1a"
)
CHANGE_LABELS = {
    "created": "\u65b0\u589e", "modified": "\u4fee\u6539", "deleted": "\u5220\u9664",
}
SECRET_PATTERNS = (
    redaction.OPENAI_STYLE_KEY_RE,
    redaction.AWS_ACCESS_KEY_RE,
    redaction.GITHUB_TOKEN_RE,
    redaction.SLACK_TOKEN_RE,
    redaction.BEARER_TOKEN_RE,
    re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
)


class ExportError(ValueError):
    pass


def json_line(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")) + "\n"


def read_rows(path: Path) -> list[dict[str, Any]]:
    rows = []
    with path.open(encoding="utf-8") as stream:
        for line_number, line in enumerate(stream, 1):
            if not line.strip():
                continue
            row = json.loads(line)
            if not isinstance(row, dict):
                raise ExportError(f"{path.name}:{line_number}: expected a JSON object")
            rows.append(row)
    return rows


def relative_path(value: str) -> str:
    path = PurePosixPath(value)
    if (not value or path.is_absolute()
            or any(part in ("", ".", "..") for part in value.split("/"))
            or any(ord(char) < 32 for char in value)):
        raise ExportError("unsafe relative file path")
    return path.as_posix()


def component(value: str) -> str:
    if "/" in relative_path(value) or "\\" in value:
        raise ExportError("task ID and battle UID must be single path components")
    return value


def storage_path(logical: str) -> str:
    # Backslashes are literal POSIX filename characters in some unpacked DOCX runs.
    return relative_path(logical).replace("%", "%25").replace("\\", "%5C")


def scan_bytes(data: bytes) -> None:
    text = data.decode("utf-8", errors="replace")
    redaction.assert_no_known_secrets(text)
    if any(pattern.search(text) for pattern in SECRET_PATTERNS):
        raise ExportError("possible credential found; export stopped without printing its value")


def scan_file(data: bytes) -> None:
    scan_bytes(data)
    stream = io.BytesIO(data)
    if zipfile.is_zipfile(stream):
        # Office documents are ZIPs; scan their uncompressed XML as well.
        with zipfile.ZipFile(stream) as archive:
            for info in archive.infolist():
                if not info.is_dir():
                    scan_bytes(archive.read(info))


def html_document(text: str) -> str:
    return (
        '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
        '</head><body><pre style="white-space:pre-wrap;overflow-wrap:anywhere">'
        + html.escape(text) + "</pre></body></html>"
    )


def labels_for(checkpoints: list[dict[str, Any]]) -> list[dict[str, Any]]:
    labels = []
    for ordinal, checkpoint in enumerate(checkpoints, 1):
        criteria = {}
        for answer in ("yes", "no", "unknown"):
            value = checkpoint.get(answer + "_when")
            if not isinstance(value, str) or not value.strip():
                raise ExportError("rubric checkpoint is missing a judgment criterion")
            criteria[answer] = value
        critical = checkpoint.get("critical", False)
        if not isinstance(critical, bool):
            raise ExportError("rubric critical must be boolean when present")
        order = ordinal * 10
        tag_id = checkpoint["id"]
        labels.append({
            "tag_type": "single", "tag_id": tag_id,
            "view_name": checkpoint["question"], "enum_list": ENUM_LIST,
            "rubric": {"dimension": checkpoint.get("dimension", ""),
                       "critical": critical, "criteria": criteria},
            "order": order,
        })
        labels.append({
            "tag_type": "text_box", "tag_id": tag_id + ".notes",
            "view_name": "备注", "required": False, "display": "true",
            "order": order + 1, "default_value_option": "no",
            "default_value": "", "value": "", "is_global": False,
        })
    return labels


def indexed_turns(turns: list[dict[str, Any]], key: str) -> dict[int, dict[str, Any]]:
    result = {}
    for turn in turns:
        idx = turn.get(key)
        if not isinstance(idx, int) or isinstance(idx, bool) or idx < 1 or idx in result:
            raise ExportError("missing, invalid or duplicate turn index")
        result[idx] = turn
    if not result:
        raise ExportError("empty turn list")
    return result


def question_turns(task: dict[str, Any]) -> dict[int, dict[str, Any]]:
    return {idx: {"user_message": turn.get("user_message", ""),
                  "attachments": turn.get("attachments", [])}
            for idx, turn in indexed_turns(task["turns"], "idx").items()}


@dataclass(frozen=True)
class Asset:
    path: Path
    sha256: str
    size: int
    redacted_data: bytes | None = None

    @property
    def export_size(self) -> int:
        return len(self.redacted_data) if self.redacted_data is not None else self.size

    @property
    def export_sha256(self) -> str:
        return hashlib.sha256(self.redacted_data).hexdigest() if self.redacted_data is not None else self.sha256


class Exporter:
    def __init__(self, *, tasks: Path, project_root: Path, task_assets: Path | None = None,
                 asset_base_url: str = ""):
        self.tasks_path = tasks.resolve()
        self.project_root = project_root.resolve()
        self.task_assets = (task_assets or tasks.parent / "task_assets").resolve()
        if asset_base_url:
            parsed = urlsplit(asset_base_url)
            if (parsed.scheme not in ("http", "https") or not parsed.netloc
                    or parsed.username or parsed.password or parsed.query or parsed.fragment):
                raise ExportError("asset base URL must be an HTTP(S) directory without credentials or query")
        self.asset_base_url = asset_base_url.rstrip("/")
        self.tasks: dict[str, dict[str, Any]] = {}
        for task in read_rows(self.tasks_path):
            task_id = task.get("task_id") or task.get("task", {}).get("task_id")
            if not task_id or task_id in self.tasks:
                raise ExportError("missing or duplicate task ID in rubric input")
            validate_rubric(task_id, task.get("rubrics"))
            self.tasks[task_id] = task
        self.runs: dict[Path, tuple[RunBundle, str]] = {}
        self.assets: dict[str, Asset] = {}
        self.file_cache: dict[Path, Asset] = {}
        self.warnings: list[dict[str, Any]] = []
        self.used_tasks: set[str] = set()

    def inspect_file(self, path: Path, *, expected_sha256: str | None = None,
                     expected_size: int | None = None) -> Asset:
        path = path.resolve()
        if path not in self.file_cache:
            data = path.read_bytes()
            safe_data = None
            try:
                scan_file(data)
            except (ExportError, redaction.RedactionError):
                if zipfile.is_zipfile(io.BytesIO(data)) or b"\0" in data:
                    raise ExportError("possible credential in binary asset; export stopped") from None
                try:
                    text = data.decode("utf-8")
                except UnicodeDecodeError:
                    raise ExportError("possible credential in non-UTF-8 asset; export stopped") from None
                safe_data = redaction.redact_text(text).encode("utf-8")
                scan_file(safe_data)
                self.warnings.append({"kind": "text_asset_redacted", "source_path": str(path),
                                      "original_sha256": hashlib.sha256(data).hexdigest(),
                                      "exported_sha256": hashlib.sha256(safe_data).hexdigest()})
            self.file_cache[path] = Asset(path, hashlib.sha256(data).hexdigest(), len(data), safe_data)
        asset = self.file_cache[path]
        if expected_sha256 and asset.sha256 != expected_sha256:
            raise ExportError("referenced file SHA-256 mismatch")
        if expected_size is not None and asset.size != expected_size:
            raise ExportError("referenced file byte count mismatch")
        return asset

    def add_asset(self, relative: str, asset: Asset) -> str:
        relative = relative_path(relative)
        previous = self.assets.get(relative)
        if previous is not None and previous.export_sha256 != asset.export_sha256:
            raise ExportError("different file versions would overwrite the same export path")
        self.assets[relative] = asset
        encoded = quote(relative, safe="/")
        return self.asset_base_url + "/" + encoded if self.asset_base_url else encoded

    def load_run(self, choice: dict[str, Any], task_id: str) -> tuple[RunBundle, str]:
        path = Path(choice["path"])
        if not path.is_absolute():
            path = self.project_root / path
        path = path.resolve()
        expected_hash = choice.get("sha256")
        if not isinstance(expected_hash, str) or len(expected_hash) != 64:
            raise ExportError("run_choice must include the original trajectory SHA-256")
        if path not in self.runs:
            raw = path.read_bytes()
            digest = hashlib.sha256(raw).hexdigest()
            record = json.loads(raw)
            if record.get("schema_version") != "sandbox_trajectory.v1" or record.get("run_status") != "completed":
                raise ExportError("selected run is not a completed sandbox_trajectory.v1")
            if record.get("redaction", {}).get("applied") is not True:
                raise ExportError("selected trajectory has no applied-redaction record")
            # Keep only export inputs in memory; full message streams remain in the originals.
            record = {key: record.get(key) for key in (
                "task", "turn_logs", "artifacts", "model", "captured_at", "run_status")}
            bundle = RunBundle(digest, record, {}, path, self.project_root)
            self.runs[path] = bundle, digest
        bundle, digest = self.runs[path]
        if digest != expected_hash or bundle.task_id != task_id:
            raise ExportError("battle references a changed trajectory or a different task")
        return bundle, digest

    def input_file(self, task: dict[str, Any], logical: str) -> dict[str, Any]:
        logical = relative_path(logical)
        task_id = component(task.get("task_id") or task.get("task", {})["task_id"])
        files = {item["path"]: item for item in task.get("workspace_files", [])}
        metadata = files.get(logical, {})
        path = self.task_assets / task_id / logical
        if not path.is_file() and metadata.get("source_path"):
            path = self.tasks_path.parent / relative_path(metadata["source_path"])
        asset = self.inspect_file(path, expected_sha256=metadata.get("sha256"),
                                  expected_size=metadata.get("bytes"))
        return {"name": logical, "url": self.add_asset(f"assets/input/{task_id}/{storage_path(logical)}", asset),
                "mime": mimetypes.guess_type(logical)[0] or "application/octet-stream",
                "size": asset.export_size}

    def artifact_files(self, bundle: RunBundle, digest: str, idx: int,
                       task: dict[str, Any]) -> list[dict[str, Any]]:
        log = bundle.turn_log(idx)
        diff = log.get("workspace_diff")
        if not isinstance(diff, dict):
            raise ExportError("turn has no recorded workspace_diff")
        resolver = FileResolver(bundle)
        snapshots = {item["path"]: item for item in (log.get("workspace_snapshot") or {}).get("files", [])}
        inputs = {item["path"] for item in task.get("workspace_files", [])}
        result = []
        for logical in dict.fromkeys([*diff.get("created", []), *diff.get("modified", [])]):
            logical = relative_path(logical)
            if logical in snapshots:
                reference = resolver.resolve_after(idx, logical)
                metadata = snapshots[logical]
            else:
                # A final artifact is valid only for the last turn, never an earlier version.
                reference = resolver._legacy_artifact(logical, idx)
                metadata = {}
            if reference is None:
                raise ExportError(f"changed file version is unavailable at turn {idx}")
            asset = self.inspect_file(reference.local_path, expected_sha256=metadata.get("sha256"),
                                      expected_size=metadata.get("bytes"))
            result.append({
                "name": logical,
                "url": self.add_asset(f"assets/runs/{digest}/turn_{idx:03d}/{storage_path(logical)}", asset),
                "size": asset.export_size, "source": logical if logical in inputs else "",
            })
        return result

    def assistant_html(self, bundle: RunBundle, idx: int) -> str:
        log = bundle.turn_log(idx)
        chunks = log.get("assistant_text", [])
        if not isinstance(chunks, list) or any(not isinstance(chunk, str) for chunk in chunks):
            raise ExportError("assistant_text must be a list of strings")
        text = "\n\n".join(chunks)
        if not text.strip():
            self.warnings.append({"kind": "empty_assistant_text", "run_sha256": bundle.run_id, "turn_index": idx})
        document = html_document(text)
        diff = log.get("workspace_diff") or {}
        changes = [(kind, relative_path(path)) for kind in ("created", "modified", "deleted")
                   for path in diff.get(kind, [])]
        if changes:
            rows = "".join(f"<li>{CHANGE_LABELS[kind]}: {html.escape(path)}</li>" for kind, path in changes)
            document = document.replace("</body>", "<section><h3>\u5de5\u4f5c\u533a\u6587\u4ef6\u53d8\u5316</h3><ul>" + rows + "</ul></section></body>")
        return document

    def convert(self, battle: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        task_id, uid = component(battle["task_id"]), component(battle["uid"])
        task = self.tasks.get(task_id)
        if task is None:
            raise ExportError("battle task has no shared rubric")
        rubric = task["rubrics"]
        rubric_turns = indexed_turns(rubric["turns"], "turn_index")
        runs = {side: self.load_run(battle["run_choice"][side], task_id) for side in ("a", "b")}
        left, right = runs["a"][0], runs["b"][0]
        if left.task != right.task:
            raise ExportError("A/B task definitions differ")
        if set(rubric_turns) != set(question_turns(left.task)):
            raise ExportError("rubric and task turns differ")
        if "turns" in task:
            expected_questions = question_turns(task)
            for question in expected_questions.values():
                question["user_message"] = redaction.redact_text(question["user_message"])
            if expected_questions != question_turns(left.task):
                raise ExportError("rubric input and trajectory user queries or attachments differ")
        for bundle, _ in runs.values():
            if set(indexed_turns(bundle.turn_logs, "idx")) != set(rubric_turns):
                raise ExportError("trajectory log and rubric turns differ")
        self.used_tasks.add(task_id)
        all_attached = {path for turn in left.turns for path in turn.get("attachments", [])}
        initial_inputs = sorted({item["path"] for item in left.task.get("workspace_files", [])} - all_attached)
        turns = []
        for idx in sorted(rubric_turns):
            turn = left.turn(idx)
            attached = turn.get("attachments", [])
            query = turn.get("user_message", "")
            if attached:
                query += "\n\n" + ATTACHMENT_NOTICE + "\n" + "\n".join("- " + path for path in attached)
            input_paths = list(dict.fromkeys((initial_inputs if idx == min(rubric_turns) else []) + attached))
            labels = labels_for(rubric_turns[idx]["checkpoints"])
            turns.append({
                "turn_index": idx,
                "html": {"q": html_document(query), **{side: self.assistant_html(bundle, idx)
                                                        for side, (bundle, _) in runs.items()}},
                "labels": {"a": labels, "b": labels},
                "attachments": [self.input_file(task, path) for path in input_paths],
                "artifacts": {side: self.artifact_files(bundle, digest, idx, task)
                              for side, (bundle, digest) in runs.items()},
            })
        question_id = f"{task_id}__{uid}"
        order = {"schema_version": "trajectory_work_order.v1", "question_id": question_id,
                 "title": task.get("title", ""), "model_a": battle["model_a"],
                 "model_b": battle["model_b"], "turns": turns}
        alignment = {
            "schema_version": "trajectory_work_order_alignment.v1", "question_id": question_id,
            "task_id": task_id, "battle_uid": uid,
            "model_a": battle["model_a"], "model_b": battle["model_b"],
            "rubric_sha256": rubric_digest(rubric),
            "checkpoint_metadata": {checkpoint["id"]: {
                "critical_present": "critical" in checkpoint,
                "review_flags": checkpoint.get("review_flags", []),
            } for turn in rubric_turns.values() for checkpoint in turn["checkpoints"]},
            "runs": {side: {**battle["run_choice"][side], "path": str(bundle.source_path),
                            "raw_model": bundle.record.get("model"), "captured_at": bundle.record.get("captured_at")}
                     for side, (bundle, _) in runs.items()},
            "judge": {key: battle.get(key) for key in ("outcome", "reason", "ruler", "render_meta")},
        }
        scan_bytes(json_line(order).encode("utf-8"))
        scan_bytes(json_line(alignment).encode("utf-8"))
        return order, alignment


def apply_sample_layout(order: dict[str, Any], source_assets: dict[str, Asset],
                        target_assets: dict[str, Asset], asset_base_url: str, task_id: str) -> None:
    question_id = component(order["question_id"])
    task_id = component(task_id)
    prefix = asset_base_url.rstrip("/") + "/"

    def source(item: dict[str, Any]) -> Asset:
        if not item["url"].startswith(prefix):
            raise ExportError("asset URL does not match the configured base")
        return source_assets[unquote(item["url"][len(prefix):])]

    def assign(item: dict[str, Any], relative: str, asset: Asset) -> None:
        relative = relative_path(relative)
        previous = target_assets.get(relative)
        if previous is not None and previous.export_sha256 != asset.export_sha256:
            raise ExportError("sample asset path would overwrite a different file version")
        target_assets[relative] = asset
        item["url"] = prefix + quote(relative, safe="/")

    for turn in order["turns"]:
        for item in turn["attachments"]:
            assign(item, f"{task_id}/input/{storage_path(item['name'])}", source(item))

    for side in ("a", "b"):
        versions: dict[str, dict[str, tuple[int, Asset]]] = {}
        occurrences = []
        for turn in order["turns"]:
            for item in turn["artifacts"][side]:
                asset = source(item)
                logical = storage_path(item["name"])
                versions.setdefault(logical, {}).setdefault(asset.export_sha256, (turn["turn_index"], asset))
                occurrences.append((item, logical, asset))
        reserved = set(versions)
        paths: dict[tuple[str, str], str] = {}
        for logical, variants in versions.items():
            for digest, (idx, _) in variants.items():
                filename = logical
                if len(variants) > 1:
                    original = PurePosixPath(logical)
                    stem = f"{original.stem}__turn_{idx:03d}"
                    filename = original.with_name(stem + original.suffix).as_posix()
                    serial = 2
                    while filename in reserved:
                        filename = original.with_name(f"{stem}_{serial}{original.suffix}").as_posix()
                        serial += 1
                    reserved.add(filename)
                paths[logical, digest] = filename
        filenames = set(paths.values())
        for filename in filenames:
            if any(parent.as_posix() in filenames for parent in PurePosixPath(filename).parents
                   if parent != PurePosixPath(".")):
                raise ExportError("sample artifact paths conflict as file and directory")
        for item, logical, asset in occurrences:
            assign(item, f"{question_id}/{side}/{paths[logical, asset.export_sha256]}", asset)


def export_work_orders(*, battles: Path, tasks: Path, out: Path, project_root: Path = ROOT,
                       task_assets: Path | None = None, asset_base_url: str = "",
                       dry_run: bool = False, limit: int | None = None,
                       layout: str = "shared", per_task_limit: int | None = None,
                       include_models: Sequence[str] | None = None) -> dict[str, Any]:
    if limit is not None and limit < 1:
        raise ExportError("limit must be positive")
    if per_task_limit is not None and per_task_limit < 1:
        raise ExportError("per-task limit must be positive")
    if layout not in ("shared", "sample"):
        raise ExportError("unknown export layout")
    if include_models is None:
        model_filter: tuple[str, ...] = ()
    else:
        if isinstance(include_models, str):
            raise ExportError("include_models must be a sequence of model names")
        model_filter = tuple(dict.fromkeys(include_models))
        if any(not isinstance(model, str) or not model.strip() for model in model_filter):
            raise ExportError("include_models must contain non-empty model names")
    targets = [out]
    if layout == "sample":
        component(out.name)
        parsed = urlsplit(asset_base_url)
        if parsed.scheme != "https" or unquote(parsed.path.rstrip("/").rsplit("/", 1)[-1]) != out.name:
            raise ExportError("sample layout requires an HTTPS base URL ending with the output directory name")
        targets += [out.with_name(out.name + suffix) for suffix in (".alignment.jsonl", ".manifest.json")]
    if not dry_run and any(path.exists() for path in targets):
        raise ExportError("output directory or companion file already exists; choose a new directory")
    exporter = Exporter(tasks=tasks, project_root=project_root, task_assets=task_assets,
                        asset_base_url=asset_base_url)
    rows = read_rows(battles)
    skipped = Counter()
    selected = []
    for row in rows:
        if model_filter and not any(row.get(side) in model_filter for side in ("model_a", "model_b")):
            skipped["model_filter"] += 1
        elif row.get("decided_by") != "judge":
            skipped[str(row.get("decided_by", "missing_decided_by"))] += 1
        elif any(row.get("run_choice", {}).get(side, {}).get("status") != "completed" for side in ("a", "b")):
            skipped["judge_with_non_completed_run"] += 1
        else:
            selected.append(row)
    selected.sort(key=lambda row: (row["task_id"], row["uid"]))
    eligible_counts = Counter(row["task_id"] for row in selected)
    if len({row["uid"] for row in selected}) != len(selected):
        raise ExportError("duplicate battle UID")
    if per_task_limit is not None:
        counts: Counter[str] = Counter()
        limited = []
        for row in selected:
            if counts[row["task_id"]] < per_task_limit:
                limited.append(row)
                counts[row["task_id"]] += 1
            else:
                skipped["per_task_limit"] += 1
        selected = limited
    if limit is not None:
        skipped["limit"] = len(selected) - min(limit, len(selected))
        selected = selected[:limit]
    if not selected:
        raise ExportError("no completed LLM-judged battles selected")
    if len({row["uid"] for row in selected}) != len(selected):
        raise ExportError("duplicate battle UID")
    orders, alignments = [], []
    sample_assets: dict[str, Asset] = {}
    for battle in selected:
        if not battle.get("model_a") or not battle.get("model_b") or battle["model_a"] == battle["model_b"]:
            raise ExportError("battle must contain two different model names")
        order, alignment = exporter.convert(battle)
        if layout == "sample":
            apply_sample_layout(order, exporter.assets, sample_assets, exporter.asset_base_url, battle["task_id"])
        orders.append(json_line(order))
        alignments.append(json_line(alignment))
    if layout == "sample":
        exporter.assets = sample_assets
    order_text, alignment_text = "".join(orders), "".join(alignments)
    manifest = {
        "schema_version": "trajectory_work_order_export.v1", "battles": len(selected),
        "tasks": len(exporter.used_tasks), "models": sorted({r[k] for r in selected for k in ("model_a", "model_b")}),
        "model_pairs": len({tuple(sorted((r["model_a"], r["model_b"]))) for r in selected}),
        "unique_runs": len(exporter.runs), "turns": sum(len(exporter.tasks[tid]["rubrics"]["turns"])
                                                        for tid in (r["task_id"] for r in selected)),
        "files": len(exporter.assets), "file_bytes": sum(asset.export_size for asset in exporter.assets.values()),
        "skipped": dict(skipped),
        "warnings": [json.loads(warning) for warning in dict.fromkeys(map(json_line, exporter.warnings))],
        "asset_base_url": exporter.asset_base_url, "work_orders_sha256": hashlib.sha256(order_text.encode("utf-8")).hexdigest(),
        "sources": {key: {"path": str(path.resolve()), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
                    for key, path in (("battles", battles), ("tasks", tasks))},
        "layout": layout, "per_task_limit": per_task_limit,
        "include_models": list(model_filter),
        "tasks_without_eligible_battles": sorted({row["task_id"] for row in rows} - set(eligible_counts)),
        "tasks_below_per_task_limit": {task_id: count for task_id, count in sorted(eligible_counts.items())
                                      if per_task_limit is not None and count < per_task_limit},
    }
    manifest["checkpoints_without_critical"] = sum("critical" not in checkpoint for tid in exporter.used_tasks
        for turn in exporter.tasks[tid]["rubrics"]["turns"] for checkpoint in turn["checkpoints"])
    manifest["redacted_assets"] = [
        {"relative_path": relative, "original_sha256": asset.sha256,
         "exported_sha256": asset.export_sha256, "exported_size": asset.export_size}
        for relative, asset in sorted(exporter.assets.items()) if asset.redacted_data is not None
    ]
    if dry_run:
        return manifest
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".work-orders-", dir=out.parent) as temporary:
        stage = Path(temporary) if layout == "sample" else Path(temporary) / "export"
        package = stage / (out.name if layout == "sample" else "package")
        package.mkdir(parents=True)
        jsonl_name = out.name + ".jsonl" if layout == "sample" else "work_orders.jsonl"
        (package / jsonl_name).write_text(order_text, encoding="utf-8")
        for relative, asset in sorted(exporter.assets.items()):
            target = package / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            data = asset.path.read_bytes()
            if hashlib.sha256(data).hexdigest() != asset.sha256:
                raise ExportError("asset changed while exporting")
            target.write_bytes(asset.redacted_data if asset.redacted_data is not None else data)
        alignment_name = out.name + ".alignment.jsonl" if layout == "sample" else "alignment.jsonl"
        manifest_name = out.name + ".manifest.json" if layout == "sample" else "manifest.json"
        packaged_at = datetime.now(ZoneInfo("Asia/Shanghai"))
        zip_name = packaged_at.strftime("%Y%m%d_%H%M%S") + ".zip"
        zip_path = (out.parent if layout == "sample" else out) / zip_name
        if zip_path.exists() or zip_path.is_symlink():
            raise ExportError("ZIP output already exists; retry with a later packaging time")
        manifest.update({"zip_name": zip_name, "zip_path": str(zip_path.resolve()),
                         "packaged_at": packaged_at.isoformat(timespec="seconds")})
        (stage / alignment_name).write_text(alignment_text, encoding="utf-8")
        (stage / manifest_name).write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        with zipfile.ZipFile(stage / zip_name, "x", compression=zipfile.ZIP_DEFLATED) as archive:
            for path in sorted(package.rglob("*")):
                if path.is_file():
                    archive.write(path, path.relative_to(stage).as_posix())
        if layout == "sample":
            # The staging directory is a sibling; a hard link publishes without overwriting a concurrent ZIP.
            try:
                zip_path.hardlink_to(stage / zip_name)
            except FileExistsError:
                raise ExportError("ZIP output already exists; retry with a later packaging time") from None
            for name in (alignment_name, manifest_name):
                (stage / name).rename(out.parent / name)
            package.rename(out)
        else:
            stage.rename(out)
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--battles", type=Path, required=True, help="full Arena battles.jsonl with run_choice")
    parser.add_argument("--tasks", type=Path, required=True, help="task JSONL with shared turn_rubrics.v1")
    parser.add_argument("--out", type=Path, required=True, help="new output directory; existing directories are never overwritten")
    parser.add_argument("--project-root", type=Path, default=ROOT)
    parser.add_argument("--task-assets", type=Path, help="task_assets root, default: next to --tasks")
    parser.add_argument("--asset-base-url", default="", help="HTTP(S) address serving the exported package/ directory")
    parser.add_argument("--layout", choices=("shared", "sample"), default="shared",
                        help="sample: task_id/input and question_id/a/b directories with an HTTPS base URL")
    parser.add_argument("--per-task-limit", type=int, help="keep at most N completed LLM-judged battles per task, sorted by UID")
    parser.add_argument("--include-model", dest="include_models", action="append",
                        help="keep battles where model_a or model_b exactly matches this name; repeat for multiple models")
    parser.add_argument("--limit", type=int, help="export the first N battles in stable task/UID order")
    parser.add_argument("--dry-run", action="store_true", help="validate all selected inputs without writing files")
    args = parser.parse_args()
    try:
        manifest = export_work_orders(**vars(args))
    except (ValueError, OSError, KeyError, TypeError, redaction.RedactionError, zipfile.BadZipFile) as exc:
        print("Export failed: " + redaction.redact_text(str(exc)), file=sys.stderr)
        return 2
    summary = {key: value for key, value in manifest.items() if key not in ("sources", "warnings", "redacted_assets")}
    summary["redacted_asset_count"] = len(manifest["redacted_assets"])
    summary["warning_counts"] = dict(Counter(warning["kind"] for warning in manifest["warnings"]))
    summary["dry_run"] = args.dry_run
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
