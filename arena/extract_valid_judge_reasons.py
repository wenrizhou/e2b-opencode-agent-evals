#!/usr/bin/env python3
"""Extract judge reasons that match the current first 300-second leaderboard runs."""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import gzip

from build_leaderboard import normalized_row

DECISIVE = frozenset(("A比B好", "B比A好"))
TIES = frozenset(("A和B都好", "A和B都不好"))


def read_jsonl(path: Path) -> list[dict]:
    blob = path.read_bytes()
    if path.suffix == ".gz":
        blob = gzip.decompress(blob)
    return [json.loads(line) for line in blob.decode("utf-8").splitlines() if line.strip()]


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _same_run(choice: dict, selected_run: dict) -> bool:
    if not isinstance(choice, dict) or not isinstance(selected_run, dict):
        return False
    if choice.get("file") != selected_run.get("file"):
        return False
    selected_sha = selected_run.get("sha256")
    choice_sha = choice.get("sha256")
    return not choice_sha or choice_sha == selected_sha


def _matches_first_300s(battle: dict, full: dict, selected: dict[str, dict[str, dict]]) -> bool:
    for side in ("a", "b"):
        model = battle[f"model_{side}"]
        task_id = battle["task_id"]
        run = selected.get(model, {}).get(task_id)
        if not run:
            return False
        if run.get("attempt") != 0 or run.get("budget") != 300:
            return False
        if not _same_run(full.get("run_choice", {}).get(side), run):
            return False
    return True


def _projection(row: dict) -> dict:
    """Use the same normalized identity as the leaderboard pool."""
    return normalized_row(row)


def _reason_record(battle: dict, full: dict) -> dict:
    loser_side = "b" if battle["outcome"] == "A比B好" else "a"
    return {
        "uid": battle["uid"],
        "task_id": battle["task_id"],
        "model_a": battle["model_a"],
        "model_b": battle["model_b"],
        "outcome": battle["outcome"],
        "loser_side": loser_side,
        "loser_model": battle[f"model_{loser_side}"],
        "reason": full["reason"].strip(),
        "run_choice": full.get("run_choice", {}),
        "source_archive": full.get("_source_archive"),
    }


def filter_records(battles: list[dict], full_rows: list[dict],
                   selected: dict[str, dict[str, dict]]) -> tuple[list[dict], Counter]:
    """Filter in battle-pool order and return concise reason records plus audit counts."""
    counts = Counter()
    by_uid: dict[str, dict] = {}
    for full in full_rows:
        uid = full.get("uid")
        if not uid:
            counts["invalid_full_record"] += 1
            continue
        old = by_uid.get(uid)
        if old is not None:
            if old.get("reason") != full.get("reason") or _projection(old) != _projection(full):
                raise ValueError(f"conflicting full records for uid {uid}")
            continue
        by_uid[uid] = full

    result = []
    for battle in battles:
        outcome = battle.get("outcome")
        if outcome in TIES:
            counts["tie"] += 1
            continue
        if battle.get("decided_by") != "judge" or outcome not in DECISIVE:
            counts["automatic_or_nonjudge"] += 1
            continue
        full = by_uid.get(battle.get("uid"))
        if full is None:
            counts["missing_full_record"] += 1
            continue
        if _projection(battle) != _projection(full):
            counts["full_record_mismatch"] += 1
            continue
        if not _matches_first_300s(battle, full, selected):
            counts["first_300s_mismatch"] += 1
            continue
        if not isinstance(full.get("reason"), str) or not full["reason"].strip():
            counts["missing_reason"] += 1
            continue
        result.append(_reason_record(battle, full))
        counts["included"] += 1
    return result, counts


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--battles", type=Path, required=True)
    parser.add_argument("--run-manifest", type=Path, required=True)
    parser.add_argument("--full-archive", type=Path, nargs="+", required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--manifest-out", type=Path)
    args = parser.parse_args(argv)

    battles = read_jsonl(args.battles)
    full_rows = []
    for archive in args.full_archive:
        for row in read_jsonl(archive):
            row = dict(row)
            row["_source_archive"] = str(archive.resolve())
            full_rows.append(row)
    run_manifest = json.loads(args.run_manifest.read_text(encoding="utf-8"))
    selected = run_manifest.get("selected", {})
    records, counts = filter_records(battles, full_rows, selected)

    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("w", encoding="utf-8") as stream:
        for record in records:
            stream.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")

    manifest_path = args.manifest_out or args.out.with_name(args.out.stem + "_manifest.json")
    manifest = {
        "schema_version": "valid_judge_reasons.v1",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "battles": str(args.battles.resolve()),
        "battles_sha256": sha256(args.battles),
        "run_manifest": str(args.run_manifest.resolve()),
        "run_manifest_sha256": sha256(args.run_manifest),
        "full_archives": [{"path": str(p.resolve()), "sha256": sha256(p)} for p in args.full_archive],
        "counts": dict(counts),
        "included_records": len(records),
        "policy": {
            "include": "decisive outcome + decided_by=judge + exact current first 300s run choice + nonempty reason",
            "exclude_ties": sorted(TIES),
            "exclude_automatic": "decided_by != judge",
            "exclude_run_mismatch": "run_choice does not match selected attempt=0 budget=300 run",
            "order": "same as battles input",
        },
    }
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"output": str(args.out.resolve()), "manifest": str(manifest_path.resolve()),
                      "counts": dict(counts)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
