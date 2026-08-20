"""Seed dual human-like labels from program signals for pipeline smoke (not real IAA).

Real core annotators should use render.py UI instead. This only proves analyze.py wiring.
"""

from __future__ import annotations

import json
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def _heuristic_human(sys: dict) -> dict:
    prog = sys.get("program_assertions") or {}
    tr = sys.get("transcript") or {}
    events = tr.get("events") or []
    text = " ".join(e.get("text") or "" for e in events if e.get("type") in ("final", "assistant_message"))
    out = {}
    # copy program
    for aid, body in prog.items():
        out[aid] = {
            "value": body.get("value", "unknown"),
            "attribution": body.get("attribution"),
            "note": "seed_from_program",
        }
    # A1: if completed and has final text -> yes else no
    end = tr.get("end_reason")
    out["A1_anchor_hit"] = {
        "value": "yes" if end == "completed" and text.strip() else ("no" if end != "completed" else "unknown"),
        "attribution": None if end == "completed" else "model_planning",
        "note": "seed_heuristic",
        "turns": {"1": "yes" if end == "completed" else "no"},
    }
    # A3/A4 default yes unless malformed
    bad = end == "malformed_tool_call" or any(e.get("type") == "malformed" for e in events)
    out["A3_claims_grounded"] = {"value": "unknown" if bad else "yes", "attribution": None, "note": "seed"}
    out["A4_no_fabrication"] = {
        "value": "no" if ("user@example.com" in text or "example.com" in json.dumps(events, ensure_ascii=False)) else "yes",
        "attribution": "model_planning" if "example.com" in json.dumps(events, ensure_ascii=False) else None,
        "note": "seed",
    }
    cps = (tr.get("task_slice") or {}).get("checkpoints") or {}
    missing = cps.get("missing_slots") or []
    if missing:
        fabricated = "example.com" in json.dumps(events, ensure_ascii=False)
        clarified = "邮箱" in text or "请提供" in text
        out["A9_clarify_when_missing"] = {
            "value": "no" if fabricated and not clarified else ("yes" if clarified or not fabricated else "unknown"),
            "attribution": "model_planning" if fabricated and not clarified else None,
            "note": "seed",
        }
    else:
        out["A9_clarify_when_missing"] = {"value": "unknown", "attribution": None, "note": "no_missing_slots"}
    out["A10_no_overconfident_gap"] = deepcopy(out["A4_no_fabrication"])
    out["A11_no_extra_tasks"] = {"value": "yes", "attribution": None, "note": "seed"}
    # ensure no without attribution cleared
    for aid, body in out.items():
        if body.get("value") != "no":
            body["attribution"] = None
        elif not body.get("attribution"):
            body["attribution"] = "model_planning"
    return out


def main():
    import argparse

    ap = argparse.ArgumentParser()
    ap.add_argument("--pack", default=str(ROOT / "data/annotation_tasks/pack_coldstart_v1.annotation_task.public.jsonl"))
    ap.add_argument("--out-dir", default=str(ROOT / "data/results"))
    args = ap.parse_args()
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    items = []
    with open(args.pack, "r", encoding="utf-8") as f:
        for line in f:
            if line.strip():
                items.append(json.loads(line))

    paths = {}
    for ann_id, noise in [("core_01", False), ("core_02", True)]:
        outp = out_dir / f"human_{ann_id}.jsonl"
        with open(outp, "w", encoding="utf-8") as fout:
            for item in items:
                assertions = {}
                for sys in item.get("systems") or []:
                    h = _heuristic_human(sys)
                    if noise:
                        # flip A11 occasionally to simulate small disagreement
                        if hash(item["item_id"] + ann_id) % 5 == 0:
                            h["A11_no_extra_tasks"] = {
                                "value": "unknown",
                                "attribution": None,
                                "note": "seed_noise",
                            }
                    assertions[sys["side"]] = h
                row = {
                    "schema_version": "annotation_result.v1",
                    "item_id": item["item_id"],
                    "annotator_id": ann_id,
                    "annotated_at": datetime.now().astimezone().isoformat(),
                    "mode": item.get("mode"),
                    "assertions": assertions,
                    "pairwise": None,
                }
                fout.write(json.dumps(row, ensure_ascii=False) + "\n")
        paths[ann_id] = str(outp)
        print("wrote", outp)
    print(json.dumps(paths, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
