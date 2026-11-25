"""Host-side scheduler for the per-turn reactive Arena judge."""

from __future__ import annotations

import argparse
import hashlib
import itertools
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from .aggregate import aggregate_turn_results
from .prompt import build_prompt
from .schema import (
    PROTOCOL_VERSION,
    VerdictValidationError,
    ensure_finite_usage,
    load_and_validate_verdict,
)
from .workspace import WorkspaceError, materialize_pair
from .worker_process import CLEANUP_POLICY, TERMINATE_GRACE_SECONDS, WorkerCancelled, run_worker

VALID_OUTCOMES = ("A和B都好", "A比B好", "B比A好", "A和B都不好")
ROOT = Path(__file__).resolve().parents[2]
SAFE_ID = re.compile(r"[^A-Za-z0-9_.-]+")


class RunnerError(ValueError):
    pass


@dataclass(frozen=True)
class PairJob:
    uid: str
    task_id: str
    model_a: str
    model_b: str
    trajectory_a: Path
    trajectory_b: Path
    turn_index: int
    task: dict[str, Any]
    record_a: dict[str, Any]
    record_b: dict[str, Any]
    task_source_root: Path | None = None


def _json_rows(path: Path) -> list[dict[str, Any]]:
    try:
        if path.suffix.lower() == ".jsonl":
            return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RunnerError(f"cannot read JSON/JSONL {path}: {type(exc).__name__}") from exc
    if isinstance(value, list):
        return [row for row in value if isinstance(row, dict)]
    if isinstance(value, dict):
        return [value]
    raise RunnerError(f"expected object or array in {path}")


def load_tasks(path: Path) -> dict[str, dict[str, Any]]:
    rows = _json_rows(path)
    result: dict[str, dict[str, Any]] = {}
    for row in rows:
        task_id = str(row.get("task_id") or "")
        if not task_id:
            raise RunnerError("task row has no task_id")
        if task_id in result:
            raise RunnerError(f"duplicate task_id: {task_id}")
        result[task_id] = row
    return result


def _load_record(path: Path) -> dict[str, Any]:
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RunnerError(f"cannot load trajectory {path}: {type(exc).__name__}") from exc
    if not isinstance(record, dict):
        raise RunnerError(f"trajectory is not an object: {path}")
    return record


def _safe_name(value: str) -> str:
    return SAFE_ID.sub("_", value).strip("._") or "job"


def _uid(model_a: str, model_b: str, task_id: str) -> str:
    return hashlib.sha256(f"{model_a}\0{model_b}\0{task_id}".encode()).hexdigest()[:16]


def _job_fingerprint(job: PairJob) -> str:
    """Fingerprint the frozen inputs that determine one turn job."""

    payload = {
        "uid": job.uid,
        "task_id": job.task_id,
        "model_a": job.model_a,
        "model_b": job.model_b,
        "turn_index": job.turn_index,
        "trajectory_a": hashlib.sha256(job.trajectory_a.read_bytes()).hexdigest(),
        "trajectory_b": hashlib.sha256(job.trajectory_b.read_bytes()).hexdigest(),
        "task": job.task,
        "task_source_root": str(job.task_source_root) if job.task_source_root is not None else None,
    }
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def _trajectory_index(directory: Path) -> dict[str, Path]:
    status_rank = {"completed": 0, "failed": 1, "redaction_failed": 2}

    def captured_at(record: dict[str, Any], path: Path) -> str:
        value = record.get("captured_at")
        if value:
            return str(value)
        # Keep compatibility with Arena's generated filename when older
        # trajectory records do not carry captured_at.
        match = re.search(r"__(\d{8}_\d{6})\.trajectory\.json$", path.name)
        return match.group(1) if match else path.name

    result: dict[str, Path] = {}
    for path in sorted(directory.glob("*.trajectory.json")):
        record = _load_record(path)
        task = record.get("task") if isinstance(record.get("task"), dict) else {}
        task_id = str(task.get("task_id") or "")
        if not task_id:
            continue
        # Match run_arena.index_runs: completed trajectories first, then the
        # newest captured_at within the same status.  If timestamps tie, keep
        # the first path from the sorted directory scan for determinism.
        old = result.get(task_id)
        if old is None:
            result[task_id] = path
            continue
        old_record = _load_record(old)
        old_rank = status_rank.get(str(old_record.get("run_status") or "failed"), 9)
        new_rank = status_rank.get(str(record.get("run_status") or "failed"), 9)
        old_captured = captured_at(old_record, old)
        new_captured = captured_at(record, path)
        if new_rank < old_rank or (new_rank == old_rank and new_captured > old_captured):
            result[task_id] = path
    return result


def _task_turn_indices(task: dict[str, Any]) -> list[int]:
    rubrics = task.get("rubrics") if isinstance(task.get("rubrics"), dict) else {}
    raw = rubrics.get("turns") if isinstance(rubrics.get("turns"), list) else []
    result: list[int] = []
    for position, turn in enumerate(raw, start=1):
        if not isinstance(turn, dict):
            continue
        idx = int(turn.get("turn_index") or position)
        if idx not in result:
            result.append(idx)
    return result


def _check_rubric(task: dict[str, Any], *, allow_draft: bool) -> None:
    rubrics = task.get("rubrics") if isinstance(task.get("rubrics"), dict) else {}
    if not _task_turn_indices(task):
        raise RunnerError(f"{task.get('task_id')} has no rubrics.turns")
    if str(rubrics.get("review_status") or "draft") != "reviewed" and not allow_draft:
        raise RunnerError(f"{task.get('task_id')} rubric is not reviewed; use --allow-draft explicitly")
    for idx in _task_turn_indices(task):
        turns = rubrics.get("turns") or []
        current = next((t for t in turns if isinstance(t, dict) and int(t.get("turn_index") or 0) == idx), None)
        if current is None and 1 <= idx <= len(turns):
            current = turns[idx - 1]
        checkpoints = current.get("checkpoints") if isinstance(current, dict) else None
        if not isinstance(checkpoints, list) or not any(isinstance(c, dict) and str(c.get("question") or "").strip() for c in checkpoints):
            raise RunnerError(f"{task.get('task_id')} turn {idx} has no rubric question")


def _pair_paths(row: dict[str, Any], *, project_root: Path, indexes: dict[str, dict[str, Path]]) -> tuple[Path, Path]:
    direct: list[Path | None] = []
    for side in ("a", "b"):
        value = row.get(f"trajectory_{side}") or row.get(f"path_{side}")
        choice = row.get("run_choice") if isinstance(row.get("run_choice"), dict) else {}
        choice = choice.get(side) if isinstance(choice.get(side), dict) else {}
        value = value or choice.get("relative_path") or choice.get("path") or choice.get("file")
        if isinstance(value, str) and value:
            path = Path(value)
            direct.append((project_root / path if not path.is_absolute() else path).resolve())
        else:
            direct.append(None)
    if all(path is not None and path.is_file() for path in direct):
        return direct[0], direct[1]  # type: ignore[return-value]
    model_a, model_b = str(row.get("model_a") or ""), str(row.get("model_b") or "")
    task_id = str(row.get("task_id") or row.get("question_id") or "")
    try:
        resolved: list[Path] = []
        for model, candidate in ((model_a, direct[0]), (model_b, direct[1])):
            if candidate is not None and candidate.is_file():
                resolved.append(candidate)
                continue
            if model not in indexes:
                raise KeyError(model)
            # Existing run_arena battles store only run_choice.*.file.  The
            # index by task_id is authoritative; fall back to the exact file
            # name when a pair was made from a frozen archive.
            if task_id in indexes[model]:
                resolved.append(indexes[model][task_id])
                continue
            filename = Path(str(candidate or "")).name
            matches = [path for path in indexes[model].values() if path.name == filename]
            if len(matches) != 1:
                raise KeyError(f"{model}/{task_id}")
            resolved.append(matches[0])
        return resolved[0], resolved[1]
    except KeyError as exc:
        raise RunnerError(f"cannot resolve trajectory paths for {model_a}/{model_b}/{task_id}") from exc


def build_jobs(
    *,
    tasks: dict[str, dict[str, Any]],
    project_root: Path,
    pairs_path: Path | None = None,
    models: list[str] | None = None,
    trajectory_dirs: dict[str, Path] | None = None,
    task_ids: Iterable[str] | None = None,
    allow_draft: bool = False,
    task_source_root: Path | None = None,
) -> list[PairJob]:
    indexes = {name: _trajectory_index(path) for name, path in (trajectory_dirs or {}).items()}
    rows: list[dict[str, Any]]
    if pairs_path is not None:
        rows = _json_rows(pairs_path)
    else:
        names = list(models or [])
        if len(names) < 2:
            raise RunnerError("--models requires at least two model names when --pairs is omitted")
        common = set(tasks)
        for name in names:
            common &= set(indexes.get(name, {}))
        selected = set(task_ids or common)
        rows = [
            {"model_a": a, "model_b": b, "task_id": task_id}
            for a, b in itertools.combinations(names, 2)
            for task_id in sorted(common & selected)
        ]
    jobs: list[PairJob] = []
    seen: set[tuple[str, int]] = set()
    for row in rows:
        model_a, model_b = str(row.get("model_a") or ""), str(row.get("model_b") or "")
        task_id = str(row.get("task_id") or row.get("question_id") or "")
        if not model_a or not model_b or model_a == model_b or task_id not in tasks:
            raise RunnerError("invalid pair identity")
        task = tasks[task_id]
        _check_rubric(task, allow_draft=allow_draft)
        path_a, path_b = _pair_paths(row, project_root=project_root, indexes=indexes)
        if not path_a.is_file() or not path_b.is_file():
            raise RunnerError(f"trajectory file missing for {task_id}")
        record_a, record_b = _load_record(path_a), _load_record(path_b)
        for record, side in ((record_a, "A"), (record_b, "B")):
            actual = str((record.get("task") or {}).get("task_id") or "")
            if actual and actual != task_id:
                raise RunnerError(f"{side} trajectory task mismatch for {task_id}")
        uid = str(row.get("uid") or _uid(model_a, model_b, task_id))
        for turn_index in _task_turn_indices(task):
            key = (uid, turn_index)
            if key in seen:
                continue
            seen.add(key)
            jobs.append(PairJob(uid, task_id, model_a, model_b, path_a, path_b, turn_index, task, record_a, record_b, task_source_root))
    return jobs


def _load_env_file(path: Path) -> None:
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key, value = key.strip(), value.strip().strip("\"'")
        if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key) and value:
            os.environ.setdefault(key, value)


def _redact(text: str, api_key: str) -> str:
    if api_key:
        text = text.replace(api_key, "[REDACTED]")
    text = re.sub(r"(?i)(Bearer\s+)[A-Za-z0-9._~+/=-]{8,}", r"\1[REDACTED]", text)
    return text


def _write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    temporary.replace(path)


def _job_dir(out: Path, job: PairJob) -> Path:
    return out / "jobs" / _safe_name(job.uid) / f"turn_{job.turn_index:03d}"


def run_one(
    job: PairJob,
    *,
    out: Path,
    project_root: Path,
    model: str,
    execute: bool,
    keep_workspaces: bool,
    timeout: float,
    max_retries: int,
    api_key: str,
    base_url: str,
    python_executable: str,
    template_path: Path | None,
    job_fingerprint: str,
    stop_event: threading.Event | None = None,
) -> dict[str, Any]:
    if stop_event is not None and stop_event.is_set():
        raise WorkerCancelled()
    target = _job_dir(out, job)
    result_path = target / "result.json"
    if result_path.is_file():
        try:
            cached = json.loads(result_path.read_text(encoding="utf-8"))
            cache_usable = cached.get("status") == "success" or (
                cached.get("status") == "prepared" and not execute
            )
            if (cached.get("protocol_version") == PROTOCOL_VERSION
                    and cached.get("job_fingerprint") == job_fingerprint
                    and cache_usable):
                return cached
        except (OSError, json.JSONDecodeError):
            pass
    target.mkdir(parents=True, exist_ok=True)
    workspace = target / "workspace" if keep_workspaces else Path(tempfile.mkdtemp(prefix="arena_gandalf_job_"))
    started = time.monotonic()
    try:
        workspace_root, manifest_a, agent_b_root, manifest_b = materialize_pair(
            job.record_a,
            job.record_b,
            project_root=project_root,
            turn_index=job.turn_index,
            destination=workspace,
            task_override=job.task,
            task_source_root=job.task_source_root,
        )
        prompt, context = build_prompt(
            task=job.task,
            record_a=job.record_a,
            record_b=job.record_b,
            turn_index=job.turn_index,
            workspace_root=workspace_root,
            workspace_manifest_a=manifest_a,
            workspace_manifest_b=manifest_b,
            template_path=template_path,
        )
        prompt_hash = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
        (target / "prompt.md").write_text(_redact(prompt, api_key), encoding="utf-8")
        worker_runtime = {
            "litellm_model_cost_map": (
                "local"
                if os.environ.get("LITELLM_LOCAL_MODEL_COST_MAP", "").lower() == "true"
                else "remote_with_local_fallback"
            ),
            "resource_cleanup": CLEANUP_POLICY,
            "terminate_grace_seconds": TERMINATE_GRACE_SECONDS,
        }
        metadata = {
            "uid": job.uid,
            "task_id": job.task_id,
            "model_a": job.model_a,
            "model_b": job.model_b,
            "turn_index": job.turn_index,
            "prompt_sha256": prompt_hash,
            "job_fingerprint": job_fingerprint,
            "rubric_indices": context["rubric_indices"],
            "workspace": {"agent_a": manifest_a, "agent_b": manifest_b},
            "worker_runtime": worker_runtime,
        }
        _write_json(target / "input_manifest.json", metadata)
        if not execute:
            result = {
                "protocol_version": PROTOCOL_VERSION,
                **{key: metadata[key] for key in ("uid", "task_id", "model_a", "model_b", "turn_index", "prompt_sha256")},
                "status": "prepared",
                "workspace_manifest": metadata["workspace"],
            }
            _write_json(result_path, result)
            return result

        verdict_path = workspace_root / "metadata" / "verdict.json"
        worker_input = workspace_root / "metadata" / "worker_input.json"
        worker_output = workspace_root / "metadata" / "worker_output.json"
        _write_json(worker_input, {"model": model, "prompt": prompt, "workdir": str(workspace_root), "verdict_path": str(verdict_path)})
        env = {"PATH": os.environ.get("PATH", ""), "PYTHONPATH": str(ROOT)}
        for key in ("USE_LITELLM_PROXY", "LITELLM_PROXY_API_BASE", "LITELLM_PROXY_API_KEY", "LLM_EXTRA_HEADERS_JSON", "LITELLM_LOCAL_MODEL_COST_MAP"):
            if os.environ.get(key):
                env[key] = os.environ[key]
        if api_key:
            env["LLM_API_KEY"] = api_key
        if base_url:
            env["LLM_BASE_URL"] = base_url
        trace_lines: list[str] = []
        final_error: str | None = None
        attempt_cleanups: list[dict[str, Any]] = []
        for attempt in range(max_retries + 1):
            cleanup: dict[str, Any] = {"attempt": attempt + 1}
            attempt_cleanups.append(cleanup)
            try:
                # A failed attempt must not leave a verdict which a later
                # worker could accidentally inherit as its own result.
                verdict_path.unlink(missing_ok=True)
                worker_output.unlink(missing_ok=True)
                completed = run_worker(
                    [python_executable, "-m", "arena.gandalf_judge.openhands_worker", "--input", str(worker_input), "--output", str(worker_output)],
                    cwd=str(ROOT),
                    env=env,
                    timeout=timeout,
                    cleanup=cleanup,
                    stop_event=stop_event,
                )
                trace_lines.append(f"attempt={attempt + 1} exit_code={completed.returncode}\nstdout:\n{completed.stdout}\nstderr:\n{completed.stderr}")
                if cleanup.get("errors"):
                    final_error = "worker resource cleanup failed"
                    break
                if completed.returncode != 0:
                    final_error = f"worker exited with code {completed.returncode}"
                else:
                    verdict = load_and_validate_verdict(verdict_path, turn_index=job.turn_index, rubric_indices=context["rubric_indices"])
                    worker_meta = json.loads(worker_output.read_text(encoding="utf-8")) if worker_output.is_file() else {}
                    result = {
                        "protocol_version": PROTOCOL_VERSION,
                        **{key: metadata[key] for key in ("uid", "task_id", "model_a", "model_b", "turn_index", "prompt_sha256")},
                        "job_fingerprint": job_fingerprint,
                        "worker_runtime": worker_runtime,
                        "worker_cleanup": attempt_cleanups,
                        "status": "success",
                        "verdict": verdict,
                        "usage": ensure_finite_usage(worker_meta.get("usage")),
                        "attempt": attempt + 1,
                    }
                    _write_json(result_path, result)
                    return result
            except subprocess.TimeoutExpired as exc:
                final_error = "worker timed out"
                trace_lines.append(f"attempt={attempt + 1} timeout={timeout}\nstdout:\n{exc.stdout or ''}\nstderr:\n{exc.stderr or ''}")
            except WorkerCancelled as exc:
                final_error = str(exc)
                trace_lines.append(f"attempt={attempt + 1} cancelled\nstdout:\n{exc.stdout}\nstderr:\n{exc.stderr}")
                break
            except (OSError, json.JSONDecodeError, VerdictValidationError) as exc:
                final_error = f"{type(exc).__name__}: {str(exc)[:300]}"
                trace_lines.append(f"attempt={attempt + 1} error={final_error}")
            finally:
                trace_lines.append(f"attempt={attempt + 1} resource_cleanup={json.dumps(cleanup, ensure_ascii=False, sort_keys=True)}")
            if cleanup.get("errors"):
                final_error = f"{final_error or 'judge failed'}; worker resource cleanup failed"
                break
            if stop_event is not None and stop_event.is_set():
                break
            if attempt < max_retries:
                if stop_event is None:
                    time.sleep(min(2**attempt, 10))
                elif stop_event.wait(min(2**attempt, 10)):
                    break
        result = {
            "protocol_version": PROTOCOL_VERSION,
            **{key: metadata[key] for key in ("uid", "task_id", "model_a", "model_b", "turn_index", "prompt_sha256")},
            "job_fingerprint": job_fingerprint,
            "worker_runtime": worker_runtime,
            "worker_cleanup": attempt_cleanups,
            "status": "infrastructure_error",
            "error": final_error or "judge failed",
            "attempt": attempt + 1,
        }
        _write_json(result_path, result)
        return result
    except (WorkspaceError, ValueError, OSError) as exc:
        result = {
            "protocol_version": PROTOCOL_VERSION,
            "uid": job.uid,
            "task_id": job.task_id,
            "model_a": job.model_a,
            "model_b": job.model_b,
            "turn_index": job.turn_index,
            "job_fingerprint": job_fingerprint,
            "status": "infrastructure_error",
            "error": f"{type(exc).__name__}: {str(exc)[:300]}",
        }
        _write_json(result_path, result)
        return result
    finally:
        trace = locals().get("trace_lines")
        if trace:
            (target / "trace.txt").write_text(_redact("\n\n".join(trace), api_key), encoding="utf-8")
        if not keep_workspaces:
            shutil.rmtree(workspace, ignore_errors=True)


def run(
    *,
    jobs: list[PairJob],
    out: Path,
    project_root: Path,
    model: str,
    execute: bool,
    keep_workspaces: bool,
    workers: int,
    timeout: float,
    max_retries: int,
    api_key: str = "",
    base_url: str = "",
    python_executable: str = sys.executable,
    template_path: Path | None = None,
    stop_event: threading.Event | None = None,
) -> dict[str, Any]:
    stop_event = stop_event if stop_event is not None else threading.Event()
    out.mkdir(parents=True, exist_ok=True)
    if not jobs:
        raise RunnerError("no battle-turn jobs matched the requested inputs")
    template_file = template_path or (Path(__file__).resolve().parents[1] / "prompts" / "judge_turn_pair_gandalf_v1.md")
    template_sha256 = hashlib.sha256(template_file.read_bytes()).hexdigest()
    fingerprints = {_job_fingerprint(job) for job in jobs}
    input_fingerprint = hashlib.sha256("\n".join(sorted(fingerprints)).encode("ascii")).hexdigest()
    manifest = {
        "schema_version": "arena.gandalf.run.v1",
        "protocol_version": PROTOCOL_VERSION,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "judge_model": model,
        "execute": execute,
        "prompt_template_sha256": template_sha256,
        "input_fingerprint": input_fingerprint,
        "job_count": len(jobs),
        "workspace_policy": "copy_verified_previous_current_states",
        "aggregation": "deterministic_turn_result_v1",
    }
    manifest_path = out / "run_manifest.json"
    if manifest_path.is_file():
        try:
            existing = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise RunnerError("existing run_manifest.json is invalid; use a new --out") from exc
        identity_keys = ("protocol_version", "judge_model", "prompt_template_sha256", "input_fingerprint")
        if any(existing.get(key) != manifest[key] for key in identity_keys):
            raise RunnerError("output belongs to a different judge, prompt, execution mode, or frozen input; use a new --out")
        if existing.get("execute") is True and not execute:
            raise RunnerError("a live judge output cannot be reopened as dry-run; use a new --out")
        manifest["created_at"] = existing.get("created_at", manifest["created_at"])
    _write_json(manifest_path, manifest)
    results: list[dict[str, Any]] = []
    if workers <= 1:
        for job in jobs:
            if stop_event.is_set():
                break
            try:
                results.append(run_one(job, out=out, project_root=project_root, model=model, execute=execute, keep_workspaces=keep_workspaces, timeout=timeout, max_retries=max_retries, api_key=api_key, base_url=base_url, python_executable=python_executable, template_path=template_path, job_fingerprint=_job_fingerprint(job), stop_event=stop_event))
            except WorkerCancelled:
                if not stop_event.is_set():
                    raise
    else:
        pool = ThreadPoolExecutor(max_workers=min(workers, max(1, len(jobs))))
        try:
            futures = [pool.submit(run_one, job, out=out, project_root=project_root, model=model, execute=execute, keep_workspaces=keep_workspaces, timeout=timeout, max_retries=max_retries, api_key=api_key, base_url=base_url, python_executable=python_executable, template_path=template_path, job_fingerprint=_job_fingerprint(job), stop_event=stop_event) for job in jobs]
            for future in as_completed(futures):
                if stop_event.is_set():
                    break
                try:
                    results.append(future.result())
                except WorkerCancelled:
                    if not stop_event.is_set():
                        raise
        except BaseException:
            stop_event.set()
            raise
        finally:
            pool.shutdown(wait=True, cancel_futures=stop_event.is_set())
    if stop_event.is_set():
        raise RunnerError("judge stopped; per-turn results saved, rerun the same command to resume")
    results.sort(key=lambda row: (row.get("uid", ""), int(row.get("turn_index") or 0)))
    (out / "turn_results.jsonl").write_text("".join(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n" for row in results), encoding="utf-8")
    by_uid: dict[str, list[dict[str, Any]]] = {}
    for row in results:
        by_uid.setdefault(str(row.get("uid")), []).append(row)
    battles: list[dict[str, Any]] = []
    for uid, rows in sorted(by_uid.items()):
        first = rows[0]
        aggregate = aggregate_turn_results(
            [
                {"status": row.get("status"), "turn_index": row.get("turn_index"), "turn_result": (row.get("verdict") or {}).get("turn_result"), "turn_reason": (row.get("verdict") or {}).get("turn_reason", "")}
                for row in rows
            ]
        )
        battles.append({"protocol_version": PROTOCOL_VERSION, "uid": uid, "task_id": first.get("task_id"), "model_a": first.get("model_a"), "model_b": first.get("model_b"), "turn_count": len(rows), **aggregate})
    (out / "battle_results.jsonl").write_text("".join(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n" for row in battles), encoding="utf-8")
    coverage = {
        "jobs": len(jobs),
        "success": sum(row.get("status") == "success" for row in results),
        "prepared": sum(row.get("status") == "prepared" for row in results),
        "infrastructure_error": sum(row.get("status") == "infrastructure_error" for row in results),
        "battles": len(battles),
        "review_required": sum(row.get("review_required") is True for row in battles),
    }
    _write_json(out / "coverage.json", coverage)
    return coverage


def _parse_dirs(values: list[str]) -> dict[str, Path]:
    result: dict[str, Path] = {}
    for value in values:
        if "=" not in value:
            raise RunnerError(f"trajectory dir must be MODEL=PATH: {value}")
        name, path = value.split("=", 1)
        result[name] = Path(path).resolve()
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Per-turn reactive Arena judge using an OpenHands/Gandalf-style workspace")
    parser.add_argument("--pairs", type=Path, help="JSON/JSONL frozen pairs; rows may contain trajectory_a/trajectory_b paths")
    parser.add_argument("--models", help="comma-separated models when --pairs is omitted")
    parser.add_argument("--trajectory-dir", action="append", default=[], metavar="MODEL=PATH")
    parser.add_argument("--tasks", type=Path, required=True, help="tasks_with_rubrics.jsonl")
    parser.add_argument("--project-root", type=Path, default=ROOT)
    parser.add_argument("--task-id", action="append", default=[])
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--model", required=True, help="judge model ID")
    parser.add_argument("--execute", action="store_true", help="run OpenHands; without this only materialize and render prompts")
    parser.add_argument("--allow-draft", action="store_true")
    parser.add_argument("--keep-workspaces", action="store_true")
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--timeout", type=float, default=300, help="worker time limit in seconds, followed by bounded termination/terminal cleanup")
    parser.add_argument("--max-retries", type=int, default=1)
    parser.add_argument("--python", dest="python_executable", default=sys.executable)
    parser.add_argument("--api-key-env", default="ARENA_JUDGE_API_KEY")
    parser.add_argument("--base-url-env", default="ARENA_JUDGE_BASE_URL")
    parser.add_argument("--env-file", type=Path, default=ROOT / "arena" / ".env")
    parser.add_argument("--prompt-template", type=Path)
    args = parser.parse_args(argv)
    received_signal = 0
    try:
        if args.workers < 1 or args.timeout <= 0 or args.max_retries < 0:
            raise RunnerError("workers and timeout must be positive; retries cannot be negative")
        _load_env_file(args.env_file)
        project_root = args.project_root.resolve()
        tasks = load_tasks(args.tasks.resolve())
        dirs = _parse_dirs(args.trajectory_dir)
        jobs = build_jobs(tasks=tasks, project_root=project_root, pairs_path=args.pairs.resolve() if args.pairs else None, models=[item.strip() for item in (args.models or "").split(",") if item.strip()] or None, trajectory_dirs=dirs, task_ids=args.task_id or None, allow_draft=args.allow_draft, task_source_root=args.tasks.resolve().parent)
        api_key = os.environ.get(args.api_key_env, "")
        base_url = os.environ.get(args.base_url_env, "")
        if args.execute and not api_key:
            raise RunnerError(f"missing judge credential env var: {args.api_key_env}")
        stop_event = threading.Event()

        def request_stop(signum: int, _frame: Any) -> None:
            nonlocal received_signal
            if not received_signal:
                print("Stopping Gandalf judge; waiting for active workers and terminal cleanup.", file=sys.stderr)
            received_signal = signum
            stop_event.set()

        previous_handlers = {signum: signal.signal(signum, request_stop) for signum in (signal.SIGINT, signal.SIGTERM)}
        try:
            coverage = run(jobs=jobs, out=args.out.resolve(), project_root=project_root, model=args.model, execute=args.execute, keep_workspaces=args.keep_workspaces, workers=args.workers, timeout=args.timeout, max_retries=args.max_retries, api_key=api_key, base_url=base_url, python_executable=args.python_executable, template_path=args.prompt_template.resolve() if args.prompt_template else None, stop_event=stop_event)
        finally:
            for signum, handler in previous_handlers.items():
                signal.signal(signum, handler)
        print(json.dumps(coverage, ensure_ascii=False))
        return 0 if coverage["infrastructure_error"] == 0 else 1
    except (RunnerError, OSError, WorkspaceError) as exc:
        print(f"Gandalf Arena judge stopped: {type(exc).__name__}: {str(exc)[:500]}", file=sys.stderr)
        return 128 + received_signal if received_signal else 1
