"""Pack annotation tasks: anonymize models, inject block B, isolate simulator pack."""

from __future__ import annotations

import json
import random
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Sequence

from graders import grade_transcript, load_assertions_catalog
from normalize import save_transcript

ROOT = Path(__file__).resolve().parent


def strip_block_b(task_slice: Dict) -> Dict:
    """Simulator-visible pack: never include grading_block_b."""
    out = json.loads(json.dumps(task_slice))
    out.pop("grading_block_b", None)
    # also strip expected answers if nested
    if "grading" in out:
        out.pop("grading")
    return out


def simulator_pack(task: Dict) -> Dict:
    """Build pack for user simulator (block A only)."""
    return {
        "schema_version": "simulator_pack.v1",
        "task_id": task.get("id") or task.get("task_id"),
        "persona": task.get("persona"),
        "true_intent": task.get("true_intent"),
        "held_materials": task.get("held_materials"),
        "turns": task.get("turns"),
        "query": task.get("query"),
        "env_public": {
            "workspace_files": (task.get("env") or {}).get("workspace_files"),
        },
        # explicitly no grading / reference
    }


def pack_single(
    transcript: Dict,
    *,
    item_id: str,
    annotator_facing: bool = True,
    pregrade: Optional[Dict] = None,
) -> Dict:
    grade = pregrade or grade_transcript(transcript)
    catalog = load_assertions_catalog()
    human_ids = [
        a["id"]
        for a in catalog.get("assertions") or []
        if a.get("judge") in ("human", "hybrid")
    ]
    # anonymize model
    anon = json.loads(json.dumps(transcript))
    real_model = anon.get("model_id")
    anon["model_id"] = "sys_1"
    anon["model_alias"] = "sys_1"
    if not annotator_facing:
        anon["task_slice"] = strip_block_b(anon.get("task_slice") or {})
    return {
        "schema_version": "annotation_task.v1",
        "item_id": item_id,
        "mode": "single",
        "blind": True,
        "assertions_catalog_version": catalog.get("version"),
        "assertions_to_fill": human_ids if grade.get("enter_human_panel") else [],
        "outcome_gate_blocked": not grade.get("enter_human_panel"),
        "systems": [
            {
                "side": "sys_1",
                "transcript": anon,
                "outcome_gate": grade.get("outcome_gate"),
                "program_assertions": grade.get("program_assertions"),
                "efficiency": grade.get("efficiency"),
            }
        ],
        "block_b": (transcript.get("task_slice") or {}).get("grading_block_b") or {},
        "_mapping": {"sys_1": real_model},
    }


def pack_pairwise(
    transcript_a: Dict,
    transcript_b: Dict,
    *,
    item_id: str,
    rng: Optional[random.Random] = None,
) -> Dict:
    """Pairwise packing — DEFERRED to v2. v1 uses single-trajectory scoring only.

    Kept for future leaderboard validation; not exercised by the v1 pipeline.
    """
    rng = rng or random.Random()
    ga = grade_transcript(transcript_a)
    gb = grade_transcript(transcript_b)
    catalog = load_assertions_catalog()
    human_ids = [
        a["id"]
        for a in catalog.get("assertions") or []
        if a.get("judge") in ("human", "hybrid")
    ]

    left_is_a = rng.random() < 0.5
    sides = (
        [("sys_1", transcript_a, ga), ("sys_2", transcript_b, gb)]
        if left_is_a
        else [("sys_1", transcript_b, gb), ("sys_2", transcript_a, ga)]
    )
    systems = []
    mapping = {}
    for side, tr, g in sides:
        anon = json.loads(json.dumps(tr))
        mapping[side] = anon.get("model_id")
        anon["model_id"] = side
        anon["model_alias"] = side
        systems.append(
            {
                "side": side,
                "transcript": anon,
                "outcome_gate": g.get("outcome_gate"),
                "program_assertions": g.get("program_assertions"),
                "efficiency": g.get("efficiency"),
                "enter_human_panel": g.get("enter_human_panel"),
            }
        )

    both_blocked = (not ga.get("enter_human_panel")) and (not gb.get("enter_human_panel"))
    return {
        "schema_version": "annotation_task.v1",
        "item_id": item_id,
        "mode": "pairwise",
        "blind": True,
        "left_is_first_arg_model": left_is_a,
        "assertions_catalog_version": catalog.get("version"),
        "assertions_to_fill": [] if both_blocked else human_ids,
        "outcome_gate_blocked": both_blocked,
        "systems": systems,
        "block_b": (transcript_a.get("task_slice") or {}).get("grading_block_b")
        or (transcript_b.get("task_slice") or {}).get("grading_block_b")
        or {},
        "_mapping": mapping,
    }


def write_pack(
    items: Sequence[Dict],
    out_dir: Path,
    pack_id: Optional[str] = None,
) -> Dict[str, Path]:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    pack_id = pack_id or datetime.now().strftime("pack_%Y%m%d_%H%M%S")
    tasks_path = out_dir / f"{pack_id}.annotation_task.jsonl"
    mapping_path = out_dir / f"{pack_id}.mapping.jsonl"
    public_path = out_dir / f"{pack_id}.annotation_task.public.jsonl"

    with open(tasks_path, "w", encoding="utf-8") as ft, open(
        mapping_path, "w", encoding="utf-8"
    ) as fm, open(public_path, "w", encoding="utf-8") as fp:
        for item in items:
            mapping = item.pop("_mapping", {})
            fm.write(
                json.dumps(
                    {
                        "item_id": item["item_id"],
                        "mode": item.get("mode"),
                        **mapping,
                        "left_is_first_arg_model": item.get("left_is_first_arg_model"),
                    },
                    ensure_ascii=False,
                )
                + "\n"
            )
            # full (internal)
            ft.write(json.dumps(item, ensure_ascii=False) + "\n")
            # public: keep block_b (annotators need it) but no real model names (already anon)
            fp.write(json.dumps(item, ensure_ascii=False) + "\n")

    meta = {
        "pack_id": pack_id,
        "n_items": len(items),
        "tasks": str(tasks_path),
        "mapping": str(mapping_path),
        "public": str(public_path),
    }
    (out_dir / f"{pack_id}.meta.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return {"tasks": tasks_path, "mapping": mapping_path, "public": public_path}


if __name__ == "__main__":
    import argparse
    from normalize import normalize, load_transcript

    ap = argparse.ArgumentParser()
    ap.add_argument("transcripts", nargs="+")
    ap.add_argument("--out", default=str(ROOT / "data" / "annotation_tasks"))
    ap.add_argument("--pairwise", action="store_true")
    args = ap.parse_args()
    txs = []
    for p in args.transcripts:
        raw = json.loads(Path(p).read_text(encoding="utf-8"))
        txs.append(raw if raw.get("schema_version") == "transcript.v1" else normalize(raw))
    items = []
    if args.pairwise:
        if len(txs) < 2:
            raise SystemExit("pairwise needs >=2 transcripts")
        for i in range(0, len(txs) - 1, 2):
            items.append(
                pack_pairwise(txs[i], txs[i + 1], item_id=f"pair_{i//2:03d}")
            )
    else:
        for i, t in enumerate(txs):
            items.append(pack_single(t, item_id=f"single_{i:03d}"))
    paths = write_pack(items, Path(args.out))
    print(json.dumps({k: str(v) for k, v in paths.items()}, ensure_ascii=False, indent=2))
