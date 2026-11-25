"""Build the per-turn reactive judge prompt."""

from __future__ import annotations

from pathlib import Path
from string import Template
from typing import Any

from . import PROTOCOL_VERSION

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_TEMPLATE = ROOT / "prompts" / "judge_turn_pair_gandalf_v1.md"


def _as_list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _assistant_text(log: dict[str, Any]) -> str:
    values = log.get("assistant_text")
    if isinstance(values, str):
        return values.strip()
    chunks = [str(item).strip() for item in _as_list(values) if str(item).strip()]
    return "\n\n".join(chunks)


def _turn_log(record: dict[str, Any], turn_index: int) -> dict[str, Any]:
    logs = record.get("turn_logs")
    if not isinstance(logs, list):
        logs = record.get("completed_turns")
    for log in logs or []:
        if isinstance(log, dict) and int(log.get("idx") or 0) == turn_index:
            return log
    return {}


def _turn_definition(task: dict[str, Any], turn_index: int) -> dict[str, Any]:
    turns = task.get("turns") if isinstance(task.get("turns"), list) else []
    for turn in turns:
        if isinstance(turn, dict) and int(turn.get("idx") or 0) == turn_index:
            return turn
    return {}


def _rubric_turn(task: dict[str, Any], turn_index: int) -> dict[str, Any]:
    rubrics = task.get("rubrics") if isinstance(task.get("rubrics"), dict) else {}
    turns = rubrics.get("turns") if isinstance(rubrics.get("turns"), list) else []
    for turn in turns:
        if isinstance(turn, dict) and int(turn.get("turn_index") or 0) == turn_index:
            return turn
    # Some early rubric files omitted turn_index and relied on order.
    if 1 <= turn_index <= len(turns) and isinstance(turns[turn_index - 1], dict):
        return turns[turn_index - 1]
    return {}


def _format_diff(diff: Any) -> str:
    diff = diff if isinstance(diff, dict) else {}
    labels = (("created", "新增"), ("modified", "修改"), ("deleted", "删除"))
    rows: list[str] = []
    for key, label in labels:
        values = sorted(str(item) for item in _as_list(diff.get(key)) if str(item))
        rows.extend(f"- {label}: {value}" for value in values)
    return "\n".join(rows) if rows else "- 无记录"


def _changes(log: dict[str, Any]) -> str:
    """Format the path-only diff recorded by run_task_eval.

    This is an index from ``turn_logs[].workspace_diff``. It is useful as a
    hint, but the judge must verify it against previous/current files.
    """

    return _format_diff(log.get("workspace_diff"))


def _actual_changes(manifest: dict[str, Any] | None) -> str:
    if not isinstance(manifest, dict):
        return "- 未提供 materializer diff；请直接比较 previous/current"
    if manifest.get("diff_available") is False:
        return "- 无法计算：previous 或 current 状态不可用；请根据状态说明使用‘无法判断’"
    return _format_diff(manifest.get("diff"))


def _state_note(manifest: dict[str, Any] | None, state: str) -> str:
    if not isinstance(manifest, dict):
        return "未提供状态清单；请检查目录是否可用，无法确认时使用‘无法判断’"
    value = manifest.get(state)
    if not isinstance(value, dict):
        return "状态清单缺失；无法确认时使用‘无法判断’"
    if value.get("available") is False:
        return f"不可用：{value.get('unavailable_reason') or '没有可验证的历史状态'}"
    source = value.get("source_kind") or "unknown"
    turn = value.get("source_turn")
    attachments = value.get("applied_attachments") or []
    suffix = f"；本轮注入附件：{', '.join(map(str, attachments))}" if attachments else ""
    return f"可用（来源={source}，来源轮次={turn if turn is not None else '初始工作区'}）{suffix}"


def build_context(
    *,
    task: dict[str, Any],
    record_a: dict[str, Any],
    record_b: dict[str, Any],
    turn_index: int,
    workspace_root: Path,
    workspace_manifest_a: dict[str, Any] | None = None,
    workspace_manifest_b: dict[str, Any] | None = None,
) -> dict[str, Any]:
    rubric_turn = _rubric_turn(task, turn_index)
    checkpoints = rubric_turn.get("checkpoints") if isinstance(rubric_turn.get("checkpoints"), list) else []
    rubric_rows: list[str] = []
    rubric_indices: list[int] = []
    for position, checkpoint in enumerate(checkpoints, start=1):
        if not isinstance(checkpoint, dict):
            continue
        question = str(checkpoint.get("question") or "").strip()
        if not question:
            raise ValueError(f"turn {turn_index} rubric {position} has an empty question")
        rubric_rows.append(f"[{position}] {question}")
        rubric_indices.append(position)
    if not rubric_rows:
        raise ValueError(f"turn {turn_index} has no rubric checkpoints")

    log_a = _turn_log(record_a, turn_index)
    log_b = _turn_log(record_b, turn_index)
    turn_definition = _turn_definition(task, turn_index)
    question = str(log_a.get("user_message") or log_b.get("user_message") or turn_definition.get("user_message") or rubric_turn.get("user_message") or "").strip()
    if not question:
        raise ValueError(f"turn {turn_index} has no user question")
    workspace_root = workspace_root.resolve()
    return {
        "protocol_version": PROTOCOL_VERSION,
        "turn_index": turn_index,
        "question": question,
        "rubrics": "\n".join(rubric_rows),
        "rubric_indices": rubric_indices,
        "answer_a": _assistant_text(log_a) or "（本轮没有助手文本输出）",
        "answer_b": _assistant_text(log_b) or "（本轮没有助手文本输出）",
        "changes_a": _changes(log_a),
        "changes_b": _changes(log_b),
        "actual_changes_a": _actual_changes(workspace_manifest_a),
        "actual_changes_b": _actual_changes(workspace_manifest_b),
        "agent_a_path": str(workspace_root / "agent_a" / "current"),
        "agent_b_path": str(workspace_root / "agent_b" / "current"),
        "agent_a_current_path": str(workspace_root / "agent_a" / "current"),
        "agent_a_previous_path": str(workspace_root / "agent_a" / "previous"),
        "agent_b_current_path": str(workspace_root / "agent_b" / "current"),
        "agent_b_previous_path": str(workspace_root / "agent_b" / "previous"),
        "agent_a_previous_note": _state_note(workspace_manifest_a, "previous"),
        "agent_a_current_note": _state_note(workspace_manifest_a, "current"),
        "agent_b_previous_note": _state_note(workspace_manifest_b, "previous"),
        "agent_b_current_note": _state_note(workspace_manifest_b, "current"),
        "workspace_root": str(workspace_root),
        "verdict_path": str(workspace_root / "metadata" / "verdict.json"),
    }


def render_prompt(context: dict[str, Any], template_path: Path | None = None) -> str:
    template = (template_path or DEFAULT_TEMPLATE).read_text(encoding="utf-8")
    return Template(template).substitute({key: str(value) for key, value in context.items()})


def build_prompt(**kwargs: Any) -> tuple[str, dict[str, Any]]:
    template_path = kwargs.pop("template_path", None)
    context = build_context(**kwargs)
    return render_prompt(context, template_path=template_path), context
