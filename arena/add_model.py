#!/usr/bin/env python3
"""Add a deployed model to an immutable Arena baseline, with resumable stages."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import copy
import fcntl
import json
import os
from pathlib import Path
import re
import signal
import sys
import threading
import uuid

import gen_trajectories as generation
import postprocess_leaderboard as metrics
from build_diagnostics import RUN_NAME, select_runs, summarize
from build_leaderboard import atomic_text, build_report, export_report, load_config, load_pool, normalized_row, scoring_settings
from export_html import attach_behavior_metrics, attach_diagnostics, attach_dimensions, build_data, render_html

ARENA = Path(__file__).resolve().parent
STAGES = ("generation", "selection", "battles", "leaderboard", "metrics", "html", "report")
RUNTIME_KEYS = {"EVAL_IMAGE", "E2B_DOMAIN", "E2B_DEDICATED_LINE", "E2B_TEMPLATE", "AGS_TEMPLATE",
                "REQUIRE_NETWORK_ISOLATION", "ALLOW_INTERNET"}
REPORT_DEFAULTS = dict(model="claude-opus-5-5", endpoint="https://llm-center.modelbest.co/v1/messages",
                       api_key_env="ARENA_JUDGE_API_KEY", workers=2, max_tokens=8192,
                       summary_max_tokens=16384, timeout=600, max_retries=2, max_input_chars=180000)


class Pending(RuntimeError):
    pass


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def write(path, value):
    generation.atomic_json(Path(path), metrics.safe(value))


def report_settings(spec):
    supplied = spec.get("report_analysis", {})
    if not isinstance(supplied, dict) or set(supplied) - REPORT_DEFAULTS.keys():
        raise ValueError("report_analysis accepts writer settings and credential environment names, never credentials")
    if not spec.get("generate_report", True):
        return None
    from category_report_writer import writer_config
    settings = dict(REPORT_DEFAULTS, **supplied)
    for key in ("model", "endpoint", "api_key_env"):
        if not isinstance(settings[key], str) or not settings[key].strip():
            raise ValueError("invalid report_analysis " + key)
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", settings["api_key_env"]):
        raise ValueError("invalid report credential environment variable name")
    for key in ("workers", "max_tokens", "summary_max_tokens", "max_retries", "max_input_chars"):
        minimum = 0 if key == "max_retries" else 1
        if type(settings[key]) is not int or settings[key] < minimum:
            raise ValueError("invalid report_analysis " + key)
    if (type(settings["timeout"]) not in (int, float) or not settings["timeout"] > 0
            or settings["timeout"] == float("inf")):
        raise ValueError("invalid report_analysis timeout")
    writer_config(settings["model"], settings["endpoint"], settings["api_key_env"],
                  max_tokens=settings["max_tokens"], timeout=settings["timeout"], max_retries=settings["max_retries"])
    return settings


def enabled_stages(spec):
    return tuple(stage for stage in STAGES if stage != "report" or spec.get("generate_report", True))


def verify_run(run, task_id):
    path = Path(run["path"])
    if path.name != run["file"] or generation.file_sha256(path) != run["sha256"]:
        raise ValueError("selected trajectory provenance changed")
    log = path.with_name(re.sub(r"\.(trajectory|failure)\.json$", ".run.log", path.name))
    if generation.file_sha256(log) != run["log_sha256"]:
        raise ValueError("selected run log changed")
    if set(re.findall(rb"turn_wait_s=(\d+)", log.read_bytes())) != {str(run["budget"]).encode()}:
        raise ValueError("selected run budget mismatch")
    record = read(path)
    if record["task"]["task_id"] != task_id or record["run_status"] != run["status"]:
        raise ValueError("selected run identity mismatch")
    return record


def load_loss_reason_cache(directory, pool, full, selected, taxonomy_path, judge_model, pool_sha256):
    import classify_loss_reasons as classifier
    directory = Path(directory)
    old_plan = read(directory / "plan.json")
    provenance = old_plan["provenance"]
    if not taxonomy_path:
        raise ValueError("loss_reason_cache_dir requires reason_taxonomy")
    taxonomy = metrics.load_reason_taxonomy(taxonomy_path)
    expected = dict(taxonomy_version=taxonomy["version"], taxonomy_sha256=generation.file_sha256(taxonomy_path),
                    prompt_sha256=generation.file_sha256(classifier.PROMPT), judge_model=judge_model,
                    battle_pool_sha256=pool_sha256)
    if any(provenance.get(k) != v for k, v in expected.items()):
        raise ValueError("loss reason cache taxonomy, prompt, judge or battle pool mismatch")
    signature = metrics.digest(provenance)
    if read(directory / "signature.json").get("signature") != signature:
        raise ValueError("loss reason cache signature mismatch")
    source = Path(provenance["reason_source"])
    if generation.file_sha256(source) != provenance["reason_source_sha256"]:
        raise ValueError("loss reason cache source changed")
    reasons = metrics.read_rows(source)
    originals = {row["uid"]: row for row in full}
    for reason in reasons:
        original = originals.get(reason["uid"])
        if (not original or not metrics.reason_matches(original, original, selected)
                or original["reason"].strip() != reason["reason"]
                or any(reason.get(k) != original.get(k) for k in ("task_id", "model_a", "model_b", "outcome"))
                or not metrics.reason_matches(original, dict(original, run_choice=reason.get("run_choice", {})), selected)):
            raise ValueError("loss reason cache does not match original battle and runs")
    identity = metrics.digest(dict(taxonomy=taxonomy, model=judge_model, endpoint=provenance["endpoint_sha256"],
                                   prompt_sha256=expected["prompt_sha256"]))[:20]
    jobs = classifier.make_jobs(reasons, pool, taxonomy, classifier.PROMPT.read_text(), identity)
    public = [{k: v for k, v in job.items() if k not in ("prompt", "payload", "evidence")} for job in jobs]
    if (old_plan["jobs"] != public or old_plan["total"] != len(jobs)
            or provenance["source_count"] != len(jobs)):
        raise ValueError("loss reason cache jobs do not match reconstructed requests")
    requests = metrics.read_rows(directory / "requests.jsonl")
    if requests != [dict(job_id=j["id"], prompt_sha256=j["prompt_sha256"], prompt=j["prompt"]) for j in jobs]:
        raise ValueError("loss reason cache requests changed")
    return dict(directory=directory, jobs=jobs, provenance=provenance, signature=signature,
                paths={source, directory / "plan.json", directory / "signature.json", directory / "requests.jsonl",
                       directory / "judgments.jsonl", ARENA / "classify_loss_reasons.py"})


def prepare(spec_path, out):
    spec_path, out = Path(spec_path).resolve(), Path(out).resolve()
    spec = read(spec_path)
    for key in ("mark_as_new", "generate_report"):
        if type(spec.get(key, True)) is not bool:
            raise ValueError(key + " must be a boolean")
    analysis = report_settings(spec)
    resolve = lambda p: (spec_path.parent / p).resolve()
    base_path = resolve(spec["baseline_report_spec"])
    base = read(base_path)
    base_resolve = lambda p: (base_path.parent / p).resolve()
    board_path = base_resolve(base["leaderboard"])
    battle_paths = [base_resolve(p) for p in base["battles"]]
    board = read(board_path)
    pool = load_pool(battle_paths)
    build_data(board, battle_paths, version="validation", label="validation")
    diagnostics_path, manifest_path = (base_resolve(base[k]) for k in ("diagnostics", "run_manifest"))
    diagnostics, manifest = read(diagnostics_path), read(manifest_path)
    attach_diagnostics(build_data(board, battle_paths, version="validation", label="validation"), diagnostics)
    models = sorted(row["model"] for row in board["rows_fit"])
    if sorted(manifest["selected"]) != models:
        raise ValueError("baseline run roster differs from leaderboard")
    policy = diagnostics["policy"]
    if (policy["selection"], policy["main_budget_seconds"], policy["retry_budget_seconds"]) != ("first_300s", 300, 600):
        raise ValueError("this entry requires the first-300s baseline policy")
    model = spec["model"]
    if set(model) - {"name", "model_id", "base_url_env", "api_key_env", "connection_mode", "supported_context"}:
        raise ValueError("model config accepts identifiers and environment names, never credentials")
    if not generation.NAME.fullmatch(model["name"]) or model["name"] in models:
        raise ValueError("new model needs a unique filesystem-safe name")
    if not isinstance(model["model_id"], str) or not model["model_id"].strip():
        raise ValueError("model_id is required")
    if model.get("connection_mode", "direct") not in ("direct", "relay"):
        raise ValueError("invalid connection_mode")
    for key in ("base_url_env", "api_key_env"):
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", model[key]):
            raise ValueError("invalid model environment variable name")
    if set(spec.get("runtime", {})) - RUNTIME_KEYS:
        raise ValueError("unsupported runtime override; keep credentials in env files")
    config_path = resolve(spec.get("config", "config.json"))
    cfg = load_config(config_path)
    template_path = (ARENA / cfg["judge"]["prompt_template"]).resolve()
    ruler = dict(judge_model=cfg["judge"]["model"], prompt_sha256=generation.file_sha256(template_path),
                 criteria_mode=cfg["judge"]["criteria_mode"])
    if ruler != pool.ruler or (cfg["judge"].get("prompt_sha256") and cfg["judge"]["prompt_sha256"] != ruler["prompt_sha256"]):
        raise ValueError("judge model, prompt or criteria differs from baseline")
    if scoring_settings(cfg) != board["metadata"]["engine_config"]:
        raise ValueError("BT settings differ from baseline")
    for relative, expected in board["metadata"].get("code_sha256", {}).items():
        if relative.startswith("vendor/") and generation.file_sha256(ARENA / relative) != expected:
            raise ValueError("BT core differs from baseline")
    task_path = base_resolve(base["tasks"])
    if not any(s["sha256"] == generation.file_sha256(task_path) for s in manifest["sources"]):
        raise ValueError("baseline task catalog changed")
    tasks = {t["task_id"]: t for t in metrics.read_rows(task_path)
             if t["task_id"] not in policy.get("excluded_tasks", {})}
    if len(tasks) != diagnostics["task_count"]:
        raise ValueError("baseline task scope mismatch")
    classification = None
    if spec.get("classification_taxonomy") and not spec.get("classification_tasks"):
        raise ValueError("classification_taxonomy requires classification_tasks")
    if spec.get("classification_tasks"):
        from dimension_leaderboard import build_dimension_data
        classified_path = resolve(spec["classification_tasks"])
        taxonomy_path = (resolve(spec["classification_taxonomy"]) if spec.get("classification_taxonomy")
                         else classified_path.with_name("taxonomy.json"))
        dimensions = build_dimension_data(pool.records, board["rows_fit"], tasks_path=task_path,
                                          classification_path=classified_path, taxonomy_path=taxonomy_path)
        provenance = dimensions["provenance"]
        classified_ids = {row["task_id"] for row in provenance["classification_records"]}
        if set(tasks) - classified_ids:
            raise ValueError("classification catalog must cover every evaluated task")
        classification = dict(tasks=classified_path, taxonomy=taxonomy_path,
                              sources=[Path(item["path"]) for item in provenance["confirmation_sources"]])
    rubric_path = (generation.ROOT / cfg["dataset"].get("tasks_with_rubrics", "data/14_final/tasks_with_rubrics.jsonl")).resolve()
    import run_arena as arena
    rubric_tasks = arena.RT.load_tasks(rubric_path)
    if set(tasks) - set(rubric_tasks):
        raise ValueError("missing task rubrics")
    for tid, task in tasks.items():
        if rubric_tasks[tid]["turns"] != task["turns"] or rubric_tasks[tid].get("workspace_files", []) != task.get("workspace_files", []):
            raise ValueError("rubric catalog task evidence differs from baseline")
    try:
        arena.gate_rubrics({tid: rubric_tasks[tid] for tid in tasks}, allow_draft=False)
    except SystemExit as exc:
        raise ValueError(str(exc)) from None
    images, versions = set(), set()
    for runs in manifest["selected"].values():
        for tid, run in runs.items():
            if tid not in tasks or run["attempt"] != 0 or run["budget"] != 300:
                raise ValueError("baseline selected run scope mismatch")
            record = verify_run(run, tid)
            images.add(record.get("sandbox", {}).get("image"))
            versions.add(record.get("sandbox", {}).get("opencode_version"))
    if len(images) != 1 or not generation.IMAGE_DIGEST.fullmatch(next(iter(images)) or "") or len(versions) != 1 or None in versions:
        raise ValueError("baseline image digest or OpenCode version is not uniform")
    runtime = dict(spec.get("runtime", {}))
    image = next(iter(images))
    if runtime.get("EVAL_IMAGE", image) != image:
        raise ValueError("new model image differs from baseline")
    runtime["EVAL_IMAGE"] = image
    opencode = read(generation.SANDBOX / "opencode.json")
    model_cfg = opencode["provider"]["openai"]["models"]
    limits = model_cfg.get(model["model_id"], next(iter(model_cfg.values())))
    if not limits.get("tool_call") or opencode.get("lsp") is not False or opencode.get("mcp") != {}:
        raise ValueError("unexpected OpenCode tool configuration")
    if int(model["supported_context"]) < limits["limit"]["context"]:
        raise ValueError("model context is smaller than harness context; create a new comparison")
    post_path = resolve(spec["postprocess_spec"])
    post = read(post_path)
    reason_taxonomy_path = (post_path.parent / post["reason_taxonomy"]).resolve() if post.get("reason_taxonomy") else None
    if reason_taxonomy_path:
        metrics.load_reason_taxonomy(reason_taxonomy_path)
    label_path = (post_path.parent / post["correction_labels"]).resolve()
    if generation.file_sha256(task_path) != read(label_path / "manifest.json")["source_sha256"]:
        raise ValueError("correction labels do not match task catalog")
    if load_config((post_path.parent / post["judge_config"]).resolve())["judge"] != cfg["judge"]:
        raise ValueError("postprocess judge differs from configured judge")
    archives = [base_resolve(p) for p in base.get("full_archives", [])]
    wanted = {r["uid"]: r for r in pool.records}
    current_rows = {r["uid"]: r for p in battle_paths for r in metrics.read_rows(p)
                    if r.get("uid") in wanted and normalized_row(r) == wanted[r["uid"]]}
    if set(current_rows) != set(wanted):
        raise ValueError("missing exact baseline battle rows")
    full = [copy.deepcopy(current_rows[r["uid"]]) for r in pool.records]
    for row in full:
        for side in ("a", "b"):
            run = manifest["selected"][row["model_" + side]][row["task_id"]]
            choice = row.get("run_choice", {}).get(side, {})
            if choice.get("file") != run["file"] or (choice.get("sha256") and choice["sha256"] != run["sha256"]):
                raise ValueError("baseline battle does not match selected runs")
    by_uid = {r["uid"]: r for r in full}
    for path in archives:
        for old in metrics.read_rows(path):
            row = by_uid.get(old.get("uid"))
            if not row or not metrics.reason_matches(wanted[row["uid"]], old, manifest["selected"]):
                continue
            if row.get("reason") and row["reason"] != old["reason"]:
                raise ValueError("conflicting exact-run judge reasons")
            row["reason"] = old["reason"]
    paths = {spec_path, base_path, board_path, diagnostics_path, manifest_path, config_path, post_path,
             task_path, rubric_path, template_path, label_path / "manifest.json", label_path / "correction_events.jsonl",
             *battle_paths, *archives, *metrics.PROMPTS.values(), metrics.LOSS_REASON_PROMPT,
             *(ARENA / name for name in ("add_model.py", "gen_trajectories.py", "run_arena.py", "render_trajectory.py",
                 "build_diagnostics.py", "build_leaderboard.py", "postprocess_leaderboard.py", "export_html.py",
                 "export_model_report.py", "model_report_automation.py", "export_category_report.py",
                 "category_report_writer.py", "report_template.html", "model_report_template.html")),
             *ARENA.glob("prompts/model_report*.md"),
             *(ARENA / "prompts/zh" / f"model_report_{kind}_v1.md" for kind in ("case", "summary")),
             *ARENA.glob("vendor/arena_plugin/arena_plugin/core/*.py"),
             *(generation.SANDBOX / name for name in ("run_task_eval.py", "create_eval_sandbox.py", "opencode_runtime_config.py",
                 "credential_redaction.py", "e2b_model_relay.py", "sandbox_model_relay_server.py", "opencode.json")),
             *(generation.ROOT / "trajectory_viewer" / name for name in ("comparison.py", "run_bundle.py", "file_diff.py"))}
    local = config_path.with_name("config.local.json")
    if local.exists():
        paths.add(local)
    if reason_taxonomy_path:
        paths.update({reason_taxonomy_path, ARENA / "prompts/judge_loss_reasons_v2.md"})
    if classification:
        paths.update({classification["tasks"], classification["taxonomy"], *classification["sources"],
                      ARENA / "dimension_leaderboard.py", ARENA / "dimension_section.html",
                      ARENA / "track_report_analysis.py", ARENA / "prompts/zh/model_report_track_v1.md"})
    seed = base_resolve(base["behavior_metrics"])
    paths.update(p for p in (seed, seed.with_name("plan.json"), seed.with_name("judgments.jsonl")) if p.exists())
    reason_cache = None
    if spec.get("loss_reason_cache_dir"):
        reason_cache = load_loss_reason_cache(resolve(spec["loss_reason_cache_dir"]), pool, full, manifest["selected"],
                                             reason_taxonomy_path, cfg["judge"]["model"], board["metadata"]["battle_pool_sha256"])
        paths.update(reason_cache["paths"])
    for task in tasks.values():
        for asset in task.get("workspace_files", []):
            asset_path = (task_path.parent / asset["source_path"]).resolve()
            if not asset_path.is_relative_to(task_path.parent):
                raise ValueError("attachment path escapes task directory")
            if asset.get("sha256") and generation.file_sha256(asset_path) != asset["sha256"]:
                raise ValueError("attachment hash mismatch")
            paths.add(asset_path)
    if any(p.is_relative_to(out) for p in paths) or out == spec_path.parent:
        raise ValueError("output directory must not contain baseline or configuration inputs")
    concurrency, workers = int(spec.get("concurrency", 1)), int(spec.get("workers", 4))
    if min(concurrency, workers) < 1:
        raise ValueError("concurrency and workers must be positive")
    fingerprint = {str(p): generation.file_sha256(p) for p in sorted(paths)}
    return dict(spec=spec, spec_path=spec_path, out=out, base=base, base_path=base_path, cfg=cfg,
                config_path=config_path, task_path=task_path, tasks=tasks, rubric_tasks=rubric_tasks,
                template=template_path.read_text(), ruler=ruler, pool=pool, full=full, models=models,
                manifest=manifest, policy=policy, post=post, label_path=label_path, seed=seed,
                reason_taxonomy_path=reason_taxonomy_path, reason_cache=reason_cache,
                classification=classification, report_analysis=analysis,
                runtime=runtime, opencode_version=next(iter(versions)), limits=limits["limit"],
                signature=metrics.digest(fingerprint), inputs=fingerprint)


def select_new(plan):
    spec, out, name = plan["spec"], plan["out"], plan["spec"]["model"]["name"]
    if spec.get("trajectory_dir"):
        return select_runs((plan["spec_path"].parent / spec["trajectory_dir"]).resolve(), set(plan["tasks"]))
    selected, retries, audit = {}, {}, {}
    root = out / "trajectories/.generation/attempts" / name
    for tid in plan["tasks"]:
        attempts = sorted((root / tid).glob("*/request.json"), key=lambda p: read(p)["started_ns"])
        empty = []
        for attempt in attempts:
            terminal = [p for p in attempt.parent.glob("*.json") if RUN_NAME.fullmatch(p.name)]
            if not terminal:
                empty.append(str(attempt.parent))
                continue
            first, followup, detail = select_runs(attempt.parent, {tid})
            selected.update(first)
            retries.update(followup)
            audit[tid] = dict(detail, attempts_without_terminal_records=empty)
            break
    return selected, retries, audit


def selection(plan):
    selected, retries, audit = select_new(plan)
    if set(selected) != set(plan["tasks"]):
        raise Pending("not all tasks have a verified first-300s run; inspect original attempt logs")
    name = plan["spec"]["model"]["name"]
    for tid, run in selected.items():
        record = verify_run(run, tid)
        if record.get("run_status") == "redaction_failed" or not record.get("redaction", {}).get("applied"):
            raise ValueError("new model trajectory failed redaction validation")
        if record.get("model", {}).get("model_id") != plan["spec"]["model"]["model_id"]:
            raise ValueError("new model trajectory model ID mismatch")
        expected_turns = [{k: t.get(k, []) for k in ("idx", "user_message", "attachments")} for t in plan["tasks"][tid]["turns"]]
        if metrics.safe(record["task"].get("turns")) != metrics.safe(expected_turns):
            raise ValueError("new model trajectory task turns differ from baseline")
        sandbox = record.get("sandbox", {})
        if sandbox.get("image") != plan["runtime"]["EVAL_IMAGE"] or sandbox.get("opencode_version") != plan["opencode_version"]:
            raise ValueError("new model sandbox differs from baseline")
    for tid, run in retries.items():
        verify_run(run, tid)
    manifest = copy.deepcopy(plan["manifest"])
    manifest["selected"][name], manifest["retries"][name], manifest["audit"][name] = selected, retries, audit
    manifest["sources"].append(dict(path=str(plan["spec_path"]), sha256=generation.file_sha256(plan["spec_path"])))
    write(plan["out"] / "run_manifest.json", manifest)


def incremental_battles(plan, live):
    import run_arena as arena
    out, name = plan["out"], plan["spec"]["model"]["name"]
    manifest = read(out / "run_manifest.json")
    runs = {}
    for model, entries in manifest["selected"].items():
        runs[model] = {}
        for tid, run in entries.items():
            verify_run(run, tid)
            runs[model][tid] = arena.RunChoice(tid, run["status"], Path(run["path"]), run["stamp"], run.get("error_type"), 1)
    ctx = arena.Context(plan["cfg"], plan["rubric_tasks"], {tid: False for tid in plan["tasks"]},
                        runs, plan["template"], plan["ruler"], out / "incremental")
    archive = arena.Archive(ctx.out_dir)
    cached_dir = ctx.out_dir / "results"
    archived = {r["uid"] for r in metrics.read_rows(archive.full_path) if r.get("outcome")} if archive.full_path.exists() else set()
    schedule, rows = [], []
    for opponent in plan["models"]:
        for idx, tid in enumerate(sorted(plan["tasks"])):
            a, b = (name, opponent) if idx % 2 == 0 else (opponent, name)
            uid = metrics.digest([plan["signature"], a, b, tid])[:24]
            schedule.append(dict(uid=uid, model_a=a, model_b=b, task_id=tid))
    schedule_order = {item["uid"]: idx for idx, item in enumerate(schedule)}
    write(ctx.out_dir / "schedule.json", schedule)
    credentials = metrics.resolve_credentials(plan["cfg"]) if live else None

    def judge(row):
        try:
            response = metrics.call_judge(row["prompt"], cfg=plan["cfg"]["judge"],
                                          base_url=credentials[0], api_key=credentials[1])
            verdict = arena.parse_verdict(response["content"], plan["cfg"]["valid_outcomes"])
            row.update(outcome=verdict["result"], reason=verdict["reason"], decided_by="judge",
                       judge_raw=response["content"], judge_usage=response.get("usage"))
            return metrics.safe(row)
        except Exception as exc:
            row.update(outcome=None, decided_by="skipped", routing=dict(action="judge_error", reason="judge request or validation failed"),
                       error_type=type(exc).__name__)
            return metrics.safe(row)

    def commit(row):
        if row["routing"]["action"] != "judge_error":
            write(cached_dir / (row["uid"] + ".json"), row)
        archive.write_batch(uuid.uuid4().hex, [metrics.safe(row)])
        if not row.get("outcome"):
            archive.write_skipped([metrics.safe(row)])

    pending = []
    for item in schedule:
        cached = cached_dir / (item["uid"] + ".json")
        if cached.exists():
            row = read(cached)
            for key in ("uid", "model_a", "model_b", "task_id"):
                if row[key] != item[key]:
                    raise ValueError("cached battle identity mismatch")
            for side in ("a", "b"):
                if row["run_choice"][side] != manifest["selected"][row["model_" + side]][row["task_id"]]:
                    raise ValueError("cached battle trajectory changed")
            if row.get("outcome") and row["uid"] not in archived:
                commit(row)
            rows.append(row)
            continue
        row = arena.prepare_battle(ctx, dict(model_a=item["model_a"], model_b=item["model_b"], question_id=item["task_id"]),
                                   session_id="add-" + plan["signature"][:16], batch_id=item["uid"])
        row["uid"] = item["uid"]
        row["run_choice"] = {s: manifest["selected"].get(row["model_" + s], {}).get(row["task_id"], {}) for s in ("a", "b")}
        if row["routing"]["action"] == "judge":
            pending.append(row)
        else:
            commit(row)
            rows.append(row)
    if pending and live:
        with ThreadPoolExecutor(max_workers=int(plan["spec"].get("workers", 4))) as pool:
            for row in pool.map(judge, pending):
                commit(row)
                rows.append(row)
    unresolved = len(schedule) - len(rows) + sum(r["routing"]["action"] == "judge_error" for r in rows)
    write(ctx.out_dir / "coverage.json", dict(scheduled=len(schedule), accepted=sum(bool(r.get("outcome")) for r in rows),
        skipped=sum(r["routing"]["action"] == "skip" for r in rows), unresolved=unresolved))
    if unresolved:
        raise Pending(f"{unresolved} incremental battles need judge results; rerun resumes")
    rows.sort(key=lambda r: schedule_order[r["uid"]])
    combined = [*plan["full"], *(r for r in rows if r.get("outcome"))]
    if not any(name in (r["model_a"], r["model_b"]) for r in rows if r.get("outcome")):
        raise Pending("new model has no accepted battles")
    atomic_text(out / "battles.jsonl", "".join(json.dumps(metrics.safe({k: v for k, v in row.items() if k != "prompt"}), ensure_ascii=True) + "\n" for row in combined))
    load_pool([out / "battles.jsonl"])


def leaderboard(plan):
    out = plan["out"]
    manifest = read(out / "run_manifest.json")
    diagnostic = summarize(manifest["selected"], manifest["retries"], set(plan["tasks"]))
    report = build_report(load_pool([out / "battles.jsonl"]), plan["cfg"])
    if sorted(row["model"] for row in report["rows_fit"]) != sorted(manifest["selected"]):
        raise ValueError("merged battle pool does not cover the full model roster")
    policy = copy.deepcopy(plan["policy"])
    policy["notes"] = [*policy.get("notes", []), "Incremental model admission; old battles reused, all BT ratings refitted."]
    # The legacy singular field describes a historical admission, not a list
    # of badges to carry forward from the starting baseline.
    previous_new = policy.get("incremental_models", [])
    if not isinstance(previous_new, list) or any(not isinstance(name, str) or not name for name in previous_new):
        raise ValueError("run_policy.incremental_models must be a non-empty-name list")
    current_name = plan["spec"]["model"]["name"]
    mark_as_new = plan["spec"].get("mark_as_new", True)
    additions = [current_name] if mark_as_new else []
    policy["incremental_models"] = list(dict.fromkeys([*previous_new, *additions]))
    policy["incremental_model"] = current_name
    policy["mark_as_new"] = mark_as_new
    policy["generate_report"] = plan["spec"].get("generate_report", True)
    policy["incremental_schedule"] = dict(selection="all opponent/task combinations in sorted order", slots="alternating A/B per opponent")
    policy["new_model_runtime"] = dict(image=plan["runtime"]["EVAL_IMAGE"], opencode_version=plan["opencode_version"],
        limits=plan["limits"], connection_mode=plan["spec"]["model"].get("connection_mode", "direct"),
        supported_context=plan["spec"]["model"]["supported_context"],
        generation_manifest=str(out / "trajectories/.generation/manifest.json"),
        network_probe="see trajectories/.generation/preflight_*.log" if not plan["spec"].get("trajectory_dir") else "external generation; retain original validation logs")
    report["metadata"]["run_policy"] = policy
    diagnostic.update(policy=policy, battle_pool_sha256=report["metadata"]["battle_pool_sha256"])
    write(out / "diagnostics.json", diagnostic)
    export_report(report, out / "leaderboard")


def seed_metrics(plan, current, destination):
    """Import individual validated decisions; aggregate statistics are always rebuilt."""
    adopted, sources, archive_hashes = {}, [], {}

    def adopt(job, old, row, archive):
        if (job["status"] != "pending" or job["prompt_sha256"] != old["prompt_sha256"]
                or any(job[k] != old[k] for k in ("kind", "model", "task_id", "evidence"))):
            return
        result = metrics.validate_answer(job["kind"], row["result"], job["payload"])
        previous = adopted.get(job["id"])
        if previous and previous["result"] != result:
            raise ValueError("conflicting imported metric results")
        if archive not in archive_hashes:
            archive_hashes[archive] = generation.file_sha256(archive)
        adopted[job["id"]] = dict(row, job_id=job["id"], result=result, judge_model=current["judge_cfg"]["model"],
            signature=current["signature"], imported_from=dict(path=str(archive), sha256=archive_hashes[archive],
                job_id=row["job_id"], prompt_sha256=row["prompt_sha256"], signature=row.get("signature")))

    def successes(jobs, archive, judge_model, signature=None, legacy=False):
        by_id = {j["id"]: j for j in jobs}
        found = {}
        for row in metrics.read_rows(archive):
            old = by_id.get(row.get("job_id"))
            if (not old or row.get("status") != "ok" or row.get("prompt_sha256") != old["prompt_sha256"]
                    or row.get("judge_model", judge_model if legacy else None) != judge_model
                    or (signature is not None and row.get("signature") != signature)):
                continue
            previous = found.get(old["id"])
            if previous and previous["result"] != row["result"]:
                raise ValueError("conflicting cached metric results")
            found[old["id"]] = row
        return found

    seed = plan["seed"]
    old_plan_path, old_archive = seed.with_name("plan.json"), seed.with_name("judgments.jsonl")
    if all(p.exists() for p in (seed, old_plan_path, old_archive)):
        old_plan = read(old_plan_path)
        matching = all(old_plan["provenance"].get(k) == current["provenance"].get(k)
                       for k in ("judge_model", "endpoint_sha256", "label_version"))
        sources.append(dict(path=str(old_archive), identity_matches=matching))
        if matching:
            from model_report_automation import source_audit
            source_audit(read(seed), old_plan, metrics.read_rows(old_archive), plan["pool"].records,
                         read((plan["base_path"].parent / plan["base"]["diagnostics"]).resolve()))
            old_jobs = {j["id"]: j for j in old_plan["jobs"]}
            old_rows = successes(old_plan["jobs"], old_archive, current["judge_cfg"]["model"], legacy=True)
            for job in current["jobs"]:
                old, row = old_jobs.get(job["id"]), old_rows.get(job["id"])
                kind = job["kind"]
                if (old and row and old_plan["provenance"]["prompt_sha256"].get(kind)
                        == current["provenance"]["prompt_sha256"].get(kind)):
                    adopt(job, old, row, old_archive)

    cache = plan.get("reason_cache")
    if cache:
        if cache["provenance"]["endpoint_sha256"] != current["provenance"]["endpoint_sha256"]:
            raise ValueError("loss reason cache endpoint mismatch")
        archive = cache["directory"] / "judgments.jsonl"
        old_rows = successes(cache["jobs"], archive, current["judge_cfg"]["model"], signature=cache["signature"])
        # The classifier and the full metrics pipeline use different job IDs.
        # Attribute by battle, then require the exact request and evidence.
        old_jobs = {j["evidence"]["battle_uid"]: j for j in cache["jobs"]}
        sources.append(dict(path=str(archive), identity_matches=True))
        for job in current["jobs"]:
            if job["kind"] != "loss_reasons":
                continue
            old = old_jobs.get(job["evidence"]["battle_uid"])
            row = old_rows.get(old["id"]) if old else None
            if row:
                adopt(job, old, row, archive)

    destination.mkdir(parents=True, exist_ok=True)
    archive = destination / "judgments.jsonl"
    with (destination / ".lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("postprocess output is already in use") from None
        existing = successes(current["jobs"], archive, current["judge_cfg"]["model"]) if archive.exists() else {}
        additions = [row for key, row in adopted.items() if key not in existing]
        jobs = {j["id"]: j for j in current["jobs"]}
        for key in adopted.keys() & existing.keys():
            job = jobs[key]
            if metrics.validate_answer(job["kind"], existing[key]["result"], job["payload"]) != adopted[key]["result"]:
                raise ValueError("import conflicts with existing metric result")
        with archive.open("a", encoding="utf-8") as stream:
            for row in additions:
                stream.write(metrics.dumps(metrics.safe(row)) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
    counts = {kind: sum(current_job["id"] in adopted for current_job in current["jobs"] if current_job["kind"] == kind)
              for kind in metrics.KINDS}
    write(destination / "cache_imports.json", dict(sources=sources, reusable_by_kind=counts,
          reusable=len(adopted), appended=len(additions), already_present=len(adopted)-len(additions)))
    print("Metric cache: " + json.dumps(counts, sort_keys=True), flush=True)


def detailed_metrics(plan, live):
    out = plan["out"]
    spec = dict(leaderboard=str(out / "leaderboard/leaderboard.json"), battles=[str(out / "battles.jsonl")],
                tasks=str(plan["task_path"]), correction_labels=str(plan["label_path"]),
                run_manifest=str(out / "run_manifest.json"), full_archives=[str(out / "battles.jsonl")],
                judge_config=str(plan["config_path"]), max_input_chars=plan["post"].get("max_input_chars", 90000),
                workers=int(plan["spec"].get("workers", 4)))
    if plan.get("reason_taxonomy_path"):
        spec["reason_taxonomy"] = str(plan["reason_taxonomy_path"])
    spec_path = out / "postprocess_spec.json"
    write(spec_path, spec)
    current = metrics.build_plan(spec_path)
    destination = out / "metrics"
    seed_metrics(plan, current, destination)
    code = metrics.main(["--spec", str(spec_path), "--out", str(destination), *(["--run"] if live else [])])
    if code == 3:
        raise Pending("detailed metrics still need valid judge results")
    if code != 0:
        raise ValueError("behavior metrics stage failed")
    summary = read(destination / "behavior_metrics.json")
    if any(any(m["pending"] for m in row["metrics"].values()) or row["loss_reasons"]["status"] != "complete"
           for row in summary["models"].values()):
        raise Pending("detailed metrics still need valid judge results")


def html(plan):
    out = plan["out"]
    data = build_data(read(out / "leaderboard/leaderboard.json"), [out / "battles.jsonl"],
                      version=out.name, label=plan["spec"].get("label", out.name))
    attach_diagnostics(data, read(out / "diagnostics.json"))
    attach_behavior_metrics(data, read(out / "metrics/behavior_metrics.json"))
    if plan.get("classification"):
        attach_dimensions(data, [out / "battles.jsonl"], tasks_path=plan["task_path"],
                          classification_path=plan["classification"]["tasks"],
                          taxonomy_path=plan["classification"]["taxonomy"])
    data["leaderboard_source"] = dict(path=str(out / "leaderboard/leaderboard.json"),
                                      sha256=generation.file_sha256(out / "leaderboard/leaderboard.json"))
    atomic_text(out / "leaderboard/leaderboard.html", render_html(data))
    write(out / "baseline_spec.json", result_spec(plan))


def result_spec(plan):
    out = plan["out"]
    spec = dict(tasks=str(plan["task_path"]),
                battles=[str(out / "battles.jsonl")], full_archives=[str(out / "battles.jsonl")],
                **{k: str(out / v) for k, v in dict(leaderboard="leaderboard/leaderboard.json", diagnostics="diagnostics.json",
                    behavior_metrics="metrics/behavior_metrics.json", run_manifest="run_manifest.json").items()})
    if plan.get("classification"):
        spec.update(classification_tasks=str(plan["classification"]["tasks"]),
                    classification_taxonomy=str(plan["classification"]["taxonomy"]))
    return spec


def focused_report(plan, live):
    import export_category_report
    out = plan["out"]
    spec = dict(result_spec(plan), focus_model=plan["spec"]["model"]["name"], version=out.name,
                new_model_demo=False, mark_as_new=plan["spec"].get("mark_as_new", True),
                label=plan["spec"].get("label", out.name))
    write(out / "model_report_spec.json", spec)
    analysis = plan["report_analysis"]
    args = ["--spec", str(out / "model_report_spec.json"), "--out", str(out / "model_report/report.html"),
            "--analysis-model", analysis["model"], "--analysis-url", analysis["endpoint"],
            "--api-key-env", analysis["api_key_env"]]
    for key in ("workers", "max_tokens", "summary_max_tokens", "timeout", "max_retries", "max_input_chars"):
        args.extend(["--" + key.replace("_", "-"), str(analysis[key])])
    if plan.get("classification"):
        args.extend(["--classification-tasks", str(plan["classification"]["tasks"]),
                     "--classification-taxonomy", str(plan["classification"]["taxonomy"])])
    for path in plan["spec"].get("env_files", []):
        args.extend(["--env-file", str((plan["spec_path"].parent / path).resolve())])
    code = export_category_report.main([*args, *(["--run-analysis"] if live else [])])
    if code == 3:
        raise Pending("report analyses need valid LLM results")
    if code != 0:
        raise ValueError("model report stage failed")


def generate(plan, live):
    spec, out = plan["spec"], plan["out"]
    if spec.get("trajectory_dir"):
        return
    if not live:
        raise Pending("trajectory generation requires --run or an existing trajectory_dir")
    env = generation.load_environment([(plan["spec_path"].parent / p).resolve() for p in spec.get("env_files", [])])
    model = spec["model"]
    for source, dest in ((model["base_url_env"], "EVAL_LLM_BASE_URL"), (model["api_key_env"], "EVAL_LLM_API_KEY")):
        if not env.get(source):
            raise ValueError("missing model environment variable: " + source)
        env[dest] = env[source]
    env.update({k: str(v) for k, v in plan["runtime"].items()})
    env["EVAL_OPENCODE_MODEL"] = "openai/" + model["model_id"]
    if spec.get("clear_proxy", False):
        for key in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "all_proxy"):
            env.pop(key, None)
    python = spec.get("eval_python", sys.executable)
    if "/" in python and not Path(python).is_absolute():
        python = str((plan["spec_path"].parent / python).absolute())
    gen_plan = generation.Plan([dict(name=model["name"], source_model=model["name"], gateway_model_id=model["model_id"], thinking=None)],
        list(plan["tasks"].values()), plan["task_path"], out / "trajectories", python,
        int(spec.get("concurrency", 1)), int(spec.get("concurrency", 1)), 300,
        generation.DEFAULT_RETRY_TURN_WAIT_SECONDS, False, False,
        model.get("connection_mode", "direct"), "full")
    stop = threading.Event()
    previous = {sig: signal.signal(sig, lambda *_: stop.set()) for sig in (signal.SIGINT, signal.SIGTERM)}
    try:
        rows = generation.execute(gen_plan, env, stop=stop)
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)
    if stop.is_set():
        raise KeyboardInterrupt
    if any(row["status"] not in {"completed", "failed"} for row in rows):
        raise Pending("generation has invalid, redaction-failed or unfinished outputs")


OUTPUTS = dict(generation=["trajectories/.generation/manifest.json"], selection=["run_manifest.json"],
    battles=["battles.jsonl", "incremental/schedule.json", "incremental/coverage.json"],
    leaderboard=["diagnostics.json", "leaderboard/leaderboard.json", "leaderboard/leaderboard.csv", "leaderboard/leaderboard.md"],
    metrics=["metrics/plan.json", "metrics/behavior_metrics.json", "metrics/cache_imports.json"],
    html=["leaderboard/leaderboard.html", "baseline_spec.json"],
    report=["model_report_spec.json", "model_report/report.html", "model_report/report.json", "model_report/report.sources.json",
            "model_report/category_report_spec.json", "model_report/category_case_plan.json"])


def execute(plan, live, stop_after=None):
    if stop_after and stop_after not in enabled_stages(plan["spec"]):
        raise ValueError("requested stop stage is disabled: " + stop_after)
    out = plan["out"]
    out.mkdir(parents=True, exist_ok=True)
    with (out / ".pipeline.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("another process owns this pipeline output") from None
        state_path = out / "pipeline.json"
        if state_path.exists():
            state = read(state_path)
            if state["signature"] != plan["signature"]:
                raise ValueError("pipeline inputs changed; use a new output directory")
        else:
            if any(p.name != ".pipeline.lock" for p in out.iterdir()):
                raise ValueError("unmanaged output directory; choose a fresh directory")
            state = dict(schema_version="agent_arena_admission.v1", signature=plan["signature"], inputs=plan["inputs"], stages={})
        for sig, item in state["stages"].items():
            if item["status"] == "complete":
                for path, expected in item.get("outputs", {}).items():
                    if generation.file_sha256(Path(path)) != expected:
                        raise ValueError("completed stage output changed: " + sig)
        if state["stages"].get("selection", {}).get("status") == "complete":
            manifest = read(out / "run_manifest.json")
            for kind in ("selected", "retries"):
                for runs in manifest[kind].values():
                    for tid, run in runs.items():
                        verify_run(run, tid)
        # Loading credentials is only necessary for an explicitly live invocation.
        if live:
            environment = generation.load_environment([(plan["spec_path"].parent / p).resolve() for p in plan["spec"].get("env_files", [])])
            for key, value in environment.items():
                os.environ.setdefault(key, value)
        def bind_endpoint(key, variable=None, *, value=None):
            value = (os.environ.get(variable, "") if value is None else value).strip()
            if not value:
                raise ValueError("missing service endpoint environment variable: " + variable)
            url = generation.urlsplit(value)
            if url.scheme not in ("http", "https") or not url.hostname or url.username or url.password or url.query or url.fragment:
                raise ValueError("service endpoint must be HTTP(S) without credentials or query parameters")
            current = metrics.digest(value.encode())
            bound = state.setdefault("endpoint_sha256", {})
            if key in bound and bound[key] != current:
                raise ValueError("service endpoint changed; use a new output directory")
            bound[key] = current
            write(state_path, state)
        if (live and not plan["spec"].get("trajectory_dir")
                and (state["stages"].get("generation", {}).get("status") != "complete"
                     or os.environ.get(plan["spec"]["model"]["base_url_env"]))):
            bind_endpoint("model", plan["spec"]["model"]["base_url_env"])
        functions = dict(generation=lambda: generate(plan, live), selection=lambda: selection(plan),
            battles=lambda: incremental_battles(plan, live), leaderboard=lambda: leaderboard(plan),
            metrics=lambda: detailed_metrics(plan, live), html=lambda: html(plan), report=lambda: focused_report(plan, live))
        for stage in STAGES:
            if stage not in enabled_stages(plan["spec"]):
                if state["stages"].get(stage, {}).get("status") != "skipped":
                    state["stages"][stage] = dict(status="skipped", reason="generate_report is false")
                    write(state_path, state)
                    with (out / "pipeline_events.jsonl").open("a") as stream:
                        stream.write(metrics.dumps(dict(stage=stage, status="skipped")) + "\n")
                continue
            complete = state["stages"].get(stage, {}).get("status") == "complete"
            if (live and stage in {"battles", "metrics"}
                    and (not complete or os.environ.get(plan["cfg"]["judge"]["base_url_env"]))):
                bind_endpoint("judge", plan["cfg"]["judge"]["base_url_env"])
            if not complete:
                if live and stage == "report":
                    bind_endpoint("report", value=plan["report_analysis"]["endpoint"])
                print("Stage: " + stage, flush=True)
                status = "running"
                state["stages"][stage] = dict(status=status)
                write(state_path, state)
                try:
                    functions[stage]()
                    paths = [out / p for p in OUTPUTS[stage] if (out / p).exists()]
                    state["stages"][stage] = dict(status="complete", outputs={str(p): generation.file_sha256(p) for p in paths})
                except Pending as exc:
                    state["stages"][stage] = dict(status="pending", reason=str(exc))
                    write(state_path, state)
                    return 3
                except BaseException as exc:
                    state["stages"][stage] = dict(status="interrupted" if isinstance(exc, KeyboardInterrupt) else "error", error_type=type(exc).__name__)
                    write(state_path, state)
                    raise
                write(state_path, state)
                with (out / "pipeline_events.jsonl").open("a") as stream:
                    stream.write(metrics.dumps(dict(stage=stage, status="complete")) + "\n")
            if stage == stop_after:
                return 0
        state["status"] = "complete"
        write(state_path, state)
        return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--spec", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--run", action="store_true", help="generate trajectories and call missing judges/report analyses")
    mode.add_argument("--offline", action="store_true", help="execute using existing trajectories and cached results only")
    mode.add_argument("--dry-run", action="store_true", help="default: validate and print plan without credentials or writes")
    parser.add_argument("--stop-after", choices=STAGES)
    args = parser.parse_args(argv)
    try:
        plan = prepare(args.spec, args.out)
        stages = enabled_stages(plan["spec"])
        if args.stop_after and args.stop_after not in stages:
            raise ValueError("requested stop stage is disabled: " + args.stop_after)
        print(json.dumps(dict(new_model=plan["spec"]["model"]["name"], baseline_models=plan["models"],
            tasks=len(plan["tasks"]), old_battles=len(plan["pool"].records),
            max_new_battles=len(plan["tasks"])*len(plan["models"]), stages=list(stages),
            mark_as_new=plan["spec"].get("mark_as_new", True), generate_report=plan["spec"].get("generate_report", True),
            image=plan["runtime"]["EVAL_IMAGE"], context=plan["limits"]["context"],
            report_analysis=dict(model=plan["report_analysis"]["model"], api_type="anthropic_messages",
                                 case_selection="one_distinct_battle_per_observed_loss_category",
                                 legacy_case_limit_ignored="case_limit" in plan["spec"]) if plan["report_analysis"] else None,
            comparison_notes=plan["policy"].get("notes", []), out=str(plan["out"])), ensure_ascii=False, indent=2))
        if not (args.run or args.offline):
            return 0
        code = execute(plan, args.run, args.stop_after)
        print(json.dumps(dict(status="pending" if code == 3 else "complete" if not args.stop_after else "stopped",
                              pipeline=str(plan["out"] / "pipeline.json")), ensure_ascii=True))
        return code
    except KeyboardInterrupt:
        return 130
    except (ValueError, OSError, KeyError, TypeError, RuntimeError, ImportError) as exc:
        print("model admission error: " + metrics.safe(str(exc)), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
