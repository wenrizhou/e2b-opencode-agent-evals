#!/usr/bin/env python3
"""Build a focused model report from existing, verified Arena results offline."""

from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import sys

from build_leaderboard import atomic_text, load_config, load_pool
from export_html import attach_behavior_metrics, attach_diagnostics, attach_dimensions, build_data, rates
from postprocess_leaderboard import extract_trace, reason_matches, safe


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def rows(path):
    with Path(path).open(encoding="utf-8") as stream:
        for line in stream:
            if line.strip():
                yield json.loads(line)


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def text(value):
    if isinstance(value, list):
        return "\n".join(text(x) for x in value if x)
    return str(value or "")


def snippet(value, limit=1800):
    value = text(value)
    return value[:limit] + ("\n[excerpt]" if len(value) > limit else "")


def outcome_for(battle, model):
    index = ["A比B好", "B比A好", "A和B都好", "A和B都不好"].index(battle["outcome"])
    if model not in (battle["model_a"], battle["model_b"]):
        raise ValueError("focus model is not a battle participant")
    if index < 2 and battle["model_b"] == model:
        index = 1 - index
    return ["win", "loss", "both_good", "both_bad"][index]


def reason_index(metrics, battles, selected):
    """Use only evidence belonging to the exact scoring battle and selected runs."""
    result = {}
    for loser, model in metrics["models"].items():
        for evidence in model["loss_reasons"].get("evidence", []):
            battle = battles.get(evidence["battle_uid"])
            if not battle:
                raise ValueError("reason evidence references a battle outside the pool")
            side = "b" if battle["outcome"] == "A比B好" else "a"
            if battle["outcome"] not in ("A比B好", "B比A好") or battle["model_" + side] != loser:
                raise ValueError("reason evidence has the wrong loser")
            if evidence["task_id"] != battle["task_id"]:
                raise ValueError("reason task does not match battle")
            for s in ("a", "b"):
                name = battle["model_" + s]
                if evidence["model_" + s] != name or evidence["run_" + s] != selected[name][battle["task_id"]]["file"]:
                    raise ValueError("reason evidence does not match selected runs")
            for mention in evidence["result"].get("mentions", []):
                if mention["quote"] not in evidence["original_reason"]:
                    raise ValueError("reason quote is not verbatim")
            if battle["uid"] in result:
                raise ValueError("duplicate reason evidence")
            result[battle["uid"]] = dict(loser=loser, **evidence)
    return result


def aggregate_reasons(battles, reasons, focus, outcome):
    eligible = [b for b in battles if outcome_for(b, focus) == outcome]
    valid = [reasons[b["uid"]] for b in eligible
             if b["uid"] in reasons and reasons[b["uid"]]["result"]["valid"]]
    counts = Counter(c for e in valid for c in {x["category"] for x in e["result"]["mentions"]})
    return dict(total=len(eligible), valid=len(valid),
                automatic=sum(b["decided_by"] == "failure_routing" for b in eligible),
                categories=dict(counts), tasks=len({e["task_id"] for e in valid}))


def load_run(run):
    path = Path(run["path"])
    if path.name != run["file"] or sha(path) != run["sha256"]:
        raise ValueError("selected trajectory hash mismatch")
    return read_json(path)


def case_data(case, battle, focus, manifest, metrics, reason, *, all_tools=False):
    opponent = battle["model_b"] if battle["model_a"] == focus else battle["model_a"]
    people = []
    for model in (focus, opponent):
        run = manifest["selected"][model][battle["task_id"]]
        record = load_run(run)
        trace = extract_trace(record)
        user = {t["idx"]: t["user_message"] for t in record["task"]["turns"]}
        turns = []
        for idx in case["turns"]:
            log = next((t for t in trace["turns"] if t["idx"] == idx), None)
            turns.append(dict(idx=idx, user=user.get(idx, ""),
                              assistant=text(log.get("assistant_text")) if log else "",
                              diff=log.get("workspace_diff") if log else None,
                              captured=log is not None))
        behavior = {}
        for kind, metric in metrics["models"][model]["metrics"].items():
            events = [e for e in metric["evidence"] if e["task_id"] == battle["task_id"]
                      and (kind != "steerability" or e["turn_idx"] in case["turns"])]
            for event in events:
                if event.get("run_sha256") != run["sha256"]:
                    raise ValueError("behavior evidence does not match case trajectory")
            behavior[kind] = events
        call_ids = set()
        for event in behavior["bash_recovery"]:
            for item in event["result"].get("events", []):
                call_ids.add(item["error_call_id"])
                call_ids.update(item["retry_call_ids"])
        for event in behavior["tool_hallucination"]:
            call_ids.update(event["result"].get("call_ids", []))
        tools = [dict(call_id=c["call_id"], turn_idx=c["turn_idx"], tool=c["tool"],
                      status=c.get("status"), input=snippet(json.dumps(c.get("input"), ensure_ascii=False)),
                      output=snippet(c.get("output") or c.get("error")))
                 for c in trace["calls"] if all_tools or c["call_id"] in call_ids]
        if call_ids - {c["call_id"] for c in tools}:
            raise ValueError("case references missing tool evidence")
        for quote in case.get("quotes", {}).get(model, []):
            if not any(quote in t["assistant"] for t in turns):
                raise ValueError(f"case quote is not verbatim: {case['id']}")
        people.append(dict(model=model, run_file=run["file"], run_sha256=run["sha256"],
                           turns=turns, behavior=behavior, tools=tools,
                           quotes=case.get("quotes", {}).get(model, [])))
    return dict(**case, task_id=battle["task_id"], outcome=outcome_for(battle, focus),
                opponent=opponent, sides=people, reason=reason,
                original_sides=dict(A=battle["model_a"], B=battle["model_b"]),
                decided_by=battle["decided_by"])


def build_model_report(spec_path, *, automatic=False, focus_model=None, case_limit=7):
    spec_path = Path(spec_path).resolve()
    spec = read_json(spec_path)
    path = lambda value: (spec_path.parent / value).resolve()
    if spec.get("classification_taxonomy") and not spec.get("classification_tasks"):
        raise ValueError("classification_taxonomy requires classification_tasks")
    board_path = path(spec["leaderboard"])
    battle_paths = [path(p) for p in spec["battles"]]
    diagnostic_path, metric_path = path(spec["diagnostics"]), path(spec["behavior_metrics"])
    manifest_path, task_path = path(spec["run_manifest"]), path(spec["tasks"])
    metrics, diagnostics, manifest = read_json(metric_path), read_json(diagnostic_path), read_json(manifest_path)
    data = build_data(read_json(board_path), battle_paths, version=spec["version"], label=spec["label"])
    attach_diagnostics(data, diagnostics)
    attach_behavior_metrics(data, metrics)
    focus = focus_model or spec["focus_model"]
    if focus != spec["focus_model"] and not automatic:
        raise ValueError("changing the focus model requires automatic analysis")
    if focus not in metrics["models"] or set(manifest["selected"]) != set(metrics["models"]):
        raise ValueError("focus or run manifest model roster mismatch")
    if metrics["provenance"]["run_manifest_sha256"] != sha(manifest_path):
        raise ValueError("metrics were not produced from this run manifest")
    for model in metrics["models"].values():
        if any(x["pending"] for x in model["metrics"].values()) or model["loss_reasons"]["status"] != "complete":
            raise ValueError("model report requires completed metric and reason results")
    tasks = {t["task_id"]: t for t in rows(task_path)}
    battles = load_pool(battle_paths).records
    by_id = {b["uid"]: b for b in battles}
    reasons = reason_index(metrics, by_id, manifest["selected"])
    focus_battles = [b for b in battles if focus in (b["model_a"], b["model_b"])]
    uncovered = sorted(set(manifest["selected"][focus]) - {b["task_id"] for b in focus_battles})
    original_reasons = {uid: e["original_reason"] for uid, e in reasons.items()}
    archives = [path(p) for p in spec.get("full_archives", [])]
    for archive in archives:
        for full in rows(archive):
            battle = by_id.get(full.get("uid"))
            if battle and reason_matches(battle, full, manifest["selected"]):
                old = original_reasons.get(battle["uid"])
                if old and old != full["reason"]:
                    raise ValueError("conflicting exact-run judge reason")
                original_reasons[battle["uid"]] = full["reason"]
    entries = []
    for b in focus_battles:
        opponent = b["model_b"] if b["model_a"] == focus else b["model_a"]
        annotation = reasons.get(b["uid"], {})
        entries.append(dict(uid=b["uid"], task_id=b["task_id"], opponent=opponent,
                            outcome=outcome_for(b, focus), decided_by=b["decided_by"],
                            model_a=b["model_a"], model_b=b["model_b"],
                            reason=original_reasons.get(b["uid"], ""),
                            categories=annotation.get("result", {}).get("mentions", []),
                            reason_valid=annotation.get("result", {}).get("valid", False),
                            loser=annotation.get("loser"),
                            question=text(tasks[b["task_id"]]["turns"][0]["user_message"])))
    case_specs = spec.get("cases", [])
    selection = None
    if automatic:
        from model_report_automation import select_cases
        case_specs, selection = select_cases(entries, metrics, focus, metrics["category_labels"], case_limit)
        for case in case_specs:
            case["turns"] = [t["idx"] for t in tasks[by_id[case["battle_uid"]]["task_id"]]["turns"]]
    case_records = []
    for case in case_specs:
        battle = by_id[case["battle_uid"]]
        case_records.append(case_data(case, battle, focus, manifest, metrics,
                                      original_reasons.get(battle["uid"], ""), all_tools=automatic))
    opponents = []
    focus_row = next(m for m in data["models"] if m["model"] == focus)
    for model in data["models"]:
        model["is_new"] = model["model"] == focus and spec.get("mark_as_new", True)
        if model["model"] == focus:
            continue
        paired = [b for b in focus_battles if model["model"] in (b["model_a"], b["model_b"])]
        counts = Counter(outcome_for(b, focus) for b in paired)
        values = [counts[k] for k in ["win", "loss", "both_good", "both_bad"]]
        half, decisive = rates(values)
        opponents.append(dict(model=model["model"], outcomes=values, total=len(paired),
                              winrate=half, decisive_winrate=decisive,
                              rating_gap=focus_row["r_i"]-model["r_i"],
                              judge=sum(b["decided_by"] == "judge" for b in paired)))
    classification_inputs = []
    if spec.get("classification_tasks"):
        attach_dimensions(data, battle_paths, tasks_path=task_path,
                          classification_path=path(spec["classification_tasks"]),
                          taxonomy_path=path(spec["classification_taxonomy"]) if spec.get("classification_taxonomy") else None)
        provenance = data["dimensions"]["provenance"]
        classification_inputs = [Path(provenance[key]["path"]) for key in ("classification_source", "taxonomy_source")]
        classification_inputs.extend(Path(item["path"]) for item in provenance["confirmation_sources"])
        classification_inputs.extend(Path(__file__).with_name(name) for name in ("dimension_leaderboard.py", "dimension_section.html"))
    data.update(focus_model=focus, focus=focus_row, new_model_demo=spec.get("new_model_demo", True),
                editorial=spec.get("editorial", {}) if not automatic else {},
                cases=case_records, battles=entries, opponents=opponents,
                focus_summary=dict(battles=len(entries), tasks=len({e["task_id"] for e in entries}),
                                   sources=dict(Counter(e["decided_by"] for e in entries)),
                                   tasks_without_battles=uncovered,
                                   reason_count=sum(bool(e["reason"]) for e in entries)),
                wins=aggregate_reasons(focus_battles, reasons, focus, "win"),
                losses=aggregate_reasons(focus_battles, reasons, focus, "loss"))
    audit_inputs = []
    audit_plan = path(spec["behavior_plan"]) if spec.get("behavior_plan") else metric_path.with_name("plan.json")
    audit_archive = path(spec["behavior_judgments"]) if spec.get("behavior_judgments") else metric_path.with_name("judgments.jsonl")
    if audit_plan.exists() and audit_archive.exists():
        from model_report_automation import source_audit
        data["source_audit"] = source_audit(metrics, read_json(audit_plan), rows(audit_archive), battles, diagnostics)
        audit_inputs = [audit_plan, audit_archive]
    else:
        data["source_audit"] = dict(status="unavailable", reason="matching behavior plan/archive not supplied")
    # Only compact aggregates are embedded globally; detailed evidence is in cases.
    for model in data["behavior_metrics"]["models"].values():
        for metric in model["metrics"].values():
            metric.pop("evidence", None)
        model["loss_reasons"].pop("evidence", None)
        model["loss_reasons"].get("run_failures", {}).pop("evidence", None)
    for model in data["diagnostics"]["models"].values():
        model.pop("evidence", None)
        model["recovery"].pop("cases", None)
    if automatic:
        from model_report_automation import numeric_editorial
        data["editorial"] = numeric_editorial(data)
        data["case_selection"] = selection
    else:
        data["analysis_generation"] = dict(mode="curated", status="complete", new_analysis_jobs=0)
    inputs = [spec_path, board_path, *battle_paths, diagnostic_path, metric_path,
              manifest_path, task_path, *archives, *audit_inputs, *classification_inputs]
    data["report_sources"] = [dict(path=str(p), sha256=sha(p)) for p in inputs]
    data["schema_version"] = "agent_arena_model_report.v1"
    return safe(data)


def render_report(data):
    from export_html import dimension_section
    embedded = json.dumps(data, ensure_ascii=False, allow_nan=False)
    for char, escape in [("&", "\\u0026"), ("<", "\\u003c"), (">", "\\u003e"),
                         ("\u2028", "\\u2028"), ("\u2029", "\\u2029")]:
        embedded = embedded.replace(char, escape)
    return (Path(__file__).with_name("model_report_template.html").read_text(encoding="utf-8")
            .replace("__DIMENSION_SECTION__", dimension_section(data)).replace("__REPORT_DATA__", embedded))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--spec", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--automatic", action="store_true", help="select cases and prepare/resume evidence analysis")
    parser.add_argument("--run-analysis", action="store_true", help="call the configured LLM for missing report analyses")
    parser.add_argument("--focus-model", help="focus participant; requires automatic mode")
    parser.add_argument("--case-limit", type=int, default=7)
    parser.add_argument("--analysis-cache", type=Path)
    parser.add_argument("--judge-config", type=Path, default=Path(__file__).with_name("config.json"))
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--max-input-chars", type=int, default=180000)
    args = parser.parse_args(argv)
    try:
        automatic = args.automatic or args.run_analysis
        data = build_model_report(args.spec, automatic=automatic, focus_model=args.focus_model, case_limit=args.case_limit)
        outputs = [args.out.resolve(), args.out.with_suffix(".json").resolve(), args.out.with_suffix(".sources.json").resolve()]
        if len(set(outputs)) != 3 or set(outputs) & {Path(p["path"]) for p in data["report_sources"]}:
            raise ValueError("report output must not overwrite an input")
        if automatic:
            from model_report_automation import write_analysis
            cfg = load_config(args.judge_config)["judge"]
            write_analysis(data, args.analysis_cache or args.out.parent/"analysis_cache", cfg,
                           run=args.run_analysis, workers=args.workers, max_chars=args.max_input_chars)
        args.out.parent.mkdir(parents=True, exist_ok=True)
        atomic_text(args.out, render_report(data))
        atomic_text(args.out.with_suffix(".json"), json.dumps(data, ensure_ascii=False, indent=2)+"\n")
        atomic_text(args.out.with_suffix(".sources.json"), json.dumps(data["source_audit"], ensure_ascii=False, indent=2)+"\n")
    except (ValueError, OSError, KeyError, TypeError) as exc:
        print(f"model report error: {safe(str(exc))}", file=sys.stderr)
        return 2
    print(json.dumps(dict(output=str(args.out.resolve()), focus=data["focus_model"],
                          battles=data["focus_summary"]["battles"], cases=len(data["cases"]),
                          new_verdict_requests=0, analysis=data["analysis_generation"]), ensure_ascii=False))
    return 0 if data["analysis_generation"]["status"] == "complete" else 3


if __name__ == "__main__":
    raise SystemExit(main())
