from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from arena_plugin import api as api_module
from arena_plugin.core.leaderboard import LeaderboardRow
from arena_plugin.core.state import ModelStatus
from arena_plugin.engine import ArenaEngine, EngineConfig, SessionStateError
from arena_plugin.store import SQLiteStore


def _make_engine(tmp_path: Path, model_names: list[str] | None = None) -> ArenaEngine:
    store = SQLiteStore(tmp_path / "arena.sqlite")
    return ArenaEngine.create(
        store,
        model_names=model_names or ["M01", "M02"],
        session_id="s1",
        config=EngineConfig(seed=7),
    )


def _row(model: str, *, ci_width: float, best_rank: int, worst_rank: int) -> LeaderboardRow:
    return LeaderboardRow(
        model=model,
        rating=1000.0,
        rating_lower=1000.0 - ci_width / 2.0,
        rating_upper=1000.0 + ci_width / 2.0,
        ci_width=ci_width,
        variance=1.0,
        raw_rank=best_rank,
        best_rank=best_rank,
        worst_rank=worst_rank,
        n_vote=30,
        status=ModelStatus.listed,
    )


def test_add_models_still_requires_stable_by_default(tmp_path: Path) -> None:
    engine = _make_engine(tmp_path)

    with pytest.raises(SessionStateError):
        engine.add_models(["NEW01"])


def test_allow_unstable_adds_model_into_shared_cold_start_pool(tmp_path: Path) -> None:
    engine = _make_engine(tmp_path)

    resp = engine.add_models(["NEW01"], allow_unstable=True)

    assert resp["phase"] == "cold_start"
    assert resp["stable"] is False
    status = engine.status()
    assert {m["name"] for m in status["models"]} == {"M01", "M02", "NEW01"}
    assert next(m for m in status["models"] if m["name"] == "NEW01")["is_new"] is True

    batch = engine.next_batch(batch_size=6)
    assert batch["phase"] == "cold_start"
    assert batch["session_phase"] == "cold_start"
    assert batch["cold_start_complete"] is False
    assert any("NEW01" in (p["model_a"], p["model_b"]) for p in batch["pairs"])


def test_add_models_api_accepts_allow_unstable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ARENA_PLUGIN_DB_TYPE", "sqlite")
    monkeypatch.setenv("ARENA_PLUGIN_DB", str(tmp_path / "arena.sqlite"))
    api_module._store_singleton = None  # type: ignore[attr-defined]
    client = TestClient(api_module.app)

    create_resp = client.post(
        "/sessions",
        json={"session_id": "demo", "model_names": ["M01", "M02"]},
    )
    assert create_resp.status_code == 201, create_resp.text

    rejected = client.post(
        "/sessions/demo/models",
        json={"model_names": ["NEW01"]},
    )
    assert rejected.status_code == 422

    accepted = client.post(
        "/sessions/demo/models",
        json={"model_names": ["NEW01"], "allow_unstable": True},
    )
    assert accepted.status_code == 201, accepted.text
    assert accepted.json()["phase"] == "cold_start"


def test_stability_accepts_ci_or_rank_spread(tmp_path: Path) -> None:
    engine = _make_engine(tmp_path)

    stable_by_spread = engine._build_checkpoint(
        iteration=1,
        active_names=["M01", "M02"],
        battle_records=[],
        rows=[
            _row("M01", ci_width=100.0, best_rank=1, worst_rank=3),
            _row("M02", ci_width=100.0, best_rank=1, worst_rank=3),
        ],
    )
    assert stable_by_spread.is_stable is True

    stable_by_ci = engine._build_checkpoint(
        iteration=1,
        active_names=["M01", "M02"],
        battle_records=[],
        rows=[
            _row("M01", ci_width=36.0, best_rank=1, worst_rank=5),
            _row("M02", ci_width=36.0, best_rank=1, worst_rank=5),
        ],
    )
    assert stable_by_ci.is_stable is True

    unstable = engine._build_checkpoint(
        iteration=1,
        active_names=["M01", "M02"],
        battle_records=[],
        rows=[
            _row("M01", ci_width=38.0, best_rank=1, worst_rank=5),
            _row("M02", ci_width=38.0, best_rank=1, worst_rank=5),
        ],
    )
    assert unstable.is_stable is False
