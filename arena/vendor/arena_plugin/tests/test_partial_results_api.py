"""HTTP-layer smoke test for ``POST /sessions/{sid}/batches/{bid}/partial_results``."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from arena_plugin import api as api_module


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("ARENA_PLUGIN_DB_TYPE", "sqlite")
    monkeypatch.setenv("ARENA_PLUGIN_DB", str(tmp_path / "arena.sqlite"))
    api_module._store_singleton = None  # type: ignore[attr-defined]
    return TestClient(api_module.app)


def test_partial_results_endpoint_finalizes_batch(client: TestClient) -> None:
    create_resp = client.post(
        "/sessions",
        json={
            "session_id": "demo",
            "model_names": [f"M{i:02d}" for i in range(1, 11)],
            "config": {
                "batch_size": 24,
                "completion_rate_threshold": 0.9,
                "seed": 11,
            },
        },
    )
    assert create_resp.status_code == 201, create_resp.text

    batch_resp = client.post("/sessions/demo/next_batch", json={"batch_size": 24})
    assert batch_resp.status_code == 200, batch_resp.text
    batch = batch_resp.json()
    pairs = batch["pairs"]
    assert all("slot_index" in p for p in pairs), "next_batch must expose slot_index"

    rows = [
        {
            "slot_index": p["slot_index"],
            "model_a": p["model_a"],
            "model_b": p["model_b"],
            "outcome": "model_a",
        }
        for p in pairs[:22]
    ]
    submit = client.post(
        f"/sessions/demo/batches/{batch['batch_id']}/partial_results",
        json={"results": rows},
    )
    assert submit.status_code == 200, submit.text
    body = submit.json()
    assert body["finalized_now"] is True
    assert body["batch_finalized"] is True
    assert body["completed"] == 22

    # Late 23rd result should still be accepted as a late battle.
    late_row = {
        "slot_index": pairs[22]["slot_index"],
        "model_a": pairs[22]["model_a"],
        "model_b": pairs[22]["model_b"],
        "outcome": "model_b",
    }
    late_resp = client.post(
        f"/sessions/demo/batches/{batch['batch_id']}/partial_results",
        json={"results": [late_row]},
    )
    assert late_resp.status_code == 200, late_resp.text
    late_body = late_resp.json()
    assert late_body["batch_finalized"] is True
    assert late_body["late_battles_inserted"] == 1

    # And next_batch is no longer blocked.
    follow_up = client.post("/sessions/demo/next_batch", json={"batch_size": 24})
    assert follow_up.status_code == 200, follow_up.text
    assert follow_up.json()["batch_id"] != batch["batch_id"]


def test_direct_results_endpoint_refreshes_leaderboard_after_one_vote(client: TestClient) -> None:
    create_resp = client.post(
        "/sessions",
        json={
            "session_id": "direct-demo",
            "model_names": ["1:10", "2:20", "3:30"],
            "config": {
                "listing_gates": {
                    "min_votes": 1,
                    "max_ci_width": 1000.0,
                    "max_rating_delta_last3": 1000000000.0,
                },
            },
        },
    )
    assert create_resp.status_code == 201, create_resp.text

    submit = client.post(
        "/sessions/direct-demo/direct_results",
        json={
            "results": [
                {
                    "model_a": "1:10",
                    "model_b": "2:20",
                    "outcome": "model_a",
                }
            ]
        },
    )
    assert submit.status_code == 200, submit.text
    body = submit.json()
    rows = body["leaderboard"]["rows_publication"] or body["leaderboard"]["rows_fit"]
    assert body["accepted"] == 1
    assert body["stability_checkpoint"]["total_battles"] == 1
    assert len(rows) == 2
