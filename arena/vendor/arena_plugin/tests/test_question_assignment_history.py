from __future__ import annotations

from pathlib import Path
from typing import Any

from arena_plugin.engine import ArenaEngine, EngineConfig
from arena_plugin.store import SQLiteStore


def _make_engine(tmp_path: Path) -> ArenaEngine:
    store = SQLiteStore(tmp_path / "arena.sqlite")
    return ArenaEngine.create(
        store,
        model_names=["M01", "M02"],
        session_id="s1",
        config=EngineConfig(batch_size=1, seed=7),
    )


def _questions() -> list[dict[str, Any]]:
    return [
        {
            "question_id": f"Q{i}",
            "question": f"question {i}",
            "model_tag1": "tag-a",
            "model_tag2": "tag-b",
            "model_tag3": "tag-c",
        }
        for i in range(1, 4)
    ]


def _submit_first_slot(engine: ArenaEngine, batch: dict[str, Any]) -> None:
    pair = batch["pairs"][0]
    engine.submit_results(
        batch_id=batch["batch_id"],
        results=[
            {
                "slot_index": pair["slot_index"],
                "model_a": pair["model_a"],
                "model_b": pair["model_b"],
                "question_id": pair["question_id"],
                "outcome": "model_a",
            }
        ],
    )


def test_question_assignment_prefers_unused_questions_per_model_pair(
    tmp_path: Path,
) -> None:
    engine = _make_engine(tmp_path)
    questions = _questions()

    seen: list[str] = []
    for _ in range(len(questions)):
        batch = engine.next_batch(batch_size=1, questions=questions)
        qid = batch["pairs"][0]["question_id"]
        assert qid not in seen
        seen.append(qid)
        _submit_first_slot(engine, batch)

    batch = engine.next_batch(batch_size=1, questions=questions)
    assert batch["pairs"][0]["question_id"] in seen
