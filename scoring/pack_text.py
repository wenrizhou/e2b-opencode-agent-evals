#!/usr/bin/env python3
"""Pack text multi-turn trajectories + per-item rubrics into annotation tasks.

Differs from `pack.py` in one key way: grading is driven by a rubric that ships
*with the item* (`grading_mode = per_item_rubric`) instead of a shared assertion
catalog. Each turn carries its own binary checkpoints plus that turn's block B.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Dict, List, Optional

from graders import grade_transcript
from pack import write_pack

ROOT = Path(__file__).resolve().parent


def _turn_events(transcript: Dict) -> Dict[int, Dict]:
    """Collapse events into {turn_idx: {user, assistant}}."""
    turns: Dict[int, Dict] = {}
    for e in transcript.get("events") or []:
        idx = e.get("turn")
        if not idx:
            continue
        slot = turns.setdefault(idx, {"idx": idx, "user": "", "assistant": ""})
        if e.get("type") == "user_message":
            slot["user"] = e.get("text") or ""
        elif e.get("type") == "assistant_message":
            slot["assistant"] = e.get("text") or ""
    return turns


def pack_text_item(
    transcript: Dict,
    rubric: Dict,
    *,
    item_id: str,
    pregrade: Optional[Dict] = None,
) -> Dict:
    grade = pregrade or grade_transcript(transcript)

    anon = json.loads(json.dumps(transcript))
    real_model = anon.get("model_id")
    anon["model_id"] = "sys_1"
    anon["model_alias"] = "sys_1"

    block_b = (transcript.get("task_slice") or {}).get("grading_block_b") or {}
    ref_by_turn = {r["idx"]: r for r in (block_b.get("per_turn") or [])}
    convo = _turn_events(anon)

    entered = bool(grade.get("enter_human_panel"))
    turns_out: List[Dict] = []
    for t in rubric.get("turns") or []:
        idx = t["idx"]
        ref = ref_by_turn.get(idx, {})
        turns_out.append(
            {
                "idx": idx,
                "user_query": t.get("user_query") or convo.get(idx, {}).get("user", ""),
                "assistant_reply": convo.get(idx, {}).get("assistant", ""),
                "answer_unique": t.get("answer_unique"),
                # evaluator-only reference for this turn
                "block_b": {
                    "reference_answer": ref.get("reference_answer", ""),
                    "materials_text": ref.get("materials_text", ""),
                    "material_url": ref.get("material_url", ""),
                },
                "checkpoints": t.get("checkpoints") or [],
            }
        )

    n_cp = sum(len(t["checkpoints"]) for t in turns_out)
    return {
        "schema_version": "annotation_task.v1",
        "item_id": item_id,
        "mode": "single",
        "grading_mode": "per_item_rubric",
        "modality": "text_multiturn",
        "blind": True,
        "category": (transcript.get("task_slice") or {}).get("category"),
        "rubric": {
            "task_id": rubric.get("task_id"),
            "review_status": rubric.get("review_status"),
            "generated_by": rubric.get("generated_by"),
            "n_checkpoints": n_cp,
            "turns": turns_out if entered else [],
        },
        # the shared assertion catalog is not used in this mode
        "assertions_catalog_version": None,
        "assertions_to_fill": [],
        "outcome_gate_blocked": not entered,
        "systems": [
            {
                "side": "sys_1",
                "transcript": anon,
                "outcome_gate": grade.get("outcome_gate"),
                "program_assertions": grade.get("program_assertions") or {},
                "efficiency": grade.get("efficiency"),
                "enter_human_panel": entered,
            }
        ],
        "block_b": block_b,
        "_mapping": {"sys_1": real_model},
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--run-dir", default=str(ROOT / "data" / "text_runs" / "run_v1"))
    ap.add_argument("--rubrics", default=str(ROOT / "data" / "rubrics"))
    ap.add_argument("--out", default=str(ROOT / "data" / "annotation_tasks"))
    ap.add_argument("--pack-id", default="pack_text_v1")
    args = ap.parse_args()

    tdir = Path(args.run_dir) / "transcripts"
    rdir = Path(args.rubrics)

    items = []
    missing_rubric = []
    for p in sorted(tdir.glob("*.json")):
        tr = json.loads(p.read_text(encoding="utf-8"))
        task_id = tr.get("task_id")
        rpath = rdir / f"{task_id}.rubric.json"
        if not rpath.is_file():
            missing_rubric.append(task_id)
            continue
        rub = json.loads(rpath.read_text(encoding="utf-8"))
        items.append(pack_text_item(tr, rub, item_id=f"text_{task_id}"))

    if not items:
        raise SystemExit("no items packed (missing rubrics?)")

    paths = write_pack(items, Path(args.out), pack_id=args.pack_id)
    n_cp = sum(i["rubric"]["n_checkpoints"] for i in items)
    print(
        json.dumps(
            {
                "n_items": len(items),
                "total_checkpoints": n_cp,
                "missing_rubric": missing_rubric,
                **{k: str(v) for k, v in paths.items()},
            },
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
