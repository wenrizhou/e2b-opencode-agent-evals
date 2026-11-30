"""Offline subprocess double for run_task_eval.py's CLI and output contract."""

import argparse
import json
import os
import sys
import time
from pathlib import Path


parser = argparse.ArgumentParser()
parser.add_argument("--tasks", required=True)
parser.add_argument("--task-id", required=True)
parser.add_argument("--out", required=True)
parser.add_argument("--turn-wait", required=True, type=int)
parser.add_argument("--force", action="store_true")
args = parser.parse_args()
out = Path(args.out)
out.mkdir(parents=True, exist_ok=True)
model = os.environ["EVAL_LLM_MODEL"]
extra_body = json.loads(os.environ.get("EVAL_LLM_EXTRA_BODY", "{}"))
require_params = os.environ.get("EVAL_LLM_REQUIRE_REQUEST_PARAMS") == "1"


def event(kind):
    row = {"event": kind, "model": model, "task": args.task_id,
           "time": time.monotonic(), "pid": os.getpid(),
           "relay": os.environ.get("E2B_MODEL_RELAY"),
           "extra_body": extra_body, "require_params": require_params,
           "keep": os.environ.get("KEEP_SANDBOX"), "turn_wait": args.turn_wait}
    fd = os.open(os.environ["GEN_TEST_EVENTS"], os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    try:
        os.write(fd, (json.dumps(row) + "\n").encode())
    finally:
        os.close(fd)


event("start")
# The coordinator must never archive or echo unfiltered subprocess output.
print(os.environ["EVAL_LLM_API_KEY"], flush=True)
print(os.environ["EVAL_LLM_API_KEY"], file=sys.stderr, flush=True)
time.sleep(float(os.environ.get("GEN_TEST_DELAY", "0.15")))
status = "failed" if model.endswith(("fail", "infra")) else "completed"
if model.endswith("redaction"):
    status = "redaction_failed"
artifact = out / "result.txt"
artifact.write_text("artifact from " + model)
record = {
    "schema_version": "sandbox_trajectory.v1",
    "run_status": status,
    "captured_at": "2026-09-20T12:00:00+00:00",
    "task": {"task_id": args.task_id},
    "model": {"model_id": "wrong-model" if model.endswith("/mismatch") else model,
              "extra_body": {} if model.endswith("param-mismatch") else extra_body},
    "sandbox": {"image": os.environ["EVAL_IMAGE"], "opencode_version": "1.18.16"},
    "model_transport": {"type": "e2b_control_relay" if os.environ.get("E2B_MODEL_RELAY") == "1" else "direct"},
    "turn_logs": [{"idx": 1, "assistant_text": ["done"], "tools": []}],
    "artifacts": {"result.txt": str(artifact)},
    "redaction": {"applied": True, "fail_closed": True},
}
if os.environ.get("EVAL_TOOL_ADAPTER_PROFILE"):
    record["model_transport"]["request_audit"] = {
        "tool_adapter": {"profile": os.environ["EVAL_TOOL_ADAPTER_PROFILE"], "version": 1,
                         "resampling": False, "format_prompt": False}}
if require_params:
    request = {"method": "POST", "parameter_match": True, "forwarded": True}
    if model.endswith("audit-mismatch"):
        request["parameter_match"] = False
    record["model_transport"].setdefault("request_audit", {}).update({
        "strict": True, "expected_extra_body": extra_body, "requests": [request],
        "checked_requests": 1, "forwarded_requests": 1, "rejected_requests": 0,
    })
if status == "failed":
    record["error"] = {"type": "TurnTimeoutError"}
if model.endswith("infra"):
    record["stage"] = "create_sandbox"
    record["model_transport"] = {"type": "direct"}
    record["error"] = {"type": "RuntimeError"}
suffix = "failure" if status == "failed" else "trajectory"
path = out / (args.task_id + "__20260920_120000__retry1." + suffix + ".json")
path.write_text(json.dumps(record))
summary = [{"task_id": args.task_id, "ok": status != "failed", "attempts": 2}]
summary[0]["failure_path" if status == "failed" else "path"] = str(path)
(out / "batch_summary_20260920_120000.json").write_text(json.dumps(summary))
event("end")
sys.exit(1 if status == "failed" else 0)
