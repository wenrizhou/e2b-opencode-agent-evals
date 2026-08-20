#!/usr/bin/env python3
"""Run a text agent through the multi-turn task bank and emit transcript.v1 traces.

Only block A (the per-turn user query) is ever sent to the system under test.
Block B (source materials + reference answer) is carried into `task_slice` for the
evaluator side only, and must be stripped before anything reaches a simulator.

Turns inside one task are sequential (the conversation carries over); different
tasks run in parallel.
"""

from __future__ import annotations

import argparse
import json
import os
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional

from judge import call_chat
from normalize import _empty_transcript, redact, save_transcript

ROOT = Path(__file__).resolve().parent

SYSTEM_PROMPT = "你是一个有帮助的中文助手，正在和用户进行多轮对话。请直接回答用户的问题。"


def load_env(env_path: Path) -> None:
    if not env_path.is_file():
        return
    for line in env_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        os.environ.setdefault(k.strip(), v.strip().strip('"'))


def run_task(
    task: Dict,
    *,
    base_url: str,
    api_key: str,
    model: str,
    trial_index: int = 1,
    system_prompt: str = SYSTEM_PROMPT,
) -> Dict:
    """Play the whole conversation and return a transcript.v1 dict."""
    task_id = task["task_id"]
    messages: List[Dict] = [{"role": "system", "content": system_prompt}]
    events: List[Dict] = []
    idx = 0
    end_reason = "completed"
    errors = 0
    started = time.time()

    for turn in task.get("turns") or []:
        query = turn["block_a"]["user_query"]
        events.append({"idx": idx, "type": "user_message", "turn": turn["idx"], "text": redact(query)})
        idx += 1
        messages.append({"role": "user", "content": query})

        t0 = time.time()
        try:
            reply = call_chat(base_url, api_key, model, messages, timeout=180)
        except Exception as e:  # noqa: BLE001
            errors += 1
            end_reason = "error"
            events.append(
                {
                    "idx": idx,
                    "type": "stop",
                    "turn": turn["idx"],
                    "text": f"llm_error: {e}",
                    "reason": "llm_error",
                }
            )
            idx += 1
            break

        elapsed = round(time.time() - t0, 2)
        events.append(
            {
                "idx": idx,
                "type": "assistant_message",
                "turn": turn["idx"],
                "text": redact(reply),
                "elapsed_s": elapsed,
            }
        )
        idx += 1
        messages.append({"role": "assistant", "content": reply})

    # the last assistant message doubles as the final deliverable
    assistants = [e for e in events if e["type"] == "assistant_message"]
    if assistants and end_reason == "completed":
        events.append(
            {
                "idx": idx,
                "type": "final",
                "turn": assistants[-1]["turn"],
                "text": assistants[-1]["text"],
            }
        )
        idx += 1

    n_turns = len(task.get("turns") or [])
    total_elapsed = round(time.time() - started, 2)
    t = _empty_transcript(
        trial_id=f"{task_id}__{model}__t{trial_index}",
        task_id=task_id,
        model_id=model,
        trial_index=trial_index,
        source="text_multiturn_run",
        end_reason=end_reason,
        events=events,
    )
    t["outcome"]["elapsed_s"] = total_elapsed
    t["efficiency"] = {
        "llm_turns": len(assistants),
        "tool_calls": 0,
        "tokens_total": 0,
        "elapsed_s": total_elapsed,
        "tool_error_rate": 0.0,
    }
    t["task_slice"] = {
        "query": (task["turns"][0]["block_a"]["user_query"] if task.get("turns") else ""),
        "category": task.get("category"),
        "modality": task.get("modality"),
        "turns": [
            {"idx": tn["idx"], "user_query": tn["block_a"]["user_query"]}
            for tn in task.get("turns") or []
        ],
        "checkpoints": {
            # text-only bank: no tools, no artifacts. Completeness is the gate.
            "required_tools": [],
            "artifacts": [],
            "irreversible_tools": [],
            "missing_slots": [],
            "expected_turns": n_turns,
        },
        "grading_block_b": {
            "per_turn": [
                {
                    "idx": tn["idx"],
                    "reference_answer": tn["block_b"]["reference_answer"],
                    "materials_text": tn["block_b"]["materials_text"],
                    "material_url": tn["block_b"]["material_url"],
                    "answer_unique": tn["block_b"]["answer_unique"],
                }
                for tn in task.get("turns") or []
            ]
        },
    }
    t["completed_turns"] = len(assistants)
    return t


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--taskbank", default=str(ROOT / "data" / "taskbank"))
    ap.add_argument("--out", default="")
    ap.add_argument("--model", default="")
    ap.add_argument("--trials", type=int, default=1)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()

    load_env(ROOT.parent / "sandbox-image" / ".env")
    base = os.environ.get("EVAL_LLM_BASE_URL", "")
    key = os.environ.get("EVAL_LLM_API_KEY", "")
    model = args.model or os.environ.get("EVAL_LLM_MODEL", "")
    if not (base and key and model):
        raise SystemExit("missing EVAL_LLM_BASE_URL / EVAL_LLM_API_KEY / EVAL_LLM_MODEL")

    tb = Path(args.taskbank)
    tasks = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(tb.glob("tb_*.json"))]
    if args.limit:
        tasks = tasks[: args.limit]

    run_dir = Path(args.out) if args.out else ROOT / "data" / "text_runs" / datetime.now().strftime("run_%Y%m%d_%H%M%S")
    (run_dir / "transcripts").mkdir(parents=True, exist_ok=True)

    jobs = [(t, i) for t in tasks for i in range(1, args.trials + 1)]
    print(f"[run] {len(tasks)} tasks x {args.trials} trial(s) = {len(jobs)} conversations, model={model}", flush=True)

    rows = []
    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        futs = {
            ex.submit(run_task, t, base_url=base, api_key=key, model=model, trial_index=i): (t, i)
            for t, i in jobs
        }
        for fut in as_completed(futs):
            task, i = futs[fut]
            try:
                tr = fut.result()
            except Exception as e:  # noqa: BLE001
                print(f"[fail] {task['task_id']} t{i}: {e}", flush=True)
                continue
            path = run_dir / "transcripts" / f"{tr['trial_id']}.json"
            save_transcript(tr, path)
            rows.append(
                {
                    "task_id": tr["task_id"],
                    "trial_index": i,
                    "end_reason": tr["end_reason"],
                    "completed_turns": tr.get("completed_turns"),
                    "expected_turns": task["n_turns"],
                    "elapsed_s": tr["efficiency"]["elapsed_s"],
                }
            )
            print(
                f"[ok] {tr['task_id']} t{i} turns={tr.get('completed_turns')}/{task['n_turns']} "
                f"end={tr['end_reason']} {tr['efficiency']['elapsed_s']}s",
                flush=True,
            )

    (run_dir / "rows.jsonl").write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8"
    )
    summary = {
        "run_dir": str(run_dir),
        "model": model,
        "n_conversations": len(rows),
        "completed": sum(1 for r in rows if r["end_reason"] == "completed"),
        "full_turns": sum(1 for r in rows if r["completed_turns"] == r["expected_turns"]),
    }
    (run_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
