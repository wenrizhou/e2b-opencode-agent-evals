#!/usr/bin/env python3
"""Export Agent Arena battles through the vendored text-Arena BT implementation.

BT export is offline; explicitly requested postprocessing can call a judge. See LEADERBOARD.md.
"""

from __future__ import annotations

import argparse
import csv
import gzip
import hashlib
import importlib.metadata
import io
import json
import math
import os
import re
import sys
import tempfile
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


ARENA = Path(__file__).resolve().parent
PLUGIN = ARENA / "vendor" / "arena_plugin"
RULER_KEYS = ("judge_model", "prompt_sha256", "criteria_mode")
OUTCOMES = {"A\u6bd4B\u597d", "B\u6bd4A\u597d", "A\u548cB\u90fd\u597d", "A\u548cB\u90fd\u4e0d\u597d"}


@dataclass
class BattlePool:
    records: list[dict[str, Any]] = field(default_factory=list)
    ruler: dict[str, str] = field(default_factory=dict)
    sources: list[dict[str, Any]] = field(default_factory=list)
    duplicates_skipped: int = 0
    skipped_rows: int = 0


def normalized_row(row: Any) -> dict[str, Any] | None:
    if not isinstance(row, dict):
        raise ValueError("battle must be a JSON object")
    if row.get("decided_by") == "flip_audit":
        raise ValueError("flip audit results must not enter BT")
    if row.get("outcome") is None and row.get("decided_by") == "skipped":
        return None
    result = {}
    for key in ("uid", "task_id", "model_a", "model_b", "outcome", "decided_by"):
        value = row.get(key)
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"missing or invalid {key}")
        result[key] = value.strip()
    if result["model_a"] == result["model_b"]:
        raise ValueError("a model cannot battle itself")
    if result["outcome"] not in OUTCOMES:
        raise ValueError("outcome is not one of the four Agent Arena labels")
    if result["decided_by"] not in {"judge", "failure_routing"}:
        raise ValueError("decided_by must be judge or failure_routing, not audit/mock data")
    draft = row.get("rubric_draft")
    if not isinstance(draft, bool):
        raise ValueError("rubric_draft must be a boolean")
    result["rubric_draft"] = draft
    nested = row.get("ruler", {})
    if not isinstance(nested, dict):
        raise ValueError("invalid ruler metadata")
    for key in RULER_KEYS:
        if key in row and key in nested and row[key] != nested[key]:
            raise ValueError(f"conflicting ruler metadata: {key}")
        value = row.get(key, nested.get(key))
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"missing ruler metadata: {key}")
        result[key] = value.strip()
    if not re.fullmatch(r"[0-9a-f]{64}", result["prompt_sha256"]):
        raise ValueError("invalid prompt_sha256 in ruler metadata")
    return result


def load_pool(paths: list[Path]) -> BattlePool:
    pool = BattlePool()
    by_uid: dict[str, dict[str, Any]] = {}
    combinations: set[tuple[str, str, str]] = set()
    for path in paths:
        path = Path(path).resolve()
        if "flip_audit" in path.name:
            raise ValueError("flip audit files are not leaderboard inputs")
        blob = path.read_bytes()
        try:
            text = (gzip.decompress(blob) if path.suffix == ".gz" else blob).decode("utf-8")
        except (OSError, EOFError, UnicodeError) as exc:
            raise ValueError(f"cannot decode battle file: {path}") from exc
        count = 0
        for number, line in enumerate(text.splitlines(), 1):
            if not line.strip():
                continue
            count += 1
            try:
                row = normalized_row(json.loads(line))
                if row is None:
                    pool.skipped_rows += 1
                    continue
                ruler = {key: row[key] for key in RULER_KEYS}
                if pool.ruler and pool.ruler != ruler:
                    raise ValueError("mixed ruler metadata; use a separate output pool")
                pool.ruler = ruler
                uid = row["uid"]
                if uid in by_uid:
                    if by_uid[uid] != row:
                        raise ValueError("conflicting records for the same uid")
                    pool.duplicates_skipped += 1
                    continue
                a, b = sorted((row["model_a"], row["model_b"]))
                combination = (a, b, row["task_id"])
                if combination in combinations:
                    raise ValueError("repeated pair/task combination under different uids")
                combinations.add(combination)
                by_uid[uid] = row
                pool.records.append(row)
            except (ValueError, TypeError) as exc:
                raise ValueError(f"{path}:{number}: {exc}") from exc
        pool.sources.append({"path": str(path), "sha256": hashlib.sha256(blob).hexdigest(),
                             "input_rows": count})
    if not pool.records:
        raise ValueError("no scored battles in input pool")
    return pool


def graph_components(records: list[dict[str, Any]]) -> list[list[str]]:
    adjacency: dict[str, set[str]] = {}
    for row in records:
        a, b = row["model_a"], row["model_b"]
        adjacency.setdefault(a, set()).add(b)
        adjacency.setdefault(b, set()).add(a)
    remaining = set(adjacency)
    components = []
    while remaining:
        pending = [min(remaining)]
        reached = set()
        while pending:
            model = pending.pop()
            if model not in reached:
                reached.add(model)
                pending.extend(adjacency[model] - reached)
        remaining -= reached
        components.append(sorted(reached))
    return components


def comparisons_separated(records: list[dict[str, Any]]) -> bool:
    """Finite unregularized BT estimates require a strongly connected win graph."""
    models = {r[key] for r in records for key in ("model_a", "model_b")}
    wins = {model: set() for model in models}
    losses = {model: set() for model in models}
    for row in records:
        a, b = row["model_a"], row["model_b"]
        if row["outcome"] != "B\u6bd4A\u597d":
            wins[a].add(b)
            losses[b].add(a)
        if row["outcome"] != "A\u6bd4B\u597d":
            wins[b].add(a)
            losses[a].add(b)
    for graph in (wins, losses):
        pending = [min(models)]
        reached = set()
        while pending:
            model = pending.pop()
            if model not in reached:
                reached.add(model)
                pending.extend(graph[model] - reached)
        if reached != models:
            return True
    return False


def require_bt_backend() -> dict[str, str]:
    try:
        import jax
        import arena_rank  # noqa: F401
        if str(PLUGIN) in sys.path:
            sys.path.remove(str(PLUGIN))
        sys.path.insert(0, str(PLUGIN))
        import arena_plugin.core.scoring as scoring
    except ImportError as exc:
        raise ValueError("BT dependencies unavailable; use /opt/conda/envs/e2b-arena/bin/python "
                         "with jax and arena-rank installed") from exc
    if not Path(scoring.__file__).resolve().is_relative_to(PLUGIN.resolve()):
        raise ValueError("a different arena_plugin is already imported; use the vendored BT engine")
    return {"python": sys.version.split()[0], "jax": jax.__version__,
            "arena_rank": importlib.metadata.version("arena-rank")}


def scoring_settings(config: dict[str, Any]) -> dict[str, Any]:
    ec = config.get("engine_config", {})
    alpha = ec.get("significance_level", 0.05)
    batch_size = ec.get("batch_size", 32)
    if not isinstance(alpha, (float, int)) or isinstance(alpha, bool) or not 0 < alpha < 1:
        raise ValueError("significance_level must be between 0 and 1")
    if not isinstance(batch_size, int) or isinstance(batch_size, bool) or batch_size < 1:
        raise ValueError("batch_size must be a positive integer")
    if ec.get("use_ipw", False) is not False:
        raise ValueError("use_ipw must be false: the slim archive does not preserve sampling weights")
    if ec.get("use_rank_scores", True) is not True:
        raise ValueError("use_rank_scores must be true for a BT leaderboard")
    defaults = {"min_votes": 30, "max_ci_width": 36.0, "max_rating_delta_last3": 25.0}
    gates = {key: ec.get("listing_gates", {}).get(key, value) for key, value in defaults.items()}
    for key, value in gates.items():
        if (not isinstance(value, (int, float)) or isinstance(value, bool)
                or not math.isfinite(value) or value < 0):
            raise ValueError(f"invalid listing gate: {key}")
    if not isinstance(gates["min_votes"], int):
        raise ValueError("min_votes must be an integer")
    return {"significance_level": alpha, "use_ipw": False, "use_rank_scores": True,
            "batch_size": batch_size, "listing_gates": gates}


def build_report(pool: BattlePool, config: dict[str, Any]) -> dict[str, Any]:
    settings = scoring_settings(config)
    components = graph_components(pool.records)
    if len(components) != 1:
        raise ValueError(f"disconnected comparison graph: {components}; no global BT ranking is identifiable")
    versions = require_bt_backend()
    from arena_plugin.core.data import BattleRecord
    from arena_plugin.core.leaderboard import ListingGates, status_from_gates
    from arena_plugin.core.scoring import build_leaderboard_rows

    gates = ListingGates(**settings["listing_gates"])
    # BattleRecord.from_dict expects the original Chinese field names.
    records = [BattleRecord.from_dict({"A name": r["model_a"], "B name": r["model_b"],
                                      "\u5bf9\u6218\u7ed3\u679c": r["outcome"]}) for r in pool.records]
    models = components[0]
    separated = comparisons_separated(pool.records)
    total, batch_size = len(records), settings["batch_size"]
    checkpoints = list(range(batch_size, total + 1, batch_size))
    if not checkpoints or checkpoints[-1] != total:
        checkpoints.append(total)
    histories: dict[str, tuple[float, ...]] = {model: () for model in models}
    recomputes = []
    result = None
    # Replay only the last three growing prefixes, in archive ingestion order.
    # Re-exporting identical input cannot manufacture new stability evidence.
    for size in checkpoints[-3:]:
        if graph_components(pool.records[:size]) != components:
            continue
        if size != total and comparisons_separated(pool.records[:size]):
            continue
        fitted = build_leaderboard_rows(records[:size], significance_level=settings["significance_level"],
                                        gates=gates, use_ipw=False)
        if not fitted.rows_fit or {r.model for r in fitted.rows_fit} != set(models):
            raise ValueError("BT returned an empty or incomplete leaderboard")
        if any(not math.isfinite(row.rating) for row in fitted.rows_fit):
            if size == total:
                raise ValueError("BT returned non-finite ratings; no valid leaderboard can be exported")
            continue
        recomputes.append(size)
        for row in fitted.rows_fit:
            histories[row.model] += (row.rating,)
        if size == total:
            result = fitted
    if result is None:
        raise ValueError("BT failed to produce the final leaderboard")

    rows = []
    for row in result.rows_fit:
        history = histories[row.model]
        row.rating_history = history
        valid_ci = (not separated and all(math.isfinite(v) for v in
                        (row.rating_lower, row.rating_upper, row.ci_width, row.variance))
                    and row.rating_lower <= row.rating <= row.rating_upper and row.variance >= 0)
        row.status = status_from_gates(n_vote=row.n_vote,
                                      ci_width=row.ci_width if valid_ci else math.inf,
                                      rating_history=history, frozen=False, gates=gates)
        item = row.to_json_dict()
        reasons = []
        if separated:
            reasons.append("separated_comparisons")
        if row.n_vote < gates.min_votes:
            reasons.append("insufficient_votes")
        if not valid_ci:
            reasons.append("invalid_confidence_interval")
            for key in ("r_lower_i", "r_upper_i", "CIWidth_i", "variance_i",
                        "bestRank_i", "worstRank_i", "rankSpread_i"):
                item[key] = None
        elif row.ci_width > gates.max_ci_width:
            reasons.append("wide_confidence_interval")
        if len(history) < 3:
            reasons.append("insufficient_history")
        elif max(abs(history[1] - history[0]), abs(history[2] - history[1])) >= gates.max_rating_delta_last3:
            reasons.append("unstable_rating")
        item["listing_reasons"] = reasons
        rows.append(item)
    rows.sort(key=lambda row: (row["rawRank_i"], row["model"]))

    judge = config.get("judge", {})
    reasons = []
    if separated:
        reasons.append("separated_comparisons")
    if not judge.get("prompt_sha256"):
        reasons.append("prompt_not_frozen")
    elif judge["prompt_sha256"] != pool.ruler["prompt_sha256"]:
        reasons.append("frozen_prompt_mismatch")
    if judge.get("model") != pool.ruler["judge_model"]:
        reasons.append("judge_config_mismatch")
    if judge.get("criteria_mode") != pool.ruler["criteria_mode"]:
        reasons.append("criteria_config_mismatch")
    draft_count = sum(row["rubric_draft"] for row in pool.records)
    if draft_count:
        reasons.append("historical_draft_rubrics")
    if any(row["status_i"] != "listed" for row in rows):
        reasons.append("models_observing")
    code_files = [Path(__file__), *(PLUGIN / "arena_plugin" / "core" / name
                                   for name in ("scoring.py", "data.py", "leaderboard.py"))]
    metadata = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "kind": "agent_arena", "algorithm": "text-arena arena_rank BradleyTerry with sandwich CIs",
        "models": models, "battle_count": total,
        "task_count": len({row["task_id"] for row in pool.records}),
        "sources": pool.sources, "ruler": pool.ruler, "engine_config": settings,
        "outcome_counts": dict(Counter(row["outcome"] for row in pool.records)),
        "decided_by_counts": dict(Counter(row["decided_by"] for row in pool.records)),
        "duplicate_uids_skipped": pool.duplicates_skipped, "skipped_rows": pool.skipped_rows,
        "draft_battle_count": draft_count, "recompute_battle_counts": recomputes,
        "fit_warnings": ["separated_comparisons"] if separated else [],
        "history_method": "last_three_cumulative_batch_prefixes_in_input_order",
        "battle_pool_sha256": hashlib.sha256(json.dumps(pool.records, sort_keys=True).encode()).hexdigest(),
        "versions": versions,
        "code_sha256": {str(path.relative_to(ARENA)): hashlib.sha256(path.read_bytes()).hexdigest()
                        for path in code_files},
    }
    return {"schema_version": "agent_arena_leaderboard.v1", "rows_fit": rows,
            "metadata": metadata, "publication": {"ready": not reasons, "reasons": reasons,
            "scope": "listing gates and judge metadata; trajectory conditions need separate verification"}}


def markdown_report(report: dict[str, Any]) -> str:
    metadata = report["metadata"]
    publication = report["publication"]
    state = "Listing checks passed" if publication["ready"] else "Provisional"
    warning_lines = []
    if "separated_comparisons" in metadata.get("fit_warnings", []):
        warning_lines = ["BT warning: no finite maximum-likelihood estimate exists for this win/loss graph. "
                         "Ratings below are raw numerical solver outputs only; confidence and rank intervals "
                         "are not estimable. They are not evidence of a precise model quality gap.", ""]
    lines = ["# Agent Arena Leaderboard", "", f"Status: {state}", "",
             "Agent trajectories are evaluated here. Scores are not directly comparable to the text-Arena leaderboard.",
             "The text-Arena reference reports about 75.5% judge/human agreement; this is not an Agent Arena validation result.",
             "", f"Battles: {metadata['battle_count']}; tasks: {metadata['task_count']}; models: {len(metadata['models'])}.",
             f"Judge: {metadata['ruler']['judge_model']}; criteria: {metadata['ruler']['criteria_mode']}.",
             f"Prompt SHA-256: `{metadata['ruler']['prompt_sha256']}`.", "", *warning_lines,
             "| Rank | Model | Rating | CI lower | CI upper | Rank range | Votes | Status |",
             "| ---: | --- | ---: | ---: | ---: | --- | ---: | --- |"]
    for row in report["rows_fit"]:
        model = row["model"].replace("|", "\\|").replace("\n", " ").replace("\r", " ")
        lower = "NA" if row["r_lower_i"] is None else f"{row['r_lower_i']:.4f}"
        upper = "NA" if row["r_upper_i"] is None else f"{row['r_upper_i']:.4f}"
        spread = "NA" if row["rankSpread_i"] is None else "-".join(map(str, row["rankSpread_i"]))
        lines.append(f"| {row['rawRank_i']} | {model} | {row['r_i']:.4f} | {lower} | {upper} | "
                     f"{spread} | {row['N_vote_i']} | {row['status_i']} |")
    lines.extend(["", "Listing checks: " + (", ".join(publication["reasons"]) or "passed"),
                  "", "Rating history uses growing cumulative inputs, not repeated fits of identical votes.",
                  "Listing checks do not certify equal harness/image/model execution conditions.", ""])
    return "\n".join(lines)


def atomic_text(path: Path, text: str) -> None:
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="", dir=path.parent,
                                     delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def export_report(report: dict[str, Any], out: Path) -> None:
    fields = {"rank": "rawRank_i", "model": "model", "rating": "r_i", "ci_lower": "r_lower_i",
              "ci_upper": "r_upper_i", "ci_width": "CIWidth_i", "best_rank": "bestRank_i",
              "worst_rank": "worstRank_i", "votes": "N_vote_i", "status": "status_i"}
    buffer = io.StringIO(newline="")
    writer = csv.DictWriter(buffer, fieldnames=list(fields))
    writer.writeheader()
    for row in report["rows_fit"]:
        writer.writerow({key: row[value] for key, value in fields.items()})
    files = {"leaderboard.json": json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
             "leaderboard.csv": buffer.getvalue(), "leaderboard.md": markdown_report(report),
             "metadata.json": json.dumps(report["metadata"], ensure_ascii=False, indent=2, allow_nan=False) + "\n"}
    out.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        atomic_text(out / name, text)


def load_config(path: Path) -> dict[str, Any]:
    config = json.loads(path.read_text(encoding="utf-8"))
    local = path.with_name("config.local.json")
    if local.is_file() and local.resolve() != path.resolve():
        for key, value in json.loads(local.read_text(encoding="utf-8")).items():
            if isinstance(value, dict) and isinstance(config.get(key), dict):
                config[key].update(value)
            else:
                config[key] = value
    return config


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--battles", nargs="+", type=Path, default=[ARENA / "out" / "battles.jsonl"],
                        help="Agent Arena slim/full JSONL or JSONL.gz files, in chronological order")
    parser.add_argument("--config", type=Path, default=ARENA / "config.json")
    parser.add_argument("--out", type=Path, default=ARENA / "out" / "leaderboards" / "latest")
    parser.add_argument("--require-publishable", action="store_true",
                        help="export provisional scores but exit 3 if listing checks fail")
    parser.add_argument("--postprocess-spec", type=Path, help="optional independent behavior/reason metrics stage after export")
    parser.add_argument("--postprocess-run", action="store_true", help="call judge in optional postprocess stage; default is offline preview")
    args = parser.parse_args(argv)
    if args.postprocess_run and not args.postprocess_spec:
        parser.error("--postprocess-run requires --postprocess-spec")
    try:
        report = build_report(load_pool(args.battles), load_config(args.config))
        export_report(report, args.out)
    except (ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(f"Exported {len(report['rows_fit'])} models from {report['metadata']['battle_count']} battles: "
          f"{args.out.resolve() / 'leaderboard.md'}")
    if args.postprocess_spec:
        from postprocess_leaderboard import main as postprocess_main
        post_args = ["--spec", str(args.postprocess_spec), "--leaderboard", str(args.out / "leaderboard.json"),
                     "--out", str(args.out / "behavior_metrics"), "--battles", *map(str, args.battles)]
        if args.postprocess_run:
            post_args.append("--run")
        code = postprocess_main(post_args)
        if code:
            return code
    if not report["publication"]["ready"]:
        print("Provisional: " + ", ".join(report["publication"]["reasons"]))
        if args.require_publishable:
            return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
