#!/usr/bin/env python3
"""Build the cold-start annotation pack (v1, single-trajectory scoring).

Each item = one trial of one model on one task. No pairwise. Model identity is
anonymized to sys_1 and the real model is recorded only in the mapping file.
Within a task the two models are shuffled into A/B slots so slot position does
not leak which system is stronger.
"""

from __future__ import annotations

import argparse
import json
import random
from pathlib import Path
from typing import Dict, List

from pack import pack_single, write_pack

ROOT = Path(__file__).resolve().parent


def load_transcripts(run_dir: Path, trial: str, models: List[str]) -> Dict[str, Dict[str, Dict]]:
    """Return {task_id: {model: transcript}} for the given trial suffix."""
    tdir = run_dir / "transcripts"
    by_task: Dict[str, Dict[str, Dict]] = {}
    for p in sorted(tdir.glob(f"*__{trial}.json")):
        stem = p.stem  # e.g. cs_case_geocode__mock-llm__t1
        parts = stem.split("__")
        if len(parts) != 3:
            continue
        task_id, model, _ = parts
        if model not in models:
            continue
        by_task.setdefault(task_id, {})[model] = json.loads(p.read_text(encoding="utf-8"))
    return by_task


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--run-dir", default=str(ROOT / "data/batch_runs/run_20260814_155550"))
    ap.add_argument("--trial", default="t1")
    ap.add_argument("--models", default="mock-llm,weak-mock-llm")
    ap.add_argument("--out", default=str(ROOT / "data/annotation_tasks"))
    ap.add_argument("--pack-id", default="pack_coldstart_v1")
    ap.add_argument("--seed", type=int, default=20260817)
    args = ap.parse_args()

    models = [m.strip() for m in args.models.split(",") if m.strip()]
    rng = random.Random(args.seed)
    by_task = load_transcripts(Path(args.run_dir), args.trial, models)

    items = []
    for task_id in sorted(by_task):
        present = [m for m in models if m in by_task[task_id]]
        slots = list(present)
        rng.shuffle(slots)
        for slot, model in zip(["a", "b"], slots):
            tr = by_task[task_id][model]
            item_id = f"single_{task_id}__{slot}"
            items.append(pack_single(tr, item_id=item_id))

    paths = write_pack(items, Path(args.out), pack_id=args.pack_id)
    print(json.dumps({"n_items": len(items), **{k: str(v) for k, v in paths.items()}}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
