"""Regression tests for the completion-rate partial-results gate.

Covers the scenario where 23 of 24 scheduled judgments come back: the plugin
should auto-finalize at the configured completion rate so ``next_batch`` is no
longer blocked, while still accepting the late 24th submission afterwards.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Iterable

import pytest

from arena_plugin.engine import ArenaEngine, EngineConfig, SessionConflict
from arena_plugin.store import SQLiteStore


MODELS = [f"M{i:02d}" for i in range(1, 11)]


def _make_engine(tmp_path: Path, *, threshold: float = 0.90, batch_size: int = 24) -> ArenaEngine:
    store = SQLiteStore(tmp_path / "arena.sqlite")
    cfg = EngineConfig(
        batch_size=batch_size,
        completion_rate_threshold=threshold,
        seed=7,
    )
    return ArenaEngine.create(store, model_names=MODELS, session_id="s1", config=cfg)


def _slot_rows(pairs: Iterable[dict[str, Any]], count: int) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for pair in list(pairs)[:count]:
        rows.append(
            {
                "slot_index": pair["slot_index"],
                "model_a": pair["model_a"],
                "model_b": pair["model_b"],
                "outcome": "model_a",
            }
        )
    return rows


def test_partial_results_below_threshold_keeps_batch_pending(tmp_path: Path) -> None:
    engine = _make_engine(tmp_path)
    batch = engine.next_batch(batch_size=24)
    assert batch["batch_size"] == 24
    rows = _slot_rows(batch["pairs"], count=21)  # 21 / 24 = 0.875 < 0.90

    resp = engine.submit_partial_results(batch_id=batch["batch_id"], results=rows)

    assert resp["completed"] == 21
    assert resp["total"] == 24
    assert resp["required_completed_slots"] == 22
    assert resp["finalized_now"] is False
    assert resp["batch_finalized"] is False
    assert resp["leaderboard"] is not None
    assert len(engine.store.list_battles(engine.session_id)) == 21
    with pytest.raises(SessionConflict):
        engine.next_batch(batch_size=24)


def test_partial_results_single_vote_refreshes_leaderboard_before_batch_finalized(tmp_path: Path) -> None:
    engine = _make_engine(tmp_path)
    batch = engine.next_batch(batch_size=24)
    row = _slot_rows(batch["pairs"], count=1)

    resp = engine.submit_partial_results(batch_id=batch["batch_id"], results=row)

    assert resp["completed"] == 1
    assert resp["finalized_now"] is False
    assert resp["batch_finalized"] is False
    assert resp["leaderboard"] is not None
    assert len(engine.store.list_battles(engine.session_id)) == 1


def test_partial_results_at_threshold_auto_finalizes(tmp_path: Path) -> None:
    engine = _make_engine(tmp_path)
    batch = engine.next_batch(batch_size=24)
    rows = _slot_rows(batch["pairs"], count=22)  # 22 / 24 = 0.9166... >= 0.90

    resp = engine.submit_partial_results(batch_id=batch["batch_id"], results=rows)

    assert resp["completed"] == 22
    assert resp["finalized_now"] is True
    assert resp["batch_finalized"] is True
    assert resp["leaderboard"] is not None
    assert len(engine.store.list_battles(engine.session_id)) == 22
    next_batch = engine.next_batch(batch_size=24)
    assert next_batch["batch_id"] != batch["batch_id"]


def test_partial_results_late_arrival_still_recorded(tmp_path: Path) -> None:
    engine = _make_engine(tmp_path)
    batch = engine.next_batch(batch_size=24)

    finalize_rows = _slot_rows(batch["pairs"], count=22)
    finalize_resp = engine.submit_partial_results(
        batch_id=batch["batch_id"], results=finalize_rows
    )
    assert finalize_resp["finalized_now"] is True
    battles_after_finalize = len(engine.store.list_battles(engine.session_id))
    assert battles_after_finalize == 22

    # Issue the next batch — straggler answers will continue to arrive while
    # the new batch is already in flight.
    engine.next_batch(batch_size=24)

    late_pair = batch["pairs"][22]
    late_row = {
        "slot_index": late_pair["slot_index"],
        "model_a": late_pair["model_a"],
        "model_b": late_pair["model_b"],
        "outcome": "model_b",
    }
    late_resp = engine.submit_partial_results(
        batch_id=batch["batch_id"], results=[late_row]
    )
    assert late_resp["batch_finalized"] is True
    assert late_resp["finalized_now"] is False
    assert late_resp["late_battles_inserted"] == 1
    assert late_resp["accepted_slots"] == [late_pair["slot_index"]]
    assert len(engine.store.list_battles(engine.session_id)) == battles_after_finalize + 1


def test_partial_results_resubmit_is_idempotent(tmp_path: Path) -> None:
    engine = _make_engine(tmp_path)
    batch = engine.next_batch(batch_size=24)
    rows = _slot_rows(batch["pairs"], count=22)
    engine.submit_partial_results(batch_id=batch["batch_id"], results=rows)

    duplicate_resp = engine.submit_partial_results(
        batch_id=batch["batch_id"], results=rows[:1]
    )
    # Slot already materialized; resubmission must not double-count.
    assert duplicate_resp["finalized_now"] is False
    assert duplicate_resp["late_battles_inserted"] == 0
    assert duplicate_resp["skipped"][0]["reason"] == "already_materialized"


def test_partial_results_outcome_correction_after_immediate_materialize_is_idempotent(tmp_path: Path) -> None:
    engine = _make_engine(tmp_path)
    batch = engine.next_batch(batch_size=24)
    pairs = list(batch["pairs"])

    initial = [
        {
            "slot_index": pairs[0]["slot_index"],
            "model_a": pairs[0]["model_a"],
            "model_b": pairs[0]["model_b"],
            "outcome": "model_a",
        }
    ]
    engine.submit_partial_results(batch_id=batch["batch_id"], results=initial)

    corrected = [
        {
            "slot_index": pairs[0]["slot_index"],
            "model_a": pairs[0]["model_a"],
            "model_b": pairs[0]["model_b"],
            "outcome": "model_b",
        }
    ]
    resp = engine.submit_partial_results(batch_id=batch["batch_id"], results=corrected)
    assert resp["accepted_slots"] == []
    assert resp["finalized_now"] is False
    assert resp["late_battles_inserted"] == 0
    assert resp["skipped"][0]["reason"] == "already_materialized"
    assert len(engine.store.list_battles(engine.session_id)) == 1


def test_partial_results_blank_does_not_overwrite_existing(tmp_path: Path) -> None:
    engine = _make_engine(tmp_path)
    batch = engine.next_batch(batch_size=24)
    pairs = list(batch["pairs"])

    resp_first = engine.submit_partial_results(
        batch_id=batch["batch_id"],
        results=[
            {
                "slot_index": pairs[0]["slot_index"],
                "model_a": pairs[0]["model_a"],
                "model_b": pairs[0]["model_b"],
                "outcome": "model_a",
            }
        ],
    )
    assert resp_first["completed"] == 1

    resp_blank = engine.submit_partial_results(
        batch_id=batch["batch_id"],
        results=[
            {
                "slot_index": pairs[0]["slot_index"],
                "model_a": pairs[0]["model_a"],
                "model_b": pairs[0]["model_b"],
            }
        ],
    )
    assert resp_blank["completed"] == 1
    assert any(
        s.get("reason") == "already_materialized" for s in resp_blank["skipped"]
    )


def test_completion_rate_threshold_validation() -> None:
    with pytest.raises(ValueError):
        EngineConfig(completion_rate_threshold=0.0)
    with pytest.raises(ValueError):
        EngineConfig(completion_rate_threshold=1.5)
    cfg = EngineConfig(completion_rate_threshold=0.5)
    assert cfg.required_completed_slots(24) == 12
    cfg_default = EngineConfig()
    assert cfg_default.required_completed_slots(24) == 22
    assert cfg_default.required_completed_slots(1) == 1
