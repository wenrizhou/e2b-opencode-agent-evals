"""Assign question-bank items to scheduled model pairs."""

from __future__ import annotations

import json
import random
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from arena_plugin.core.scheduler import ScheduledPair

QUESTION_TAG_KEYS = ("model_tag1", "model_tag2", "model_tag3")
QuestionTagLevel = Literal["auto", "model_tag1", "model_tag2", "model_tag3"]


@dataclass(frozen=True)
class QuestionRecord:
    """One row from the classified question bank."""

    question_id: str
    source_question_id: Any | None
    question: str
    reference_answer: Any | None
    tags: dict[str, str | None]
    raw: dict[str, Any]

    @classmethod
    def from_dict(cls, d: dict[str, Any], index: int) -> QuestionRecord:
        return cls(
            question_id=f"q{index:06d}",
            source_question_id=d.get("序号"),
            question=_norm_str(d.get("题目")) or "",
            reference_answer=d.get("参考答案"),
            tags={key: _norm_str(d.get(key)) for key in QUESTION_TAG_KEYS},
            raw=dict(d),
        )

    def tag_for_level(self, level: QuestionTagLevel) -> tuple[str, str]:
        """Return (effective level, value), falling back to coarser tags."""
        levels: tuple[str, ...]
        if level == "auto":
            levels = ("model_tag3", "model_tag2", "model_tag1")
        elif level == "model_tag3":
            levels = ("model_tag3", "model_tag2", "model_tag1")
        elif level == "model_tag2":
            levels = ("model_tag2", "model_tag1")
        else:
            levels = ("model_tag1",)
        for key in levels:
            value = self.tags.get(key)
            if value:
                return key, value
        return "untagged", "untagged"

    def to_json_dict(self) -> dict[str, Any]:
        return {
            "question_id": self.question_id,
            "source_question_id": self.source_question_id,
            "question": self.question,
            "reference_answer": self.reference_answer,
            "question_tags": dict(self.tags),
        }


@dataclass(frozen=True)
class AssignedQuestionPair:
    """A scheduled pair plus one assigned question."""

    scheduled_pair: ScheduledPair
    question: QuestionRecord
    question_assignment_reason: str

    def to_json_dict(self) -> dict[str, Any]:
        return {
            **self.scheduled_pair.to_json_dict(),
            **self.question.to_json_dict(),
            "question_assignment_reason": self.question_assignment_reason,
        }


def _norm_str(v: Any) -> str | None:
    if v is None:
        return None
    s = str(v).strip()
    return s or None


def load_questions(path: str | Path) -> list[QuestionRecord]:
    """Load classified question-bank JSONL rows and assign stable local IDs."""
    p = Path(path)
    out: list[QuestionRecord] = []
    with p.open(encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            out.append(QuestionRecord.from_dict(json.loads(line), len(out) + 1))
    return out


def assign_questions_to_pairs(
    pairs: list[ScheduledPair],
    questions: list[QuestionRecord],
    *,
    rng: random.Random | None = None,
    tag_level: QuestionTagLevel = "auto",
    pair_question_counts: dict[tuple[str, str], Counter[str]] | None = None,
) -> list[AssignedQuestionPair]:
    """
    Assign one question per scheduled pair, balancing use across question tags.

    For each unordered model pair, unseen questions are preferred across the
    whole session. Reuse is allowed only after that pair has exhausted the bank.
    A question is also used at most once in a batch when enough questions are
    available.
    """
    if not pairs:
        return []
    if not questions:
        raise ValueError("question bank is empty")

    rng = rng or random.Random()
    grouped: dict[tuple[str, str], list[QuestionRecord]] = defaultdict(list)
    for q in questions:
        grouped[q.tag_for_level(tag_level)].append(q)

    pair_question_counts = pair_question_counts or {}
    used_question_ids: set[str] = set()
    tag_counts: dict[tuple[str, str], int] = defaultdict(int)
    assigned: list[AssignedQuestionPair] = []

    for _pair in pairs:
        pair_key = tuple(sorted((_pair.model_a, _pair.model_b)))
        historical_counts = pair_question_counts.setdefault(pair_key, Counter())
        available_groups = [
            key
            for key, items in grouped.items()
            if any(
                q.question_id not in used_question_ids
                and historical_counts[q.question_id] == 0
                for q in items
            )
        ]
        reused = False
        if not available_groups:
            available_groups = [
                key
                for key, items in grouped.items()
                if any(q.question_id not in used_question_ids for q in items)
            ]
            reused = True
        if not available_groups:
            available_groups = list(grouped.keys())

        min_count = min(tag_counts[key] for key in available_groups)
        candidate_groups = [
            key for key in available_groups if tag_counts[key] == min_count
        ]
        chosen_group = rng.choice(sorted(candidate_groups))
        unused_items = [
            q
            for q in grouped[chosen_group]
            if q.question_id not in used_question_ids
            and historical_counts[q.question_id] == 0
        ]
        if unused_items:
            question = rng.choice(unused_items)
        else:
            candidate_items = [
                q for q in grouped[chosen_group] if q.question_id not in used_question_ids
            ]
            if candidate_items:
                min_seen = min(historical_counts[q.question_id] for q in candidate_items)
                least_seen = [
                    q for q in candidate_items if historical_counts[q.question_id] == min_seen
                ]
                question = rng.choice(least_seen)
            else:
                min_seen = min(historical_counts[q.question_id] for q in grouped[chosen_group])
                least_seen = [
                    q
                    for q in grouped[chosen_group]
                    if historical_counts[q.question_id] == min_seen
                ]
                question = rng.choice(least_seen)

        used_question_ids.add(question.question_id)
        historical_counts[question.question_id] += 1
        tag_counts[chosen_group] += 1
        effective_level, _ = chosen_group
        reason = f"balanced_by_{effective_level}"
        if reused:
            reason = f"{reason}_reused"
        assigned.append(
            AssignedQuestionPair(
                scheduled_pair=_pair,
                question=question,
                question_assignment_reason=reason,
            )
        )

    return assigned
