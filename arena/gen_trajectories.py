#!/usr/bin/env python3
"""Schedule isolated run_task_eval.py processes for an Arena model/task matrix.

Dry runs use only the standard library. Live runs use the existing e2b-eval
environment, runner, timeout retry policy, redaction, and network smoke test.
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import hashlib
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from collections import Counter, deque
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit


ROOT = Path(__file__).resolve().parent.parent
ARENA = ROOT / "arena"
SANDBOX = ROOT / "sandbox-image"
sys.path.insert(0, str(SANDBOX))
from opencode_runtime_config import normalize_extra_body
from lfm_tool_adapter import normalize_profile

RUNNER = SANDBOX / "run_task_eval.py"
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]*\Z")
IMAGE_DIGEST = re.compile(r".+@sha256:[a-fA-F0-9]{64}\Z")
TERMINAL = {"completed", "failed", "redaction_failed", "invalid_output", "runner_error"}
DEFAULT_TURN_WAIT_SECONDS = 300
DEFAULT_RETRY_TURN_WAIT_SECONDS = 600
# This coordinator predates explicit endpoint redeployment. Its runner, runtime
# configuration and all other experiment fingerprints must still match exactly.
REDEPLOY_COMPATIBLE_GENERATORS = {"263b4aeadeef23e14ed56f807daa07d764b4c6bda63b5a5e592ea86bfa2b1453"}


@dataclass
class Plan:
    models: list[dict[str, Any]]
    tasks: list[dict[str, Any]]
    tasks_path: Path
    out: Path
    python: str
    concurrency: int
    per_model_concurrency: int
    turn_wait: int
    retry_turn_wait: int
    retry_failed: bool
    dry_run: bool
    connection_mode: str = "relay"
    smoke_level: str = "env"
    require_model_request_params: bool = False
    redeploy_from: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        # Model admission also constructs plans directly rather than using the CLI.
        self.models = [dict(model, extra_body=normalize_extra_body(
            {} if model.get("extra_body") is None else model["extra_body"])) for model in self.models]
        for model in self.models:
            profile = normalize_profile(model.get("tool_adapter_profile"), model.get("gateway_model_id"))
            if profile:
                if self.connection_mode != "relay":
                    raise ValueError("LFM tool adapter requires relay connection mode")
                model["tool_adapter_profile"] = profile
        if self.require_model_request_params:
            if self.connection_mode != "relay":
                raise ValueError("require-model-request-params requires relay connection mode")
            if any(not model["extra_body"] for model in self.models):
                raise ValueError("require-model-request-params requires nonempty extra_body for every selected model")
        if set(self.redeploy_from) - {model["name"] for model in self.models}:
            raise ValueError("redeploy-from must identify a selected model")
        for endpoint in self.redeploy_from.values():
            validate_endpoint(endpoint)


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def atomic_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                     delete=False) as stream:
        tmp = Path(stream.name)
        try:
            json.dump(value, stream, ensure_ascii=True, indent=2, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=ARENA / "config.json")
    parser.add_argument("--models-file", type=Path, default=ARENA / "models.agent4.json")
    parser.add_argument("--models", help="Comma-separated Arena names; default: all configured entries")
    parser.add_argument("--gateway-model", action="append", default=[], metavar="NAME=ID")
    parser.add_argument("--tasks", type=Path)
    parser.add_argument("--task-id", action="append", default=[])
    parser.add_argument("--limit", type=int, default=0, help="Task limit per model (0: all)")
    parser.add_argument("--offset", type=int, default=0)
    parser.add_argument("--out", type=Path, default=ARENA / "out" / "trajectories")
    parser.add_argument("--python", help="Interpreter with e2b and python-dotenv installed")
    parser.add_argument("--concurrency", type=int, default=1, help="Maximum simultaneous task sandboxes")
    parser.add_argument("--per-model-concurrency", type=int, default=1)
    parser.add_argument("--turn-wait", type=int, default=DEFAULT_TURN_WAIT_SECONDS,
                        help="Initial per-turn timeout (default: 300 seconds)")
    parser.add_argument(
        "--retry-turn-wait",
        type=int,
        default=int(os.getenv("OPENCODE_RETRY_TURN_WAIT", str(DEFAULT_RETRY_TURN_WAIT_SECONDS))),
        help="Per-turn timeout for the one whole-task timeout retry (default: 600 seconds)",
    )
    parser.add_argument("--connection-mode", choices=("relay", "direct"), default="relay")
    parser.add_argument("--smoke-level", choices=("env", "full"), default="env")
    parser.add_argument("--require-model-request-params", action="store_true",
                        help="Relay rejects inference requests that omit the configured model parameters")
    parser.add_argument("--retry-failed", action="store_true", help="Explicitly rerun previously failed tasks")
    parser.add_argument("--env-file", action="append", default=[], type=Path)
    parser.add_argument("--redeploy-from", action="append", default=[], metavar="NAME=OLD_BASE_URL",
                        help="Record an endpoint-only redeployment and resume in the existing output directory")
    parser.add_argument("--dry-run", action="store_true", help="Print the plan without credentials, SDK imports, or writes")
    return parser.parse_args(argv)


def build_plan(args: argparse.Namespace) -> Plan:
    cfg = read_json(args.config)
    local = args.config.with_name("config.local.json")
    if local.is_file():
        for key, value in read_json(local).items():
            if isinstance(value, dict) and isinstance(cfg.get(key), dict):
                cfg[key].update(value)
            else:
                cfg[key] = value
    if min(args.concurrency, args.per_model_concurrency, args.turn_wait, args.retry_turn_wait) < 1:
        raise ValueError("concurrency, turn-wait and retry-turn-wait must be positive")
    if min(args.limit, args.offset) < 0:
        raise ValueError("limit and offset must be nonnegative")
    if args.require_model_request_params and args.connection_mode != "relay":
        raise ValueError("require-model-request-params requires relay connection mode")
    source_models = read_json(args.models_file).get("models", [])
    models: dict[str, dict[str, Any]] = {}
    for entry in source_models:
        name = entry.get("name")
        if not isinstance(name, str) or not NAME.fullmatch(name) or name in models:
            raise ValueError("models must have unique, filesystem-safe names")
        models[name] = dict(entry)
    selected = [name.strip() for name in args.models.split(",")] if args.models else list(models)
    if not selected or len(set(selected)) != len(selected) or any(name not in models for name in selected):
        raise ValueError("select at least one known, unique model name")
    overridden: set[str] = set()
    for override in args.gateway_model:
        name, separator, model_id = override.partition("=")
        if not separator or name not in selected or not model_id.strip() or name in overridden:
            raise ValueError("gateway overrides must be unique NAME=ID entries for selected models")
        models[name]["gateway_model_id"] = model_id.strip()
        overridden.add(name)
    chosen = []
    for name in selected:
        model = models[name]
        extra_body = normalize_extra_body({} if model.get("extra_body") is None else model["extra_body"])
        if args.require_model_request_params and not extra_body:
            raise ValueError("require-model-request-params requires nonempty extra_body for every selected model")
        if model.get("admission") == "unavailable":
            raise ValueError("selected model is marked unavailable")
        model_id = model.get("gateway_model_id")
        if model_id is not None and (not isinstance(model_id, str) or not model_id.strip()):
            raise ValueError("gateway_model_id must be a nonempty string or null")
        chosen.append(dict({key: model.get(key) for key in
                            ("name", "source_model", "gateway_model_id", "thinking", "tool_adapter_profile")},
                           extra_body=extra_body))
    redeploy_from = {}
    for value in args.redeploy_from:
        name, separator, endpoint = value.partition("=")
        if not separator or name not in selected or name in redeploy_from:
            raise ValueError("redeploy-from must be unique NAME=OLD_BASE_URL entries for selected models")
        validate_endpoint(endpoint)
        redeploy_from[name] = endpoint
    tasks_path = (args.tasks or ROOT / cfg["dataset"]["tasks"]).resolve()
    text = tasks_path.read_text(encoding="utf-8")
    tasks = ([json.loads(line) for line in text.splitlines() if line.strip()]
             if tasks_path.suffix.lower() == ".jsonl" else json.loads(text))
    if isinstance(tasks, dict):
        tasks = [tasks]
    seen: set[str] = set()
    for task in tasks:
        task_id = task.get("task_id")
        if not isinstance(task_id, str) or not NAME.fullmatch(task_id) or task_id in seen:
            raise ValueError("tasks must have unique, filesystem-safe task_id values")
        if task.get("schema_version") not in (None, "sandbox_task.v1") or not task.get("turns"):
            raise ValueError("expected sandbox_task.v1 tasks with turns")
        seen.add(task_id)
    if set(args.task_id) - seen:
        raise ValueError("unknown task-id")
    tasks = [task for task in tasks if not args.task_id or task["task_id"] in args.task_id]
    tasks = tasks[args.offset:]
    if args.limit:
        tasks = tasks[:args.limit]
    if not tasks:
        raise ValueError("no tasks selected")
    return Plan(chosen, tasks, tasks_path, args.out.resolve(),
                args.python or cfg["env"]["eval_python"], args.concurrency,
                args.per_model_concurrency, args.turn_wait, args.retry_turn_wait,
                args.retry_failed, args.dry_run,
                args.connection_mode, args.smoke_level, args.require_model_request_params, redeploy_from)


def load_environment(extra_files: list[Path]) -> dict[str, str]:
    # Match the runner's dotenv parser; never publish the environment or credentials.
    from dotenv import dotenv_values

    env = dict(os.environ)
    for path in [*extra_files, ARENA / ".env", SANDBOX / ".env", ROOT / ".env"]:
        if path.is_file():
            for name, value in dotenv_values(path).items():
                if value:
                    env.setdefault(name, value)
    return env


def validate_endpoint(endpoint: str) -> None:
    url = urlsplit(endpoint)
    if (url.scheme not in ("http", "https") or not url.hostname or url.username or url.password
            or url.query or url.fragment or any(char.isspace() for char in endpoint)):
        raise ValueError("model endpoint must be an HTTP(S) URL without credentials or query parameters")


def runtime_environment(plan: Plan, env: dict[str, str]) -> dict[str, str]:
    if any(not model["gateway_model_id"] for model in plan.models):
        raise ValueError("fill gateway_model_id for every selected model before running")
    missing = [key for key in ("EVAL_LLM_BASE_URL", "EVAL_LLM_API_KEY", "E2B_API_KEY", "EVAL_IMAGE")
               if not env.get(key)]
    if missing:
        raise ValueError("missing environment variables: " + ", ".join(missing))
    if not IMAGE_DIGEST.fullmatch(env["EVAL_IMAGE"]):
        raise ValueError("EVAL_IMAGE must be pinned as registry/image@sha256:<digest>")
    validate_endpoint(env["EVAL_LLM_BASE_URL"])
    child = dict(env, E2B_MODEL_RELAY="1" if plan.connection_mode == "relay" else "0",
                 KEEP_SANDBOX="0", E2B_VALIDATE_API_KEY="false",
                 OPENCODE_DISABLE_MODELS_FETCH="1", PYTHONUNBUFFERED="1",
                 OPENCODE_RETRY_TURN_WAIT=str(plan.retry_turn_wait),
                 EVAL_LLM_REQUIRE_REQUEST_PARAMS="1" if plan.require_model_request_params else "0",
                 EVAL_LLM_EXTRA_BODY="{}", EVAL_TOOL_ADAPTER_PROFILE="")
    return child


def model_environment(plan: Plan, env: dict[str, str], model: dict[str, Any]) -> dict[str, str]:
    # Always override both fields, including an unset model's empty parameters.
    return dict(env, EVAL_LLM_MODEL=model["gateway_model_id"],
                EVAL_TOOL_ADAPTER_PROFILE=model.get("tool_adapter_profile") or "",
                EVAL_LLM_EXTRA_BODY=json.dumps(model["extra_body"], sort_keys=True, separators=(",", ":")),
                EVAL_LLM_REQUIRE_REQUEST_PARAMS="1" if plan.require_model_request_params else "0")


def experiment_manifest(plan: Plan, env: dict[str, str]) -> dict[str, Any]:
    assets = {}
    text = plan.tasks_path.read_text(encoding="utf-8")
    tasks = ([json.loads(line) for line in text.splitlines() if line.strip()]
             if plan.tasks_path.suffix.lower() == ".jsonl" else json.loads(text))
    if isinstance(tasks, dict):
        tasks = [tasks]
    for task in tasks:
        for item in task.get("workspace_files", []):
            raw = item.get("source_path")
            if not isinstance(raw, str) or Path(raw).is_absolute():
                raise ValueError("workspace source_path must be relative to the task file")
            source = (plan.tasks_path.parent / raw).resolve()
            if not source.is_relative_to(plan.tasks_path.parent):
                raise ValueError("workspace source_path escapes the task directory")
            actual = file_sha256(source)
            if item.get("sha256") and item["sha256"] != actual:
                raise ValueError("workspace attachment checksum mismatch")
            assets[raw] = actual
    code_paths = [Path(__file__).resolve(), RUNNER, SANDBOX / "opencode.json", SANDBOX / "opencode_runtime_config.py",
                  SANDBOX / "create_eval_sandbox.py", SANDBOX / "e2b_model_relay.py",
                  SANDBOX / "sandbox_model_relay_server.py", SANDBOX / "credential_redaction.py",
                  SANDBOX / "lfm_tool_adapter.py"]
    # Only non-secret settings that affect execution belong in the manifest.
    settings = {key: env.get(key) for key in (
        "EVAL_IMAGE", "E2B_TEMPLATE", "AGS_TEMPLATE", "E2B_DOMAIN", "E2B_DEDICATED_LINE",
        "ALLOW_INTERNET", "REQUIRE_NETWORK_ISOLATION", "E2B_MODEL_RELAY",
        "E2B_MODEL_RELAY_UPSTREAM_TIMEOUT", "E2B_MODEL_RELAY_POLL_INTERVAL", "E2B_MODEL_RELAY_PORT",
        "EVAL_OPENCODE_SERVE", "EVAL_OPENCODE_MODEL",
        "EVAL_LLM_REQUIRE_REQUEST_PARAMS",
    )}
    return {"schema_version": "arena_generation.v1", "tasks_sha256": file_sha256(plan.tasks_path),
            "attachments_sha256": assets, "code_sha256": {p.name: file_sha256(p) for p in code_paths},
            "runtime": settings, "turn_wait": plan.turn_wait,
            "retry_turn_wait": plan.retry_turn_wait, "python": plan.python,
            "retry_policy": "existing run_task_with_timeout_retry; no batch-level automatic retry"}


@contextlib.contextmanager
def output_lock(out: Path):
    out.mkdir(parents=True, exist_ok=True)
    with (out / ".generation.lock").open("a") as stream:
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError("another generator already owns this output directory") from exc
        yield stream.fileno()


def ensure_manifest(path: Path, expected: dict[str, Any]) -> None:
    if path.exists():
        if read_json(path) != expected:
            raise ValueError("generation manifest/configuration changed; use a new --out directory")
    else:
        atomic_json(path, expected)


def prepare_manifests(plan: Plan, env: dict[str, str], expected: dict[str, Any]) -> None:
    """Validate frozen conditions and append endpoint history under the output lock.

    Original manifests remain unchanged. A redeployment never permits a model,
    thinking parameter, runner, image, task or other runtime change.
    """
    state = plan.out / ".generation"
    frozen_path = state / "manifest.json"
    if plan.redeploy_from and not frozen_path.exists():
        raise ValueError("redeploy-from requires an existing generation manifest")
    compatibility = None
    if frozen_path.exists():
        frozen = read_json(frozen_path)
        if frozen != expected:
            old_code = frozen.get("code_sha256", {})
            old_hash = old_code.get("gen_trajectories.py")
            new_hash = expected["code_sha256"]["gen_trajectories.py"]
            compatible = dict(frozen, code_sha256=dict(old_code, **{"gen_trajectories.py": new_hash}))
            record = {"schema_version": "arena_generator_compatibility.v1",
                      "frozen_manifest_sha256": file_sha256(frozen_path),
                      "previous_generator_sha256": old_hash, "generator_sha256": new_hash}
            path = state / "coordinator_versions" / (new_hash + ".json")
            registered = path.exists() and read_json(path) == record
            if (old_hash not in REDEPLOY_COMPATIBLE_GENERATORS or compatible != expected
                    or not (plan.redeploy_from or registered)):
                raise ValueError("generation manifest/configuration changed; use a new --out directory")
            compatibility = (path, record)

    registrations = []
    changes = []
    for model in plan.models:
        path = plan.out / model["name"] / "generation_manifest.json"
        desired = dict(model, upstream_base_url=env["EVAL_LLM_BASE_URL"])
        if not path.exists():
            if model["name"] in plan.redeploy_from:
                raise ValueError("redeploy-from requires an existing model manifest")
            if any(path.parent.glob("*.json")):
                raise ValueError("unmanaged model output exists; use a new --out directory")
            registrations.append((path, desired))
            continue
        original = read_json(path)
        if dict(original, upstream_base_url=desired["upstream_base_url"]) != desired:
            raise ValueError("model manifest/configuration changed; use a new --out directory")
        active = original["upstream_base_url"]
        last = None
        history = state / "redeployments" / model["name"]
        for event_path in sorted(history.glob("*.json")):
            event = read_json(event_path)
            if (event.get("schema_version") != "arena_endpoint_redeployment.v1"
                    or event.get("model") != model["name"]
                    or event.get("model_manifest_sha256") != file_sha256(path)
                    or event.get("previous_base_url") != active):
                raise ValueError("model redeployment history is inconsistent")
            validate_endpoint(event["upstream_base_url"])
            active = event["upstream_base_url"]
            last = event
        previous = plan.redeploy_from.get(model["name"])
        if active != desired["upstream_base_url"]:
            if previous != active:
                raise ValueError("model endpoint changed; use --redeploy-from NAME=OLD_BASE_URL to record redeployment")
            changes.append((history / (str(time.time_ns()) + "_" + uuid.uuid4().hex + ".json"), {
                "schema_version": "arena_endpoint_redeployment.v1", "model": model["name"],
                "model_manifest_sha256": file_sha256(path),
                "previous_base_url": active, "upstream_base_url": desired["upstream_base_url"],
                "recorded_at": datetime.now(timezone.utc).isoformat(),
                "generator_sha256": expected["code_sha256"]["gen_trajectories.py"],
            }))
        elif previous is not None and previous != active and not (
                last and last["previous_base_url"] == previous):
            raise ValueError("redeploy-from does not match the registered endpoint history")

    # Every selected model and frozen condition has passed before any writes.
    if not frozen_path.exists():
        atomic_json(frozen_path, expected)
    if compatibility is not None:
        ensure_manifest(*compatibility)
    for path, value in registrations:
        ensure_manifest(path, value)
    for path, value in changes:
        atomic_json(path, value)


def run_process(command: list[str], env: dict[str, str], stop: threading.Event,
                *, stdout: Any = subprocess.DEVNULL, cwd: Path = ROOT,
                lock_fd: int | None = None) -> int:
    with subprocess.Popen(command, env=env, cwd=cwd, stdout=stdout, stderr=subprocess.DEVNULL,
                          start_new_session=True, pass_fds=(() if lock_fd is None else (lock_fd,))) as process:
        signalled = False
        while True:
            try:
                return process.wait(timeout=0.2)
            except subprocess.TimeoutExpired:
                if stop.is_set() and not signalled:
                    # SIGINT lets the existing runner execute its sandbox/relay finally block.
                    process.send_signal(signal.SIGINT)
                    signalled = True


def run_preflight(plan: Plan, env: dict[str, str], stop: threading.Event, log: Path,
                  lock_fd: int) -> str:
    code = """import contextlib, io
import run_task_eval as runner
import create_eval_sandbox as smoke
buffer = io.StringIO()
status = 1
try:
    with contextlib.redirect_stdout(buffer), contextlib.redirect_stderr(buffer):
        status = smoke.main()
finally:
    print(runner.redact_text(buffer.getvalue()))
raise SystemExit(status)
"""
    with log.open("w", encoding="utf-8") as stream:
        models = plan.models if plan.smoke_level == "full" else plan.models[:1]
        for model in models:
            if stop.is_set():
                break
            preflight_env = dict(model_environment(plan, env, model), SMOKE_LEVEL=plan.smoke_level)
            stream.write("Preflight model: " + model["name"] + "\n")
            stream.flush()
            code_value = run_process([plan.python, "-c", code], preflight_env, stop,
                                     stdout=stream, cwd=SANDBOX, lock_fd=lock_fd)
            if code_value != 0 and not stop.is_set():
                raise RuntimeError("network/environment prerequisite failed; inspect the preflight log")
    return log.read_text(encoding="utf-8")


def valid_request_audit(record: dict[str, Any], model: dict[str, Any]) -> bool:
    audit = (record.get("model_transport") or {}).get("request_audit")
    if (not isinstance(audit, dict) or audit.get("strict") is not True
            or normalize_extra_body(audit.get("expected_extra_body")) != model["extra_body"]
            or type(audit.get("rejected_requests")) is not int or audit["rejected_requests"] != 0
            or type(audit.get("checked_requests")) is not int or audit["checked_requests"] < 0
            or type(audit.get("forwarded_requests")) is not int or audit["forwarded_requests"] < 0
            or not isinstance(audit.get("requests"), list)):
        return False
    requests = audit["requests"]
    if any(not isinstance(item, dict) for item in requests):
        return False
    posts = [item for item in requests if item.get("method") == "POST"]
    if (audit["checked_requests"] != len(posts)
            or audit["forwarded_requests"] != sum(item.get("forwarded") is True for item in posts)):
        return False
    if any(item.get("parameter_match") is not True or item.get("forwarded") is not True for item in posts):
        return False
    return record.get("run_status") != "completed" or audit["checked_requests"] > 0


def inspect_attempt(plan: Plan, model: dict[str, Any], task_id: str,
                    attempt: Path, returncode: int) -> dict[str, Any]:
    result = {"model": model["name"], "task_id": task_id, "status": "runner_error",
              "returncode": returncode, "skipped": False, "attempt": str(attempt.relative_to(plan.out))}
    summaries = list(attempt.glob("batch_summary_*.json"))
    if len(summaries) != 1:
        return result
    try:
        entries = read_json(summaries[0])
        if len(entries) != 1 or entries[0].get("task_id") != task_id:
            return result
        entry = entries[0]
        source = Path(entry.get("path") or entry.get("failure_path") or entry.get("failure_json") or "").resolve()
        if not source.is_relative_to(attempt) or not source.is_file():
            return result
        record = read_json(source)
        status = record.get("run_status")
        if status == "redaction_failed":
            result["status"] = status
            return result
        # Before relay startup, the native failure record still says "direct";
        # no model request has been made at these stages.
        pre_relay_failure = status == "failed" and record.get("stage") in {
            "load_llm_config", "create_sandbox", "start_model_relay",
        }
        if (status not in ("completed", "failed")
                or (record.get("task") or {}).get("task_id") != task_id
                or (record.get("model") or {}).get("model_id") != model["gateway_model_id"]
                or normalize_extra_body((record.get("model") or {}).get("extra_body", {})) != model["extra_body"]
                or (model.get("tool_adapter_profile") and not pre_relay_failure and (
                    ((record.get("model_transport") or {}).get("request_audit") or {}).get("tool_adapter", {})
                    != {"profile": model["tool_adapter_profile"], "version": 1,
                        "resampling": False, "format_prompt": False}))
                or (record.get("sandbox") or {}).get("image") != os_image(plan)
                or ((record.get("model_transport") or {}).get("type") != (
                    "e2b_control_relay" if plan.connection_mode == "relay" else "direct")
                    and not pre_relay_failure)
                or not (record.get("redaction") or {}).get("applied")
                or (plan.require_model_request_params and not pre_relay_failure
                    and not valid_request_audit(record, model))
                or (status == "completed" and (returncode != 0 or not record.get("turn_logs")))):
            result["status"] = "invalid_output"
            return result
        result.update(status=status, source=str(source.relative_to(plan.out)),
                      sha256=file_sha256(source), runner_attempts=entry.get("attempts"))
        return result
    except (OSError, ValueError, TypeError, AttributeError):
        result["status"] = "invalid_output"
        return result


def os_image(plan: Plan) -> str:
    return read_json(plan.out / ".generation" / "manifest.json")["runtime"]["EVAL_IMAGE"]


def publish_result(plan: Plan, result: dict[str, Any], result_path: Path) -> None:
    if result.get("source") and not result.get("path"):
        stamp = datetime.now(timezone.utc)
        suffix = "trajectory" if result["status"] == "completed" else "failure"
        while True:
            name = result["task_id"] + "__" + stamp.strftime("%Y%m%d_%H%M%S")
            candidate = plan.out / result["model"] / (name + "." + suffix + ".json")
            if not candidate.exists():
                break
            stamp += timedelta(seconds=1)
        result["path"] = str(candidate.relative_to(plan.out))
    # Commit the source checksum and destination before publishing. Resume can
    # finish an interrupted publication without generating another paid trajectory.
    atomic_json(result_path, result)
    verify_publication(plan, result)


def verify_publication(plan: Plan, result: dict[str, Any]) -> None:
    if not result.get("path"):
        return
    source = (plan.out / result["source"]).resolve()
    destination = (plan.out / result["path"]).resolve()
    if (not source.is_relative_to(plan.out / ".generation" / "attempts")
            or destination.parent != plan.out / result["model"]):
        raise ValueError("invalid archived result path")
    if file_sha256(source) != result["sha256"]:
        raise ValueError("archived source checksum changed")
    if destination.exists():
        if file_sha256(destination) != result["sha256"]:
            raise ValueError("published result checksum changed")
    else:
        # Preserve the runner's contents, including its original artifact paths.
        with tempfile.NamedTemporaryFile(dir=destination.parent, delete=False) as stream:
            tmp = Path(stream.name)
            try:
                stream.write(source.read_bytes())
                stream.flush()
                os.fsync(stream.fileno())
                os.replace(tmp, destination)
            finally:
                tmp.unlink(missing_ok=True)


def latest_result(plan: Plan, model: dict[str, Any], task_id: str) -> dict[str, Any] | None:
    directory = plan.out / ".generation" / "attempts" / model["name"] / task_id
    attempts = sorted(directory.glob("*/request.json"), key=lambda p: read_json(p)["started_ns"])
    latest = None
    for request in attempts:
        path = request.parent / "result.json"
        if path.exists():
            result = read_json(path)
            verify_publication(plan, result)
        else:
            # A completed child may outlive an interrupted coordinator.
            result = inspect_attempt(plan, model, task_id, request.parent, 0)
            if result["status"] != "runner_error":
                publish_result(plan, result, path)
        latest = result
    return latest


def run_job(plan: Plan, model: dict[str, Any], task: dict[str, Any],
            env: dict[str, str], stop: threading.Event, lock_fd: int) -> dict[str, Any]:
    task_id = task["task_id"]
    attempt = plan.out / ".generation" / "attempts" / model["name"] / task_id / uuid.uuid4().hex
    attempt.mkdir(parents=True)
    atomic_json(attempt / "request.json", {"model": model["name"], "task_id": task_id,
                                          "extra_body": model["extra_body"],
                                          "tool_adapter_profile": model.get("tool_adapter_profile") or "",
                                          "upstream_base_url": env["EVAL_LLM_BASE_URL"],
                                          "turn_wait": plan.turn_wait,
                                          "retry_turn_wait": plan.retry_turn_wait,
                                          "require_model_request_params": plan.require_model_request_params,
                                          "started_ns": time.time_ns()})
    child_env = model_environment(plan, env, model)
    command = [plan.python, str(RUNNER), "--tasks", str(plan.tasks_path), "--task-id", task_id,
               "--out", str(attempt), "--turn-wait", str(plan.turn_wait), "--force"]
    try:
        code = run_process(command, child_env, stop, lock_fd=lock_fd)
        result = inspect_attempt(plan, model, task_id, attempt, code)
    except OSError:
        result = {"model": model["name"], "task_id": task_id, "status": "runner_error", "skipped": False}
    if stop.is_set() and result["status"] not in ("completed", "failed", "redaction_failed"):
        result["status"] = "interrupted"
    publish_result(plan, result, attempt / "result.json")
    return result


def execute(plan: Plan, environment: dict[str, str], *,
            stop: threading.Event | None = None) -> list[dict[str, Any]]:
    stop = stop if stop is not None else threading.Event()
    env = runtime_environment(plan, environment)
    manifest = experiment_manifest(plan, env)
    with output_lock(plan.out) as lock_fd:
        state = plan.out / ".generation"
        prepare_manifests(plan, env, manifest)
        results = []
        queues = {model["name"]: deque() for model in plan.models}
        for task in plan.tasks:
            for model in plan.models:
                old = latest_result(plan, model, task["task_id"])
                if old and old["status"] in TERMINAL and (old["status"] == "completed" or not plan.retry_failed):
                    results.append(dict(old, skipped=True))
                else:
                    queues[model["name"]].append(task)
        if any(queues.values()) and not stop.is_set():
            log = state / ("preflight_" + uuid.uuid4().hex + ".log")
            report = run_preflight(plan, env, stop, log, lock_fd)
            log.write_text(report, encoding="utf-8")
            print("Network/environment preflight report: " + str(log), flush=True)
        active = Counter()
        with ThreadPoolExecutor(max_workers=plan.concurrency) as pool:
            pending = {}
            while pending or (any(queues.values()) and not stop.is_set()):
                for model in plan.models:
                    name = model["name"]
                    while (not stop.is_set() and queues[name] and len(pending) < plan.concurrency
                           and active[name] < plan.per_model_concurrency):
                        task = queues[name].popleft()
                        pending[pool.submit(run_job, plan, model, task, env, stop, lock_fd)] = name
                        active[name] += 1
                if not pending:
                    break
                finished, _ = wait(pending, timeout=0.2, return_when=FIRST_COMPLETED)
                for future in finished:
                    name = pending.pop(future)
                    active[name] -= 1
                    try:
                        row = future.result()
                    except BaseException:
                        stop.set()
                        raise
                    results.append(row)
                    print(f"[{row['status']}] {row['model']} / {row['task_id']}", flush=True)
        for name, queue in queues.items():
            results.extend({"model": name, "task_id": task["task_id"], "status": "pending", "skipped": False}
                           for task in queue)
        results.sort(key=lambda row: (row["model"], row["task_id"]))
        summary = state / ("batch_" + uuid.uuid4().hex + ".json")
        atomic_json(summary, {"results": results, "counts": dict(Counter(r["status"] for r in results)),
                              "concurrency": plan.concurrency, "per_model_concurrency": plan.per_model_concurrency,
                              "retry_failed": plan.retry_failed})
        print("Batch summary: " + str(summary), flush=True)
        return results


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        plan = build_plan(args)
        total = len(plan.models) * len(plan.tasks)
        print(f"Plan: {len(plan.models)} models x {len(plan.tasks)} tasks = {total} jobs")
        print(f"Concurrency: total={plan.concurrency}, per-model={plan.per_model_concurrency}; connection={plan.connection_mode}")
        for model in plan.models:
            print(f"  {model['name']}: gateway {'configured' if model['gateway_model_id'] else 'NOT CONFIGURED'}")
        print("Output: " + str(plan.out))
        if args.dry_run:
            print("Dry run: no credentials loaded, no output written, no sandbox created.")
            return 0
        stop = threading.Event()
        def interrupt(signum, frame):
            stop.set()
        old_handlers = {sig: signal.signal(sig, interrupt) for sig in (signal.SIGINT, signal.SIGTERM)}
        try:
            rows = execute(plan, load_environment(args.env_file), stop=stop)
        finally:
            for sig, handler in old_handlers.items():
                signal.signal(sig, handler)
        if stop.is_set():
            return 130
        return 0 if all(row["status"] == "completed" for row in rows) else 1
    except (ValueError, OSError, RuntimeError, ImportError) as exc:
        # Config/SDK exceptions can contain endpoint credentials. Values are never
        # printed here; our validation messages contain only field names/reasons.
        if isinstance(exc, (ValueError, RuntimeError)) and type(exc) in (ValueError, RuntimeError):
            print("Generation stopped: " + str(exc), file=sys.stderr)
        else:
            print("Generation stopped: " + type(exc).__name__ + "; check configuration and interpreter", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
