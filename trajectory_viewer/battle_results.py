"""Load human/machine battle outcomes for trajectory comparisons."""

from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path
from typing import Any, Iterable


class BattleResultError(ValueError):
    """A battle-result metadata file is invalid."""


class HumanAnnotationError(ValueError):
    """A human annotation export is invalid."""


VERDICT_VALUES = frozenset({"a_better", "b_better", "both_good", "both_bad"})
VERDICT_LABELS = {
    "a_better": "A 比 B 好",
    "b_better": "B 比 A 好",
    "both_good": "A 和 B 都好",
    "both_bad": "A 和 B 都不好",
}


def _records(path: Path) -> Iterable[dict[str, Any]]:
    text = path.read_text(encoding="utf-8")
    if path.suffix.lower() == ".jsonl":
        for line_number, line in enumerate(text.splitlines(), 1):
            if not line.strip():
                continue
            try:
                value = json.loads(line)
            except json.JSONDecodeError as exc:
                raise BattleResultError(f"{path}:{line_number}: invalid JSON") from exc
            if not isinstance(value, dict):
                raise BattleResultError(f"{path}:{line_number}: record must be an object")
            yield value
        return

    try:
        value = json.loads(text)
    except json.JSONDecodeError as exc:
        raise BattleResultError(f"{path}: invalid JSON") from exc
    values = value if isinstance(value, list) else [value]
    for item in values:
        if not isinstance(item, dict):
            raise BattleResultError(f"{path}: record must be an object")
        yield item


def _annotation_records(path: Path) -> Iterable[dict[str, Any]]:
    """Read the nested annotation export used by the human-review platform.

    The export is a JSON object whose values are lists, for example
    ``{"最终结果": [...], "标注结果": [...]}``.  Supporting a plain list and
    JSONL as well keeps the catalog useful for small normalized fixtures.
    """

    text = path.read_text(encoding="utf-8")
    if path.suffix.lower() == ".jsonl":
        for line_number, line in enumerate(text.splitlines(), 1):
            if not line.strip():
                continue
            try:
                value = json.loads(line)
            except json.JSONDecodeError as exc:
                raise HumanAnnotationError(f"{path}:{line_number}: invalid JSON") from exc
            if not isinstance(value, dict):
                raise HumanAnnotationError(f"{path}:{line_number}: record must be an object")
            yield value
        return

    try:
        value = json.loads(text)
    except json.JSONDecodeError as exc:
        raise HumanAnnotationError(f"{path}: invalid JSON") from exc
    if isinstance(value, list):
        values = value
    elif isinstance(value, dict):
        # ``最终结果`` is the authoritative export.  ``标注结果`` is the
        # equivalent pre-final view, while ``质检结果`` often repeats rows
        # with blank values and would otherwise erase real choices when the
        # sections are flattened.
        if isinstance(value.get("最终结果"), list):
            values = value["最终结果"]
        elif isinstance(value.get("标注结果"), list):
            values = value["标注结果"]
        else:
            values = [
                item for name, section in value.items()
                if name not in {"质检结果", "质检确认结果"} and isinstance(section, list)
                for item in section
            ]
    else:
        raise HumanAnnotationError(f"{path}: expected an object or list")
    for item in values:
        if not isinstance(item, dict):
            raise HumanAnnotationError(f"{path}: annotation record must be an object")
        yield item


def _swap_verdict(value: str) -> str:
    return {"a_better": "b_better", "b_better": "a_better"}.get(value, value)


def _label(value: str) -> str:
    return VERDICT_LABELS.get(value, value or "未记录")


class BattleResultCatalog:
    """Resolve a battle result from the two underlying ``session.id`` values."""

    def __init__(self, path: Path | None = None):
        self.path = path.expanduser().resolve() if path is not None else None
        self._by_pair: dict[tuple[str, frozenset[str]], list[dict[str, Any]]] = defaultdict(list)
        if self.path is not None:
            self.load()

    def load(self) -> None:
        if self.path is None:
            return
        rows: dict[tuple[str, frozenset[str]], list[dict[str, Any]]] = defaultdict(list)
        for line_number, row in enumerate(_records(self.path), 1):
            task_id = str(row.get("task_id") or "").strip()
            session_a = str(row.get("session_a") or "").strip()
            session_b = str(row.get("session_b") or "").strip()
            if not task_id or not session_a or not session_b or session_a == session_b:
                raise BattleResultError(
                    f"{self.path}:{line_number}: task_id and two different session IDs are required"
                )
            for field in ("human_verdict", "machine_verdict"):
                value = str(row.get(field) or "").strip()
                if value not in VERDICT_VALUES:
                    raise BattleResultError(f"{self.path}:{line_number}: invalid {field}")
            key = (task_id, frozenset((session_a, session_b)))
            rows[key].append(dict(row))
        self._by_pair = rows

    @staticmethod
    def _session_id(record: dict[str, Any]) -> str:
        session = record.get("session")
        return str(session.get("id") or "").strip() if isinstance(session, dict) else ""

    def resolve(
        self,
        task_id: str,
        left_record: dict[str, Any],
        right_record: dict[str, Any],
    ) -> dict[str, Any]:
        left_session = self._session_id(left_record)
        right_session = self._session_id(right_record)
        if not left_session or not right_session or left_session == right_session:
            return {
                "status": "missing",
                "message": "当前比较缺少两个不同的 session.id，无法匹配对战结果。",
                "battles": [],
            }

        rows = self._by_pair.get((str(task_id), frozenset((left_session, right_session))), [])
        if not rows:
            return {
                "status": "missing",
                "message": "当前选择的两条轨迹没有对应的人评/机评对战记录。",
                "battles": [],
            }

        battles = []
        for row in rows:
            same_direction = (
                left_session == str(row.get("session_a") or "")
                and right_session == str(row.get("session_b") or "")
            )
            human_verdict = str(row.get("human_verdict") or "")
            machine_verdict = str(row.get("machine_verdict") or "")
            machine_reason = str(row.get("machine_reason") or "").strip()
            machine_judge_model = str(row.get("machine_judge_model") or "").strip()
            if not same_direction:
                human_verdict = _swap_verdict(human_verdict)
                machine_verdict = _swap_verdict(machine_verdict)
            battle = {
                "index": row.get("index"),
                "uid": row.get("uid"),
                "task_id": row.get("task_id"),
                "same_direction": same_direction,
                "model_a": left_record.get("model", {}).get("model_id") if same_direction else row.get("model_b"),
                "model_b": right_record.get("model", {}).get("model_id") if same_direction else row.get("model_a"),
                "human_verdict": human_verdict,
                "human_label": _label(human_verdict),
                "machine_verdict": machine_verdict,
                "machine_label": _label(machine_verdict),
                "exact_match": bool(row.get("exact_match")) if same_direction else human_verdict == machine_verdict,
                "coarse_match": bool(row.get("coarse_match")) if same_direction else _coarse(human_verdict) == _coarse(machine_verdict),
                "machine_decided_by": row.get("machine_decided_by"),
                "machine_judge_model": machine_judge_model or None,
                "machine_reason": machine_reason or None,
                "canonical_model_a": row.get("model_a"),
                "canonical_model_b": row.get("model_b"),
                "session_a": left_session,
                "session_b": right_session,
                "canonical_session_a": row.get("session_a"),
                "canonical_session_b": row.get("session_b"),
            }
            battles.append(battle)
        return {
            "status": "available",
            "source": str(self.path) if self.path is not None else None,
            "battles": battles,
        }


HUMAN_VERDICT_LABELS = {
    "A 更好": "a_better",
    "A比B好": "a_better",
    "B 更好": "b_better",
    "B比A好": "b_better",
    "都好": "both_good",
    "A 和 B 都好": "both_good",
    "A和B都好": "both_good",
    "都不好": "both_bad",
    "A 和 B 都不好": "both_bad",
    "A和B都不好": "both_bad",
}
HUMAN_CHECKPOINT_VALUES = frozenset({"yes", "no", "unknown"})


def _human_verdict(value: Any) -> str:
    text = str(value or "").strip()
    return HUMAN_VERDICT_LABELS.get(text, text if text in VERDICT_VALUES else "")


def _human_side(value: Any) -> str:
    side = str(value or "").strip().lower()
    return side if side in {"a", "b"} else ""


class HumanAnnotationCatalog:
    """Resolve saved per-turn/per-checkpoint human review results.

    A current leaderboard export may contain only the global winner.  Older
    detailed exports contain the turn winner and both sides' rubric choices.
    The catalog merges multiple exports by ``question_id`` and lets later
    files replace duplicate rows, so the current global export can be supplied
    after the detailed export.
    """

    def __init__(self, paths: Iterable[Path] | None = None):
        self.paths = tuple(Path(path).expanduser().resolve() for path in (paths or ()))
        self._rows: dict[str, list[dict[str, Any]]] = {}
        if self.paths:
            self.load()

    @staticmethod
    def _question_id(row: dict[str, Any]) -> str:
        value = str(row.get("question_id") or "").strip()
        return value

    @staticmethod
    def _row_key(row: dict[str, Any]) -> tuple[str, str, str, str, str]:
        return (
            str(row.get("question_id") or ""),
            str(row.get("范围") or ""),
            str(row.get("侧别") or ""),
            str(row.get("轮次号") or ""),
            str(row.get("运行标签ID") or row.get("原始标签ID") or ""),
        )

    def load(self) -> None:
        rows_by_question: dict[str, dict[tuple[str, str, str, str, str], dict[str, Any]]] = defaultdict(dict)
        for path in self.paths:
            if not path.is_file():
                raise HumanAnnotationError(f"annotation file not found: {path}")
            for row in _annotation_records(path):
                question_id = self._question_id(row)
                if not question_id:
                    continue
                rows_by_question[question_id][self._row_key(row)] = dict(row)
        self._rows = {
            question_id: list(rows.values())
            for question_id, rows in rows_by_question.items()
        }

    @staticmethod
    def _uid(task_id: str, question_id: str) -> str:
        prefix = f"{task_id}__"
        return question_id[len(prefix):] if question_id.startswith(prefix) else ""

    def resolve(self, task_id: str, uid: str, reverse: bool = False) -> dict[str, Any]:
        question_id = f"{task_id}__{uid}"
        rows = self._rows.get(question_id, [])
        if not rows:
            return {
                "status": "missing",
                "question_id": question_id,
                "message": "当前对战没有导入逐轮、逐 Rubric 的人评记录。",
                "turns": [],
                "overall": None,
            }

        global_rows = [row for row in rows if str(row.get("范围") or "") == "global"]
        overall = next(
            (_human_verdict(row.get("标签结果")) for row in reversed(global_rows)
             if _human_verdict(row.get("标签结果"))),
            "",
        )
        if reverse:
            overall = _swap_verdict(overall)
        turn_rows = [row for row in rows if str(row.get("范围") or "") == "turn"]
        turn_indices = sorted({
            int(str(row.get("轮次号")))
            for row in turn_rows
            if str(row.get("轮次号") or "").isdigit() and int(str(row.get("轮次号"))) > 0
        })
        turns: list[dict[str, Any]] = []
        for turn_index in turn_indices:
            current = [
                row for row in turn_rows
                if str(row.get("轮次号") or "") == str(turn_index)
            ]
            turn_verdict = next(
                (_human_verdict(row.get("标签结果")) for row in current
                 if str(row.get("侧别") or "").strip().lower() == "turn"
                 and _human_verdict(row.get("标签结果"))),
                "",
            )
            sides: dict[str, list[dict[str, Any]]] = {"a": [], "b": []}
            notes: list[str] = []
            for row in current:
                side = _human_side(row.get("侧别"))
                raw_id = str(row.get("原始标签ID") or row.get("运行标签ID") or "").strip()
                result = str(row.get("标签结果") or "").strip().lower()
                if side and not raw_id.endswith(".notes") and result in HUMAN_CHECKPOINT_VALUES:
                    sides[side].append({
                        "checkpoint_id": raw_id.split("#", 1)[0],
                        "question": str(row.get("标签名称") or ""),
                        "dimension": str(row.get("维度") or ""),
                        "critical": str(row.get("关键项") or "").strip() in {"是", "true", "True"},
                        "result": result,
                        "note": "",
                    })
                elif str(row.get("侧别") or "").strip().lower() == "turn":
                    note = str(row.get("标签结果") or "").strip()
                    if str(row.get("标签名称") or "").strip() == "备注" and note:
                        notes.append(note)
            # Attach side-specific notes after collecting checkpoint rows.
            for row in current:
                side = _human_side(row.get("侧别"))
                raw_id = str(row.get("原始标签ID") or row.get("运行标签ID") or "").strip()
                if not side or not raw_id.endswith(".notes"):
                    continue
                base_id = raw_id[:-6]
                note = str(row.get("标签结果") or "").strip()
                if note:
                    for item in sides[side]:
                        if item["checkpoint_id"] == base_id:
                            item["note"] = note
                            break
            if reverse:
                turn_verdict = _swap_verdict(turn_verdict)
                sides["a"], sides["b"] = sides["b"], sides["a"]
            turns.append({
                "turn_index": turn_index,
                "verdict": turn_verdict,
                "sides": sides,
                "notes": notes,
            })
        has_detail = bool(turns and any(item["sides"]["a"] or item["sides"]["b"] for item in turns))
        return {
            "status": "available" if has_detail else ("overall_only" if overall else "partial"),
            "question_id": question_id,
            "source": [str(path) for path in self.paths],
            "message": "" if has_detail else "当前对战只有整场人评结论，未保存逐 Rubric 人评。",
            "turns": turns,
            "overall": overall or None,
        }

    def resolve_many(
        self,
        task_id: str,
        uids: Iterable[str],
        reverse: Iterable[bool] | None = None,
    ) -> dict[str, Any]:
        reverse_values = list(reverse) if reverse is not None else []
        details = [
            self.resolve(task_id, uid, reverse_values[index] if index < len(reverse_values) else False)
            for index, uid in enumerate(uids)
        ]
        available = sum(item["status"] == "available" for item in details)
        return {
            "status": "available" if available else ("overall_only" if details else "missing"),
            "available_count": available,
            "total_count": len(details),
            "battles": details,
            "source": [str(path) for path in self.paths],
        }


def _coarse(value: str) -> str:
    return "tie" if value in {"both_good", "both_bad"} else value
