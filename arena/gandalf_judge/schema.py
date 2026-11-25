"""Strict schemas for the Arena/Gandalf reactive judge protocol.

Gandalf's original verdict is a binary ``met`` value.  Arena needs a pairwise
verdict for every rubric and two explicit uncertainty states, so this module
validates the adapted schema without requiring Pydantic at runtime.
"""

from __future__ import annotations

import json
import math
from typing import Any, Iterable

from . import PROTOCOL_VERSION

VALID_JUDGMENTS = ("是", "否", "无法判断")
VALID_RESULTS = ("A和B都好", "A比B好", "B比A好", "A和B都不好")


class VerdictValidationError(ValueError):
    """The judge did not produce the exact protocol expected by the runner."""


def _require_dict(value: Any, label: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise VerdictValidationError(f"{label} must be an object")
    return value


def _require_exact_keys(value: dict[str, Any], required: Iterable[str], label: str) -> None:
    expected = set(required)
    actual = set(value)
    missing = sorted(expected - actual)
    extra = sorted(actual - expected)
    if missing:
        raise VerdictValidationError(f"{label} missing fields: {', '.join(missing)}")
    if extra:
        raise VerdictValidationError(f"{label} has unexpected fields: {', '.join(extra)}")


def _nonempty_string(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise VerdictValidationError(f"{label} must be a non-empty string")
    return value.strip()


def _evidence(value: Any, label: str) -> list[str]:
    if not isinstance(value, list) or any(not isinstance(item, str) or not item.strip() for item in value):
        raise VerdictValidationError(f"{label} must be a list of non-empty strings")
    return [item.strip() for item in value]


def _side_verdict(value: Any, label: str) -> dict[str, Any]:
    item = _require_dict(value, label)
    _require_exact_keys(item, ("judgment", "reason", "evidence"), label)
    judgment = item["judgment"]
    if judgment not in VALID_JUDGMENTS:
        raise VerdictValidationError(
            f"{label}.judgment must be one of: {', '.join(VALID_JUDGMENTS)}"
        )
    return {
        "judgment": judgment,
        "reason": _nonempty_string(item["reason"], f"{label}.reason"),
        "evidence": _evidence(item["evidence"], f"{label}.evidence"),
    }


def validate_turn_verdict(
    value: Any,
    *,
    turn_index: int,
    rubric_indices: Iterable[int],
) -> dict[str, Any]:
    """Validate and normalize one judge session's JSON verdict.

    The exact rubric index set is checked so a judge cannot silently omit a
    checkpoint or add an unrequested one.
    """

    item = _require_dict(value, "verdict")
    _require_exact_keys(
        item,
        (
            "schema_version",
            "turn_index",
            "rubric_judgments",
            "turn_result",
            "turn_reason",
            "evidence_sufficient",
        ),
        "verdict",
    )
    if item["schema_version"] != PROTOCOL_VERSION:
        raise VerdictValidationError("unsupported schema_version")
    if type(item["turn_index"]) is not int or item["turn_index"] != turn_index:
        raise VerdictValidationError("turn_index does not match the requested turn")
    if item["turn_result"] not in VALID_RESULTS:
        raise VerdictValidationError(
            f"turn_result must be one of: {', '.join(VALID_RESULTS)}"
        )
    if type(item["evidence_sufficient"]) is not bool:
        raise VerdictValidationError("evidence_sufficient must be a boolean")
    turn_reason = _nonempty_string(item["turn_reason"], "turn_reason")

    raw_judgments = item["rubric_judgments"]
    if not isinstance(raw_judgments, list):
        raise VerdictValidationError("rubric_judgments must be a list")
    expected = list(rubric_indices)
    seen: set[int] = set()
    judgments: list[dict[str, Any]] = []
    for position, raw in enumerate(raw_judgments, start=1):
        row = _require_dict(raw, f"rubric_judgments[{position}]")
        _require_exact_keys(row, ("rubric_index", "a", "b"), f"rubric_judgments[{position}]")
        index = row["rubric_index"]
        if type(index) is not int:
            raise VerdictValidationError(f"rubric_judgments[{position}].rubric_index must be an integer")
        if index in seen:
            raise VerdictValidationError(f"duplicate rubric_index: {index}")
        seen.add(index)
        judgments.append(
            {
                "rubric_index": index,
                "a": _side_verdict(row["a"], f"rubric {index} A"),
                "b": _side_verdict(row["b"], f"rubric {index} B"),
            }
        )
    if seen != set(expected):
        missing = sorted(set(expected) - seen)
        extra = sorted(seen - set(expected))
        details = []
        if missing:
            details.append("missing " + ", ".join(map(str, missing)))
        if extra:
            details.append("unexpected " + ", ".join(map(str, extra)))
        raise VerdictValidationError("rubric index set mismatch: " + "; ".join(details))
    judgments.sort(key=lambda row: row["rubric_index"])
    return {
        "schema_version": PROTOCOL_VERSION,
        "turn_index": turn_index,
        "rubric_judgments": judgments,
        "turn_result": item["turn_result"],
        "turn_reason": turn_reason,
        "evidence_sufficient": item["evidence_sufficient"],
    }


def parse_json_object(text: str) -> Any:
    """Parse judge JSON while rejecting duplicate keys and code fences."""

    stripped = text.strip()
    if stripped.startswith("```") or stripped.endswith("```"):
        raise VerdictValidationError("judge output must be raw JSON without a Markdown fence")

    def duplicate_key(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise VerdictValidationError(f"duplicate JSON field: {key}")
            result[key] = value
        return result

    def invalid_constant(value: str) -> None:
        raise VerdictValidationError(f"non-finite JSON value: {value}")

    try:
        return json.loads(
            stripped,
            object_pairs_hook=duplicate_key,
            parse_constant=invalid_constant,
        )
    except json.JSONDecodeError as exc:
        raise VerdictValidationError(f"invalid judge JSON: {exc.msg}") from exc


def load_and_validate_verdict(path: Any, *, turn_index: int, rubric_indices: Iterable[int]) -> dict[str, Any]:
    """Read a verdict file and apply strict validation."""

    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise VerdictValidationError(f"judge verdict file unavailable: {type(exc).__name__}") from exc
    return validate_turn_verdict(
        parse_json_object(text),
        turn_index=turn_index,
        rubric_indices=rubric_indices,
    )


def ensure_finite_usage(value: Any) -> dict[str, Any]:
    """Keep usage metadata JSON-safe without making it part of the verdict."""

    if not isinstance(value, dict):
        return {}
    result: dict[str, Any] = {}
    for key in ("cost_usd", "prompt_tokens", "completion_tokens", "cache_read_tokens"):
        raw = value.get(key, 0)
        if isinstance(raw, bool) or not isinstance(raw, (int, float)) or not math.isfinite(float(raw)):
            raw = 0
        result[key] = raw
    return result
