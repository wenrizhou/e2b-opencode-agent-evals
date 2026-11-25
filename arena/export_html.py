#!/usr/bin/env python3
"""Render an existing Agent Arena leaderboard and its exact battle pool offline."""

from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import sys

from build_leaderboard import atomic_text, load_pool


def rates(outcomes: list[int]) -> tuple[float | None, float | None]:
    wins, losses, good, bad = outcomes
    total = sum(outcomes)
    return ((wins + (good + bad) / 2) / total if total else None,
            wins / (wins + losses) if wins + losses else None)


def build_data(report: dict, paths: list[Path], *, version: str, label: str) -> dict:
    if report.get("schema_version") != "agent_arena_leaderboard.v1":
        raise ValueError("unsupported leaderboard schema")
    pool = load_pool(paths)
    meta = report["metadata"]
    rating_source = meta.get("rating_source", "machine")
    if (rating_source == "human") != (getattr(pool, "source_kind", "machine") == "human"):
        raise ValueError("leaderboard rating source does not match battle pool")
    if rating_source == "human" and meta.get("human_annotation") != pool.human_annotation:
        raise ValueError("human annotation provenance does not match battle pool")
    digest = hashlib.sha256(json.dumps(pool.records, sort_keys=True).encode()).hexdigest()
    if digest != meta.get("battle_pool_sha256"):
        raise ValueError("battle pool does not match leaderboard; use the exact input pool in original order")
    names = sorted({r[k] for r in pool.records for k in ("model_a", "model_b")})
    rows = sorted(report["rows_fit"], key=lambda r: (r["rawRank_i"], r["model"]))
    if (sorted(r["model"] for r in rows) != names or sorted(meta["models"]) != names
            or meta["battle_count"] != len(pool.records)
            or meta["task_count"] != len({r["task_id"] for r in pool.records})
            or meta["ruler"] != pool.ruler):
        raise ValueError("leaderboard metadata does not match battle pool")
    indices = {r["model"]: i for i, r in enumerate(rows)}
    matrix = [[None for _ in rows] for _ in rows]
    totals = [[0, 0, 0, 0] for _ in rows]
    opponent_sum = [0.0 for _ in rows]
    for battle in pool.records:
        a, b = (indices[battle[k]] for k in ("model_a", "model_b"))
        outcome = ["A比B好", "B比A好", "A和B都好", "A和B都不好"].index(battle["outcome"])
        for i, j, result in ((a, b, outcome), (b, a, 1 - outcome if outcome < 2 else outcome)):
            if matrix[i][j] is None:
                matrix[i][j] = [0, 0, 0, 0]
            matrix[i][j][result] += 1
            totals[i][result] += 1
            opponent_sum[i] += rows[j]["r_i"]
    models = []
    policy = meta.get("run_policy", {})
    # The accumulated badge list already accounts for each admission's flag.
    # Only legacy reports need the flag when deriving a badge from provenance.
    if "incremental_models" in policy:
        configured = policy["incremental_models"]
        if not isinstance(configured, list) or any(not isinstance(name, str) or not name for name in configured):
            raise ValueError("run_policy.incremental_models must be a non-empty-name list")
    else:
        legacy_model = policy.get("incremental_model") if policy.get("mark_as_new", True) else None
        configured = [legacy_model] if legacy_model else []
    new_models = set(configured)
    for i, row in enumerate(rows):
        if row["N_vote_i"] != sum(totals[i]):
            raise ValueError("leaderboard vote count does not match battle pool")
        if not math.isfinite(row["r_i"]):
            raise ValueError("non-finite leaderboard rating")
        wr, decisive = rates(totals[i])
        models.append({**row, "is_new": row["model"] in new_models, "outcomes": totals[i], "winrate": wr,
                       "decisive_winrate": decisive,
                       "opponent_rating": opponent_sum[i] / sum(totals[i])})
    outcomes = Counter(r["outcome"] for r in pool.records)
    return dict(schema_version="agent_arena_html.v1", version=version, label=label,
                rating_source=rating_source,
                exported_at=datetime.now(timezone.utc).isoformat(), models=models, matrix=matrix,
                metadata=meta, publication=report["publication"],
                summary=dict(battles=len(pool.records), tasks=meta["task_count"], models=len(models),
                             ties=outcomes["A和B都好"] + outcomes["A和B都不好"],
                             outcomes=dict(outcomes),
                             decided_by=dict(Counter(r["decided_by"] for r in pool.records))),
                inputs=pool.sources)


def attach_diagnostics(data: dict, diagnostics: dict) -> None:
    if (diagnostics.get("schema_version") != "agent_arena_diagnostics.v1"
            or diagnostics.get("battle_pool_sha256") != data["metadata"]["battle_pool_sha256"]
            or set(diagnostics.get("models", {})) != {m["model"] for m in data["models"]}):
        raise ValueError("diagnostics must match the exact leaderboard battle pool and models")
    data["diagnostics"] = diagnostics


def attach_behavior_metrics(data: dict, metrics: dict) -> None:
    if (metrics.get("schema_version") != "agent_arena_behavior.v1"
            or metrics.get("battle_pool_sha256") != data["metadata"]["battle_pool_sha256"]
            or set(metrics.get("models", {})) != {m["model"] for m in data["models"]}):
        raise ValueError("behavior metrics must match the exact leaderboard pool and models")
    data["behavior_metrics"] = metrics


def attach_dimensions(data: dict, paths: list[Path], *, tasks_path: Path,
                      classification_path: Path, taxonomy_path: Path | None = None) -> None:
    from dimension_leaderboard import build_dimension_data
    pool = load_pool(paths)
    dimensions = build_dimension_data(pool.records, data["models"], tasks_path=tasks_path,
                                      classification_path=classification_path, taxonomy_path=taxonomy_path)
    if dimensions["battle_pool_sha256"] != data["metadata"]["battle_pool_sha256"]:
        raise ValueError("dimensions must match the exact leaderboard battle pool")
    data["dimensions"] = dimensions


def dimension_section(data: dict, *, numbered: bool = False) -> str:
    if not data.get("dimensions"):
        return ""
    section = Path(__file__).with_name("dimension_section.html").read_text(encoding="utf-8")
    section = section.replace("__DIMENSION_NUMBERED_CLASS__", "dim-numbered" if numbered else "")
    for number, name in enumerate(("RANKING", "LEADERS", "ABILITIES"), start=3):
        badge = f'<span class="idx">{number}</span>' if numbered else ""
        section = section.replace(f"__DIMENSION_{name}_NUMBER__", badge)
    return section


def render_html(data: dict) -> str:
    # Escape HTML parser delimiters, including a model/version containing </script>.
    embedded = json.dumps(data, ensure_ascii=False, allow_nan=False).replace("&", "\\u0026").replace(
        "<", "\\u003c").replace(">", "\\u003e").replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")
    template = Path(__file__).with_name("report_template.html").read_text(encoding="utf-8")
    human = data["metadata"].get("rating_source") == "human"
    diagnostics_start, diagnostics_end = "<!-- __DIAGNOSTICS_START__ -->", "<!-- __DIAGNOSTICS_END__ -->"
    if human:
        before, remainder = template.split(diagnostics_start, 1)
        _, after = remainder.split(diagnostics_end, 1)
        template = before + after
    else:
        template = template.replace(diagnostics_start, "").replace(diagnostics_end, "")
    report_link = ('<a class="report-link" id="model-report-link" href="report.html">'
                   '评测报告 <span aria-hidden="true">→</span></a>')
    if human or not data["metadata"].get("run_policy", {}).get("generate_report", True):
        report_link = ""
    # Dimensions are descriptive task-level statistics and can be attached to
    # either machine or human battle pools.  Human pages still omit machine
    # diagnostics/report links, but retain this shared dimension section when
    # classification inputs were supplied.
    return (template.replace("__DIMENSION_SECTION__", dimension_section(data, numbered=True))
            .replace("__PAGE_TITLE__", "人评榜单" if human else "Agent 体感模型榜单")
            .replace("__MODEL_REPORT_LINK__", report_link)
            .replace("__DIAGNOSTICS_SECTION_NUMBER__", "6" if data.get("dimensions") else "3")
            .replace("__REPORT_DATA__", embedded))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--leaderboard", required=True, type=Path)
    parser.add_argument("--battles", required=True, nargs="+", type=Path)
    parser.add_argument("--out", type=Path, help="defaults to leaderboard.html beside the input leaderboard")
    parser.add_argument("--version", help="defaults to the experiment and pool directory names")
    parser.add_argument("--label", default="", help="human-readable pool label")
    parser.add_argument("--diagnostics", type=Path, help="first-run diagnostics bound to this exact battle pool")
    parser.add_argument("--behavior-metrics", type=Path, help="post-leaderboard judge metrics for this exact pool")
    parser.add_argument("--tasks", type=Path, help="original evaluated tasks, required with --classification-tasks")
    parser.add_argument("--classification-tasks", type=Path, help="classified copy of the original task catalog")
    parser.add_argument("--classification-taxonomy", type=Path, help="defaults to taxonomy.json beside classified tasks")
    args = parser.parse_args(argv)
    try:
        output = args.out or args.leaderboard.with_suffix(".html")
        if bool(args.tasks) != bool(args.classification_tasks) or (args.classification_taxonomy and not args.classification_tasks):
            raise ValueError("--tasks and --classification-tasks must be supplied together")
        extra_inputs = [p for p in (args.tasks, args.classification_tasks, args.classification_taxonomy) if p]
        if args.classification_tasks and not args.classification_taxonomy:
            extra_inputs.append(args.classification_tasks.with_name("taxonomy.json"))
        if output.resolve() in {p.resolve() for p in [args.leaderboard, *args.battles, *extra_inputs, *([args.diagnostics] if args.diagnostics else []), *([args.behavior_metrics] if args.behavior_metrics else [])]}:
            raise ValueError("output must not overwrite an input")
        report = json.loads(args.leaderboard.read_text(encoding="utf-8"))
        pool_dir = args.leaderboard.parent.parent
        version = args.version or f"{pool_dir.parent.name}/{pool_dir.name}"
        label = args.label or {"retry_replaces_old": "重判替换旧判定",
                               "original_plus_new": "保留旧判定，补入新结果"}.get(pool_dir.name, pool_dir.name)
        data = build_data(report, args.battles, version=version, label=label)
        # Human boards may include the same task taxonomy used by machine
        # boards for descriptive dimension statistics.  Diagnostics and
        # behavior metrics remain machine-run artifacts and are deliberately
        # not accepted for a human-rated board.
        if data["rating_source"] == "human" and (args.diagnostics or args.behavior_metrics):
            raise ValueError("human leaderboard exports do not support --diagnostics or --behavior-metrics")
        data["leaderboard_source"] = dict(path=str(args.leaderboard.resolve()),
                                          sha256=hashlib.sha256(args.leaderboard.read_bytes()).hexdigest())
        if args.diagnostics:
            attach_diagnostics(data, json.loads(args.diagnostics.read_text(encoding="utf-8")))
        if args.behavior_metrics:
            attach_behavior_metrics(data, json.loads(args.behavior_metrics.read_text(encoding="utf-8")))
        if args.classification_tasks:
            attach_dimensions(data, args.battles, tasks_path=args.tasks, classification_path=args.classification_tasks,
                              taxonomy_path=args.classification_taxonomy)
        html = render_html(data)
        output.parent.mkdir(parents=True, exist_ok=True)
        atomic_text(output, html)
    except (ValueError, OSError, KeyError, TypeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(f"Exported {len(data['models'])} models / {data['summary']['battles']} battles: {output.resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
