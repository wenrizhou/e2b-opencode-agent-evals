#!/usr/bin/env python3
"""Copy sidecar assets into the dataset and register their relative paths."""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
from pathlib import Path


def parse_file_mapping(value: str) -> tuple[str, Path]:
    try:
        workspace_path, source_path = value.split("=", 1)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("expected WORKSPACE_PATH=SOURCE_PATH") from exc
    if not workspace_path or not source_path:
        raise argparse.ArgumentTypeError("workspace and source paths must be non-empty")
    return workspace_path, Path(source_path)


def parse_turn_attachment(value: str) -> tuple[int, str]:
    try:
        turn_idx, workspace_path = value.split("=", 1)
        parsed_idx = int(turn_idx)
    except (ValueError, TypeError) as exc:
        raise argparse.ArgumentTypeError("expected TURN_INDEX=WORKSPACE_PATH") from exc
    if parsed_idx < 1 or not workspace_path:
        raise argparse.ArgumentTypeError("turn index must be positive and path non-empty")
    return parsed_idx, workspace_path


def file_sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("tasks", type=Path)
    parser.add_argument("--task-id", required=True)
    parser.add_argument(
        "--asset-dir",
        type=Path,
        help="asset directory relative to the task file (default: task_assets/TASK_ID)",
    )
    parser.add_argument(
        "--file",
        action="append",
        type=parse_file_mapping,
        required=True,
        help="WORKSPACE_PATH=SOURCE_PATH; repeat for each sidecar file",
    )
    parser.add_argument(
        "--turn-attachment",
        action="append",
        type=parse_turn_attachment,
        default=[],
        help="TURN_INDEX=WORKSPACE_PATH; repeat to associate files with a turn",
    )
    args = parser.parse_args()

    tasks_path = args.tasks.resolve()
    task_dir = tasks_path.parent
    asset_dir_relative = args.asset_dir or Path("task_assets") / args.task_id
    if asset_dir_relative.is_absolute():
        raise ValueError("--asset-dir must be relative to the task file")
    asset_dir = (task_dir / asset_dir_relative).resolve()
    try:
        asset_dir.relative_to(task_dir)
    except ValueError as exc:
        raise ValueError("--asset-dir escapes the task file directory") from exc
    asset_dir.mkdir(parents=True, exist_ok=True)

    records = [
        json.loads(line)
        for line in tasks_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    matches = [record for record in records if record.get("task_id") == args.task_id]
    if len(matches) != 1:
        raise ValueError(f"expected exactly one task_id={args.task_id!r}, got {len(matches)}")

    workspace_files = []
    used_names: set[str] = set()
    for workspace_path, source_path in args.file:
        source = source_path.expanduser().resolve()
        if not source.is_file():
            raise ValueError(f"source file not found: {source}")
        asset_name = Path(workspace_path).name
        if asset_name in used_names:
            raise ValueError(f"duplicate asset filename: {asset_name}")
        used_names.add(asset_name)
        destination = asset_dir / asset_name
        shutil.copy2(source, destination)
        workspace_files.append(
            {
                "path": workspace_path,
                "source_path": destination.relative_to(task_dir).as_posix(),
                "sha256": file_sha256(destination),
            }
        )
    matches[0]["workspace_files"] = workspace_files

    paths = {item["path"] for item in workspace_files}
    attachments_by_turn: dict[int, list[str]] = {}
    for turn_idx, workspace_path in args.turn_attachment:
        if workspace_path not in paths:
            raise ValueError(f"turn attachment is not a workspace file: {workspace_path}")
        attachments_by_turn.setdefault(turn_idx, []).append(workspace_path)
    task_turns = {int(turn["idx"]): turn for turn in matches[0].get("turns", [])}
    for turn in task_turns.values():
        turn.pop("attachments", None)
    for turn_idx, attachments in attachments_by_turn.items():
        if turn_idx not in task_turns:
            raise ValueError(f"turn not found: {turn_idx}")
        task_turns[turn_idx]["attachments"] = attachments

    serialized = "\n".join(
        json.dumps(record, ensure_ascii=False, separators=(",", ":"))
        for record in records
    )
    tasks_path.write_text(serialized + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
