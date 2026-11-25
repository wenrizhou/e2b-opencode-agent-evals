"""Deterministic aggregation of per-turn Gandalf verdicts."""

from __future__ import annotations

from typing import Any, Iterable

from .schema import VALID_RESULTS


def _points(result: str) -> tuple[int, int]:
    return {
        "A和B都好": (1, 1),
        "A比B好": (1, 0),
        "B比A好": (0, 1),
        "A和B都不好": (0, 0),
    }[result]


def aggregate_turn_results(turn_results: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate completed turn results into one battle result.

    A disagreement between turns is preserved through ``review_required`` and
    ``conflicting_turns``.  The returned outcome is still one of Arena's four
    labels when enough completed turns exist, so consumers can display it while
    excluding review-required battles from an automated leaderboard.
    """

    rows = list(turn_results)
    completed = [row for row in rows if row.get("status") == "success" and row.get("turn_result") in VALID_RESULTS]
    failed = [row for row in rows if row.get("status") != "success"]
    if not completed:
        return {
            "outcome": None,
            "reason": "没有任何一轮成功完成 judge，无法生成整题结果。",
            "review_required": True,
            "conflicting_turns": [],
            "status": "incomplete",
        }

    labels = [row["turn_result"] for row in completed]
    conflicting = sorted({int(row.get("turn_index") or 0) for row in completed if row["turn_result"] != labels[0]})
    score_a = sum(_points(label)[0] for label in labels)
    score_b = sum(_points(label)[1] for label in labels)
    if score_a > score_b:
        outcome = "A比B好"
    elif score_b > score_a:
        outcome = "B比A好"
    elif score_a > 0:
        outcome = "A和B都好"
    else:
        outcome = "A和B都不好"

    reason_parts = [
        f"共完成 {len(completed)}/{len(rows)} 轮；A 侧汇总分 {score_a}，B 侧汇总分 {score_b}。"
    ]
    for row in completed:
        reason_parts.append(f"第 {row['turn_index']} 轮：{row['turn_result']}。{row.get('turn_reason', '').strip()}")
    if conflicting:
        reason_parts.append("不同轮次的结果存在冲突，需要人工复核。")
    if failed:
        reason_parts.append(f"另有 {len(failed)} 轮因基础设施或 verdict 错误未完成。")
    return {
        "outcome": outcome,
        "reason": " ".join(part for part in reason_parts if part),
        "review_required": bool(conflicting or failed),
        "conflicting_turns": conflicting,
        "status": "success" if not failed else "incomplete",
    }
