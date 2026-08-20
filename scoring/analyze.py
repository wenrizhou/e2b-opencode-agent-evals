"""Analyze annotation results: unknown rate, human-human / human-machine agreement, baseline."""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

ROOT = Path(__file__).resolve().parent


def load_jsonl(path: Path) -> List[Dict]:
    rows = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


def _get_value(ann: Dict, side: str, assertion_id: str) -> Optional[str]:
    block = ((ann.get("assertions") or {}).get(side) or {}).get(assertion_id) or {}
    return block.get("value")


def unknown_rates(results: List[Dict]) -> Dict[str, Dict]:
    """Per-assertion unknown rate across all sides/items."""
    total = Counter()
    unk = Counter()
    for r in results:
        for side, asserts in (r.get("assertions") or {}).items():
            for aid, body in (asserts or {}).items():
                total[aid] += 1
                if (body or {}).get("value") == "unknown":
                    unk[aid] += 1
    out = {}
    for aid, n in total.items():
        out[aid] = {"n": n, "unknown": unk[aid], "unknown_rate": unk[aid] / n if n else 0.0}
    return out


def pairwise_agreement(values_a: List[str], values_b: List[str]) -> Dict:
    """Simple agreement + Cohen's kappa for nominal labels."""
    assert len(values_a) == len(values_b)
    n = len(values_a)
    if n == 0:
        return {"n": 0, "agreement": 0.0, "kappa": 0.0}
    agree = sum(1 for a, b in zip(values_a, values_b) if a == b)
    p_o = agree / n
    labels = set(values_a) | set(values_b)
    # expected agreement
    p_e = 0.0
    for lab in labels:
        p1 = sum(1 for a in values_a if a == lab) / n
        p2 = sum(1 for b in values_b if b == lab) / n
        p_e += p1 * p2
    kappa = (p_o - p_e) / (1 - p_e) if (1 - p_e) > 1e-12 else 0.0
    return {"n": n, "agreement": p_o, "kappa": kappa}


def human_human_agreement(
    results: List[Dict],
    *,
    annotator_a: str,
    annotator_b: str,
) -> Dict[str, Dict]:
    by_item = defaultdict(dict)
    for r in results:
        by_item[r["item_id"]][r.get("annotator_id")] = r

    per_assertion = {}
    catalog_ids = set()
    for r in results:
        for side, asserts in (r.get("assertions") or {}).items():
            catalog_ids.update((asserts or {}).keys())

    for aid in sorted(catalog_ids):
        va, vb = [], []
        for item_id, anns in by_item.items():
            if annotator_a not in anns or annotator_b not in anns:
                continue
            ra, rb = anns[annotator_a], anns[annotator_b]
            # compare each side present in both
            sides = set((ra.get("assertions") or {}).keys()) & set((rb.get("assertions") or {}).keys())
            for side in sides:
                a = _get_value(ra, side, aid)
                b = _get_value(rb, side, aid)
                if a is None or b is None:
                    continue
                va.append(a)
                vb.append(b)
        per_assertion[aid] = pairwise_agreement(va, vb)
    return per_assertion


def human_machine_agreement(
    human_results: List[Dict],
    machine_results: List[Dict],
) -> Dict[str, Dict]:
    """Align on item_id + side + assertion."""
    mach = {}
    for r in machine_results:
        mach[(r["item_id"], r.get("annotator_id", "llm_judge"))] = r
    # if machine uses fixed annotator_id
    mach_by_item = {r["item_id"]: r for r in machine_results}

    catalog_ids = set()
    for r in human_results:
        for asserts in (r.get("assertions") or {}).values():
            catalog_ids.update((asserts or {}).keys())

    out = {}
    for aid in sorted(catalog_ids):
        vh, vm = [], []
        for hr in human_results:
            mr = mach_by_item.get(hr["item_id"])
            if not mr:
                continue
            sides = set((hr.get("assertions") or {}).keys()) & set((mr.get("assertions") or {}).keys())
            for side in sides:
                a = _get_value(hr, side, aid)
                b = _get_value(mr, side, aid)
                if a is None or b is None:
                    continue
                vh.append(a)
                vm.append(b)
        out[aid] = pairwise_agreement(vh, vm)
    return out


def attribution_distribution(results: List[Dict]) -> Dict[str, int]:
    c = Counter()
    for r in results:
        for asserts in (r.get("assertions") or {}).values():
            for body in (asserts or {}).values():
                if (body or {}).get("value") == "no":
                    c[(body or {}).get("attribution") or "MISSING"] += 1
    return dict(c)


def baseline_from_program(grades: List[Dict]) -> Dict:
    """Pure Outcome + program assertions as a dumb baseline 'pass' vector."""
    # treat outcome pass as overall trial pass
    n = len(grades)
    p = sum(1 for g in grades if g.get("outcome_gate", {}).get("passed"))
    return {"n": n, "outcome_pass_rate": p / n if n else 0.0}


def program_vs_human_on_programmable(
    human_results: List[Dict],
    packed_tasks: List[Dict],
) -> Dict[str, Dict]:
    """Compare human labels to program_assertions prefills on overlapping ids."""
    tasks = {t["item_id"]: t for t in packed_tasks}
    per = {}
    ids = set()
    for t in packed_tasks:
        for sys in t.get("systems") or []:
            ids.update((sys.get("program_assertions") or {}).keys())

    for aid in sorted(ids):
        vh, vp = [], []
        for hr in human_results:
            t = tasks.get(hr["item_id"])
            if not t:
                continue
            for sys in t.get("systems") or []:
                side = sys["side"]
                pref = (sys.get("program_assertions") or {}).get(aid) or {}
                hv = _get_value(hr, side, aid)
                pv = pref.get("value")
                if hv is None or pv is None or pv == "unknown":
                    continue
                vh.append(hv)
                vp.append(pv)
        per[aid] = pairwise_agreement(vh, vp)
    return per


def summarize(
    human_path: Path,
    *,
    human_b_path: Optional[Path] = None,
    machine_path: Optional[Path] = None,
    grades_dir: Optional[Path] = None,
    pack_path: Optional[Path] = None,
) -> Dict:
    humans = load_jsonl(human_path)
    report: Dict = {
        "unknown_rates": unknown_rates(humans),
        "attribution": attribution_distribution(humans),
        "n_human": len(humans),
    }
    if human_b_path:
        humans_b = load_jsonl(human_b_path)
        # merge and pick first two annotator ids
        all_h = humans + humans_b
        ids = sorted({r.get("annotator_id") for r in all_h if r.get("annotator_id")})
        if len(ids) >= 2:
            report["human_human"] = human_human_agreement(all_h, annotator_a=ids[0], annotator_b=ids[1])
            report["human_human_annotators"] = ids[:2]
            # macro agreement
            agrs = [v["agreement"] for v in report["human_human"].values() if v["n"] > 0]
            report["human_human_macro_agreement"] = sum(agrs) / len(agrs) if agrs else 0.0
    if machine_path:
        machines = load_jsonl(machine_path)
        report["human_machine"] = human_machine_agreement(humans, machines)
        agrs = [v["agreement"] for v in report["human_machine"].values() if v["n"] > 0]
        report["human_machine_macro_agreement"] = sum(agrs) / len(agrs) if agrs else 0.0
    if grades_dir:
        grades = []
        for p in Path(grades_dir).glob("*.grade.json"):
            grades.append(json.loads(p.read_text(encoding="utf-8")))
        report["baseline_outcome"] = baseline_from_program(grades)
    if pack_path:
        packs = load_jsonl(pack_path)
        report["program_vs_human"] = program_vs_human_on_programmable(humans, packs)
    return report


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser()
    ap.add_argument("--human", required=True)
    ap.add_argument("--human-b", default="")
    ap.add_argument("--machine", default="")
    ap.add_argument("--grades-dir", default="")
    ap.add_argument("--pack", default="")
    ap.add_argument("-o", "--output", default="")
    args = ap.parse_args()
    report = summarize(
        Path(args.human),
        human_b_path=Path(args.human_b) if args.human_b else None,
        machine_path=Path(args.machine) if args.machine else None,
        grades_dir=Path(args.grades_dir) if args.grades_dir else None,
        pack_path=Path(args.pack) if args.pack else None,
    )
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.output:
        Path(args.output).write_text(text, encoding="utf-8")
    print(text)
