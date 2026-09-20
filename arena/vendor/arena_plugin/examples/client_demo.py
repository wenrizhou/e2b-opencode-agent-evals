"""End-to-end demo: drive the arena_plugin HTTP API from a Python client.

Usage:
    1. In one shell:  python -m arena_plugin.server --db /tmp/arena_demo.sqlite
    2. In another:    python examples/client_demo.py [--base-url http://localhost:8000]

The demo simulates a web frontend:
    1. POST /sessions with N=10 model names.
    2. Loop: POST /sessions/{sid}/next_batch -> POST .../results
       Each "result" is a synthetic outcome (deterministic Bernoulli on rank
       offset between A and B), so the run terminates once the stability
       checkpoint reports max(CI/2) <= 18 OR max(spread) < 4 (or hits
       --max-iters as a safety stop).
    3. POST /sessions/{sid}/models with two newcomers.
    4. Continue the loop until stable again, then freeze one model.
    5. Print final leaderboard + stability trace summary.

The script intentionally has no judge model and no question bank dependency:
synthetic outcomes are good enough to exercise the full state machine.
"""

from __future__ import annotations

import argparse
import json
import random
import sys
import time
from typing import Any, Mapping

import urllib.error
import urllib.request


# --- tiny HTTP helper ------------------------------------------------------


class HttpClient:
    def __init__(self, base_url: str) -> None:
        self.base_url = base_url.rstrip("/")

    def request(
        self,
        method: str,
        path: str,
        json_body: Mapping[str, Any] | None = None,
    ) -> Any:
        url = f"{self.base_url}{path}"
        data = None
        headers = {"Accept": "application/json"}
        if json_body is not None:
            data = json.dumps(json_body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url=url, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req) as resp:
                payload = resp.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(
                f"HTTP {exc.code} {method} {path}: {body}"
            ) from exc
        if not payload:
            return None
        return json.loads(payload)


# --- synthetic judge -------------------------------------------------------


def synthetic_outcome(
    *,
    model_a: str,
    model_b: str,
    truth: dict[str, float],
    tie_prob: float,
    rng: random.Random,
) -> str:
    """Return one of the four arena outcomes using BT-style logistic on truth."""
    u = rng.random()
    if u < tie_prob:
        return "A和B都好" if rng.random() < 0.5 else "A和B都不好"
    r_a = truth.get(model_a, 1000.0)
    r_b = truth.get(model_b, 1000.0)
    p_a = 1.0 / (1.0 + 10 ** ((r_b - r_a) / 400.0))
    return "A比B好" if rng.random() < p_a else "B比A好"


# --- demo loop -------------------------------------------------------------


def run_until_stable(
    *,
    client: HttpClient,
    session_id: str,
    truth: dict[str, float],
    rng: random.Random,
    max_iters: int,
    tie_prob: float = 0.2,
    label: str = "phase",
) -> dict[str, Any]:
    last: dict[str, Any] = {}
    for it in range(1, max_iters + 1):
        batch = client.request("POST", f"/sessions/{session_id}/next_batch", {"batch_size": 32})
        bid = batch["batch_id"]
        results = [
            {
                "model_a": pair["model_a"],
                "model_b": pair["model_b"],
                "outcome": synthetic_outcome(
                    model_a=pair["model_a"],
                    model_b=pair["model_b"],
                    truth=truth,
                    tie_prob=tie_prob,
                    rng=rng,
                ),
            }
            for pair in batch["pairs"]
        ]
        ack = client.request(
            "POST",
            f"/sessions/{session_id}/batches/{bid}/results",
            {"results": results},
        )
        cp = ack["stability_checkpoint"] or {}
        print(
            f"[{label}] iter={it:>3} batch={bid[:8]}"
            f" listed={cp.get('listed_models')}"
            f" max_ci/2={cp.get('max_ci_half_width'):.2f}"
            if isinstance(cp.get("max_ci_half_width"), (int, float))
            else f"[{label}] iter={it:>3} batch={bid[:8]} (no checkpoint yet)"
        )
        last = ack
        if ack["stable"]:
            print(f"[{label}] -> stable at iter={it}")
            break
    else:
        print(f"[{label}] -> hit max_iters={max_iters} without reaching stable")
    return last


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://localhost:8000")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--max-iters", type=int, default=80)
    parser.add_argument("--initial-models", type=int, default=10)
    parser.add_argument("--new-models", type=int, default=2)
    parser.add_argument(
        "--session-id",
        default=None,
        help="Override the auto-generated session id (handy for inspection).",
    )
    args = parser.parse_args(argv)

    client = HttpClient(args.base_url)
    rng = random.Random(args.seed)

    # Synthetic ground-truth ratings for N models, evenly spaced.
    initial_models = [f"M{i:02d}" for i in range(1, args.initial_models + 1)]
    truth = {name: 1000.0 + 60.0 * (idx - len(initial_models) / 2.0)
             for idx, name in enumerate(initial_models)}

    # 1. create session
    session_id = args.session_id or f"demo-{int(time.time())}"
    print(f"[setup] base_url={args.base_url} session_id={session_id}")
    session = client.request(
        "POST",
        "/sessions",
        {
            "session_id": session_id,
            "model_names": initial_models,
            "config": {
                "batch_size": 32,
                "cold_start_exposure_threshold": 20,
                "stability_ci_half_width": 18.0,
                "stability_rank_spread": 4,
                "seed": args.seed,
            },
        },
    )
    print(f"[setup] phase={session['current_phase']} models={len(session['models'])}")

    # 2. cold start + convergence
    run_until_stable(
        client=client,
        session_id=session_id,
        truth=truth,
        rng=rng,
        max_iters=args.max_iters,
        label="cold/conv",
    )

    # 3. add new models
    new_names = [f"NEW{i:02d}" for i in range(1, args.new_models + 1)]
    base_rating = 1000.0
    for i, name in enumerate(new_names):
        truth[name] = base_rating + 30.0 * (i + 1)

    print(f"\n[add_models] adding {new_names}")
    add_resp = client.request(
        "POST",
        f"/sessions/{session_id}/models",
        {"model_names": new_names},
    )
    print(f"[add_models] phase={add_resp['phase']} added={add_resp['added']}")

    # 4. converge again with the larger pool
    run_until_stable(
        client=client,
        session_id=session_id,
        truth=truth,
        rng=rng,
        max_iters=args.max_iters,
        label="boost",
    )

    # 5. freeze the worst-rated model and dump the final leaderboard
    lb_payload = client.request("GET", f"/sessions/{session_id}/leaderboard")
    rows = (lb_payload.get("leaderboard") or {}).get("rows_fit") or []
    if rows:
        worst = max(rows, key=lambda r: r.get("rawRank_i", 0))
        print(f"\n[freeze] freezing worst model: {worst['model']}")
        client.request(
            "POST",
            f"/sessions/{session_id}/models/{worst['model']}/freeze",
        )

    final = client.request("GET", f"/sessions/{session_id}/leaderboard")
    trace = client.request("GET", f"/sessions/{session_id}/stability_trace")
    print("\n=== Final leaderboard ===")
    for r in (final.get("leaderboard") or {}).get("rows_publication") or (
        final.get("leaderboard") or {}
    ).get("rows_fit") or []:
        print(
            f"rank={r['rawRank_i']:>2} {r['model']:>10}"
            f" rating={r['r_i']:.2f} CI=[{r['r_lower_i']:.1f},{r['r_upper_i']:.1f}]"
            f" spread=[{r['bestRank_i']},{r['worstRank_i']}] votes={r['N_vote_i']}"
            f" status={r['status_i']}"
        )
    print(
        f"\n=== Stability checkpoints ({len(trace['checkpoints'])} total) ==="
    )
    for cp in trace["checkpoints"][-5:]:
        print(
            f"iter={cp['iteration']:>3} battles={cp['total_battles']:>5}"
            f" listed={cp['listed_models']} max_ci/2={cp['max_ci_half_width']:.2f}"
            f" max_spread={cp['max_rank_spread']} stable={cp['is_stable']}"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
