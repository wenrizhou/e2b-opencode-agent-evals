#!/usr/bin/env python3
"""Batch trajectory coordinator with 2400s initial and 4800s timeout retry.

This entry point intentionally keeps `arena/gen_trajectories.py` untouched. It reuses
the existing scheduler, manifests, preflight, redaction, and resume behavior, while
pinning this experiment's timeout policy:

1. each model turn first waits up to 2400 seconds;
2. if GNU timeout returns EXIT:124, the whole task is retried once at 4800 seconds;
3. if the 4800-second attempt still fails, the batch records the failure and continues.

The runner already writes `turn_logs[].elapsed_s`; this experiment additionally writes
`turn_timings` so timed-out turns are also represented in failure records.
"""

from __future__ import annotations

import signal
import sys
import threading
from pathlib import Path
from typing import Any

import gen_trajectories as base


INITIAL_TURN_WAIT_SECONDS = 2400
RETRY_TURN_WAIT_SECONDS = 4800


_base_experiment_manifest = base.experiment_manifest


def experiment_manifest(plan: base.Plan, env: dict[str, str]) -> dict[str, Any]:
    """Extend the standard manifest with this experiment's timeout policy."""
    manifest = _base_experiment_manifest(plan, env)
    manifest["runtime"]["OPENCODE_TURN_WAIT"] = str(INITIAL_TURN_WAIT_SECONDS)
    manifest["runtime"]["OPENCODE_RETRY_TURN_WAIT"] = str(RETRY_TURN_WAIT_SECONDS)
    manifest["code_sha256"]["gen_trajectories_adaptive_timeout.py"] = base.file_sha256(
        Path(__file__).resolve()
    )
    return manifest


base.experiment_manifest = experiment_manifest


def parse_args(argv: list[str] | None = None) -> base.argparse.Namespace:
    """Reuse the standard CLI, then pin the initial turn wait to this experiment."""
    args = base.parse_args(argv)
    args.turn_wait = INITIAL_TURN_WAIT_SECONDS
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        plan = base.build_plan(args)
        total = len(plan.models) * len(plan.tasks)
        print(f"Plan: {len(plan.models)} models x {len(plan.tasks)} tasks = {total} jobs")
        print(
            f"Timeout policy: initial={INITIAL_TURN_WAIT_SECONDS}s, "
            f"retry={RETRY_TURN_WAIT_SECONDS}s; failed retries continue to the next task"
        )
        print(
            f"Concurrency: total={plan.concurrency}, "
            f"per-model={plan.per_model_concurrency}; connection={plan.connection_mode}"
        )
        for model in plan.models:
            print(
                f"  {model['name']}: gateway "
                f"{'configured' if model['gateway_model_id'] else 'NOT CONFIGURED'}"
            )
        print("Output: " + str(plan.out))
        if args.dry_run:
            print("Dry run: no credentials loaded, no output written, no sandbox created.")
            return 0

        environment = base.load_environment(args.env_file)
        environment["OPENCODE_TURN_WAIT"] = str(INITIAL_TURN_WAIT_SECONDS)
        environment["OPENCODE_RETRY_TURN_WAIT"] = str(RETRY_TURN_WAIT_SECONDS)

        stop = threading.Event()

        def interrupt(signum: int, frame: Any) -> None:
            stop.set()

        old_handlers = {
            sig: signal.signal(sig, interrupt) for sig in (signal.SIGINT, signal.SIGTERM)
        }
        try:
            rows = base.execute(plan, environment, stop=stop)
        finally:
            for sig, handler in old_handlers.items():
                signal.signal(sig, handler)

        if stop.is_set():
            return 130
        return 0 if all(row["status"] == "completed" for row in rows) else 1
    except (ValueError, OSError, RuntimeError, ImportError) as exc:
        if isinstance(exc, (ValueError, RuntimeError)) and type(exc) in (
            ValueError,
            RuntimeError,
        ):
            print("Generation stopped: " + str(exc), file=sys.stderr)
        else:
            print(
                "Generation stopped: " + type(exc).__name__
                + "; check configuration and interpreter",
                file=sys.stderr,
            )
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
