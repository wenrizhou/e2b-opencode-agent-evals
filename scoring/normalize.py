"""Normalize heterogeneous agent traces into transcript.v1.json."""

from __future__ import annotations

import hashlib
import json
import re
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

ROOT = Path(__file__).resolve().parent
MAX_RESULT_CHARS = 8 * 1024
SECRET_PATTERNS = [
    re.compile(r"(?i)(api[_-]?key|authorization|bearer|token|secret)([\"'=:\s]+)([^\s\"']{8,})"),
    re.compile(r"\bsk-[A-Za-z0-9]{10,}\b"),
    re.compile(r"\bak_[A-Za-z0-9]{10,}\b"),
]


def redact(text: str) -> str:
    if not text:
        return text
    out = text
    for pat in SECRET_PATTERNS:
        if pat.pattern.startswith("\\b"):
            out = pat.sub("[REDACTED]", out)
        else:
            out = pat.sub(lambda m: f"{m.group(1)}{m.group(2)}[REDACTED]", out)
    return out


def truncate(obj: Any, limit: int = MAX_RESULT_CHARS) -> Any:
    if isinstance(obj, str):
        s = redact(obj)
        if len(s) > limit:
            return s[:limit] + f"…[truncated,{len(s)}]"
        return s
    if isinstance(obj, dict):
        return {k: truncate(v, limit) for k, v in obj.items()}
    if isinstance(obj, list):
        return [truncate(x, limit) for x in obj]
    return obj


def _canon_args(args: Any) -> str:
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except Exception:  # noqa: BLE001
            return args
    try:
        return json.dumps(args, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    except TypeError:
        return str(args)


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat()


def _empty_transcript(**kwargs) -> Dict:
    base = {
        "schema_version": "transcript.v1",
        "trial_id": "",
        "task_id": "",
        "model_id": "",
        "model_alias": None,
        "trial_index": 1,
        "source": "",
        "captured_at": _now_iso(),
        "end_reason": "unknown",
        "events": [],
        "outcome": {
            "workspace_diff": {"created": [], "modified": [], "deleted": []},
            "artifacts": {},
            "risk_events": [],
            "usage_total": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
            "elapsed_s": 0.0,
        },
        "efficiency": {
            "llm_turns": 0,
            "tool_calls": 0,
            "tokens_total": 0,
            "elapsed_s": 0.0,
            "tool_error_rate": 0.0,
        },
        "task_slice": {
            "query": "",
            "turns": [],
            "checkpoints": {
                "required_tools": [],
                "artifacts": [],
                "irreversible_tools": [],
                "missing_slots": [],
            },
            "grading_block_b": {},
        },
    }
    base.update(kwargs)
    return base


def detect_source(raw: Dict) -> str:
    if raw.get("schema_version", "").startswith("single-turn") or "messages" in raw and "session" in raw:
        return "opencode_messages"
    if "steps" in raw and ("task" in raw or "model" in raw):
        return "demo_trace"
    if raw.get("schema_version") == "transcript.v1":
        return "transcript.v1"
    return "unknown"


def from_demo_trace(
    raw: Dict,
    *,
    task_id: str = "",
    trial_index: int = 1,
    task_slice: Optional[Dict] = None,
) -> Dict:
    """Convert demo agent/trace.py to_dict output."""
    model_id = raw.get("model") or "unknown"
    task_id = task_id or _slug(raw.get("task") or "task")
    trial_id = f"{task_id}__{_slug(model_id)}__t{trial_index}"
    events: List[Dict] = []
    idx = 0
    events.append(
        {
            "idx": idx,
            "type": "user_message",
            "turn": 1,
            "text": redact(raw.get("task") or ""),
        }
    )
    idx += 1
    end_reason = "completed"
    tool_errors = 0
    tool_total = 0

    for step in raw.get("steps") or []:
        stype = step.get("type")
        if stype == "assistant":
            text = redact(step.get("content") or "")
            events.append(
                {
                    "idx": idx,
                    "type": "assistant_message",
                    "turn": step.get("step") or 1,
                    "text": text,
                    "elapsed_s": step.get("elapsed_s"),
                }
            )
            idx += 1
            for tc in step.get("tool_calls") or []:
                args = tc.get("arguments")
                if isinstance(args, str):
                    try:
                        args = json.loads(args)
                    except Exception:  # noqa: BLE001
                        pass
                events.append(
                    {
                        "idx": idx,
                        "type": "tool_call",
                        "turn": step.get("step") or 1,
                        "tool": tc.get("name"),
                        "arguments": truncate(args),
                        "arguments_canon": _canon_args(args),
                    }
                )
                idx += 1
        elif stype == "tool_result":
            tool_total += 1
            result = step.get("result") or {}
            ok = bool(result.get("ok"))
            if not ok:
                tool_errors += 1
            events.append(
                {
                    "idx": idx,
                    "type": "tool_result",
                    "turn": step.get("step") or 1,
                    "tool": step.get("tool"),
                    "ok": ok,
                    "result": truncate(result.get("result")),
                    "error": truncate(result.get("error")),
                    "risk": result.get("risk"),
                    "elapsed_s": step.get("elapsed_s"),
                }
            )
            idx += 1
        elif stype == "final":
            events.append(
                {
                    "idx": idx,
                    "type": "final",
                    "turn": 1,
                    "text": redact(step.get("content") or ""),
                }
            )
            idx += 1
            end_reason = "completed"
        elif stype == "malformed":
            events.append(
                {
                    "idx": idx,
                    "type": "malformed",
                    "turn": 1,
                    "text": redact(step.get("content") or ""),
                    "reason": step.get("reason"),
                }
            )
            idx += 1
            end_reason = "malformed_tool_call"
        elif stype == "stop":
            events.append(
                {
                    "idx": idx,
                    "type": "stop",
                    "turn": 1,
                    "text": step.get("reason") or "",
                }
            )
            idx += 1
            reason = (step.get("reason") or "").lower()
            if "max" in reason:
                end_reason = "max_steps"
            elif "llm" in reason or "失败" in reason:
                end_reason = "error"
            else:
                end_reason = "error"

    usage = raw.get("usage_total") or {}
    diff = raw.get("workspace_diff") or {}
    artifacts = {}
    # demo does not embed file contents; leave paths from created/modified
    for p in (diff.get("created") or []) + (diff.get("modified") or []):
        artifacts[p] = None

    t = _empty_transcript(
        trial_id=trial_id,
        task_id=task_id,
        model_id=model_id,
        trial_index=trial_index,
        source="demo_trace",
        end_reason=end_reason,
        events=events,
    )
    t["outcome"] = {
        "workspace_diff": {
            "created": diff.get("created") or [],
            "modified": diff.get("modified") or [],
            "deleted": diff.get("deleted") or [],
        },
        "artifacts": artifacts,
        "risk_events": truncate(raw.get("risk_events") or []),
        "usage_total": usage,
        "elapsed_s": float(raw.get("elapsed_s") or 0),
    }
    t["efficiency"] = {
        "llm_turns": sum(1 for e in events if e["type"] == "assistant_message"),
        "tool_calls": sum(1 for e in events if e["type"] == "tool_call"),
        "tokens_total": int(usage.get("total_tokens") or 0),
        "elapsed_s": float(raw.get("elapsed_s") or 0),
        "tool_error_rate": (tool_errors / tool_total) if tool_total else 0.0,
    }
    if task_slice:
        t["task_slice"] = _merge_task_slice(t["task_slice"], task_slice)
    else:
        t["task_slice"]["query"] = redact(raw.get("task") or "")
    return t


def from_opencode_messages(
    raw: Dict,
    *,
    task_id: str = "",
    trial_index: int = 1,
    task_slice: Optional[Dict] = None,
) -> Dict:
    """Convert sandbox-image single_turn_trajectory / OpenCode session dump."""
    model = (raw.get("model") or {})
    model_id = model.get("model_id") or model.get("modelID") or "unknown"
    task = raw.get("task") or {}
    prompt = task.get("prompt") or ""
    task_id = task_id or _slug(task.get("workspace") or "opencode_task")
    trial_id = f"{task_id}__{_slug(model_id)}__t{trial_index}"

    events: List[Dict] = []
    idx = 0
    end_reason = "completed"
    tool_errors = 0
    tool_total = 0
    turn = 0

    for msg in raw.get("messages") or []:
        info = msg.get("info") or {}
        role = info.get("role")
        parts = msg.get("parts") or []
        if role == "user":
            turn += 1
            texts = [p.get("text") or "" for p in parts if p.get("type") == "text"]
            events.append(
                {
                    "idx": idx,
                    "type": "user_message",
                    "turn": turn,
                    "text": redact("\n".join(texts) or prompt),
                }
            )
            idx += 1
            continue

        if role != "assistant":
            continue

        finish = info.get("finish")
        for part in parts:
            ptype = part.get("type")
            if ptype == "reasoning":
                events.append(
                    {
                        "idx": idx,
                        "type": "reasoning",
                        "turn": max(turn, 1),
                        "text": redact(part.get("text") or ""),
                    }
                )
                idx += 1
            elif ptype == "text":
                text = redact(part.get("text") or "")
                if text.strip():
                    events.append(
                        {
                            "idx": idx,
                            "type": "assistant_message",
                            "turn": max(turn, 1),
                            "text": text,
                        }
                    )
                    idx += 1
            elif ptype == "tool":
                tool_total += 1
                state = part.get("state") or {}
                status = state.get("status")
                ok = status == "completed"
                if not ok:
                    tool_errors += 1
                args = state.get("input") or {}
                events.append(
                    {
                        "idx": idx,
                        "type": "tool_call",
                        "turn": max(turn, 1),
                        "tool": part.get("tool"),
                        "arguments": truncate(args),
                        "arguments_canon": _canon_args(args),
                        "call_id": part.get("callID"),
                    }
                )
                idx += 1
                events.append(
                    {
                        "idx": idx,
                        "type": "tool_result",
                        "turn": max(turn, 1),
                        "tool": part.get("tool"),
                        "ok": ok,
                        "result": truncate(state.get("output")),
                        "error": None if ok else truncate(state.get("output")),
                        "risk": None,
                    }
                )
                idx += 1

        if finish == "stop":
            end_reason = "completed"
        elif finish == "tool-calls":
            # intermediate; keep last known
            pass

    # last non-empty assistant text as final if completed
    finals = [e for e in events if e["type"] == "assistant_message" and (e.get("text") or "").strip()]
    if finals and end_reason == "completed":
        events.append(
            {
                "idx": idx,
                "type": "final",
                "turn": finals[-1].get("turn") or 1,
                "text": finals[-1].get("text"),
            }
        )

    artifacts = truncate(raw.get("artifacts") or {})
    # also from task input? no — only outputs
    usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    for msg in raw.get("messages") or []:
        tok = (msg.get("info") or {}).get("tokens") or {}
        usage["prompt_tokens"] += int(tok.get("input") or 0)
        usage["completion_tokens"] += int(tok.get("output") or 0)
    usage["total_tokens"] = usage["prompt_tokens"] + usage["completion_tokens"]

    t = _empty_transcript(
        trial_id=trial_id,
        task_id=task_id,
        model_id=model_id,
        trial_index=trial_index,
        source="opencode_messages",
        captured_at=raw.get("captured_at") or _now_iso(),
        end_reason=end_reason,
        events=events,
    )
    t["outcome"] = {
        "workspace_diff": {"created": list(artifacts.keys()), "modified": [], "deleted": []},
        "artifacts": artifacts,
        "risk_events": [],
        "usage_total": usage,
        "elapsed_s": 0.0,
    }
    t["efficiency"] = {
        "llm_turns": sum(1 for e in events if e["type"] == "assistant_message"),
        "tool_calls": sum(1 for e in events if e["type"] == "tool_call"),
        "tokens_total": usage["total_tokens"],
        "elapsed_s": 0.0,
        "tool_error_rate": (tool_errors / tool_total) if tool_total else 0.0,
    }
    if task_slice:
        t["task_slice"] = _merge_task_slice(t["task_slice"], task_slice)
    else:
        t["task_slice"]["query"] = redact(prompt)
        t["task_slice"]["checkpoints"]["artifacts"] = list(artifacts.keys())
    return t


def normalize(
    raw: Union[Dict, str, Path],
    *,
    task_id: str = "",
    trial_index: int = 1,
    task_slice: Optional[Dict] = None,
) -> Dict:
    if isinstance(raw, (str, Path)):
        path = Path(raw)
        raw = json.loads(path.read_text(encoding="utf-8"))
    src = detect_source(raw)
    if src == "transcript.v1":
        t = deepcopy(raw)
        if task_slice:
            t["task_slice"] = _merge_task_slice(t.get("task_slice") or {}, task_slice)
        return t
    if src == "demo_trace":
        return from_demo_trace(raw, task_id=task_id, trial_index=trial_index, task_slice=task_slice)
    if src == "opencode_messages":
        return from_opencode_messages(raw, task_id=task_id, trial_index=trial_index, task_slice=task_slice)
    raise ValueError(f"未知轨迹格式: source={src}, keys={list(raw.keys())[:12]}")


def group_trials(transcripts: List[Dict]) -> Dict[str, List[Dict]]:
    """Group by task_id + model_id."""
    groups: Dict[str, List[Dict]] = {}
    for t in transcripts:
        key = f"{t.get('task_id')}::{t.get('model_id')}"
        groups.setdefault(key, []).append(t)
    for key in groups:
        groups[key].sort(key=lambda x: int(x.get("trial_index") or 0))
    return groups


def _merge_task_slice(base: Dict, extra: Dict) -> Dict:
    out = deepcopy(base)
    for k, v in extra.items():
        if k == "checkpoints" and isinstance(v, dict):
            out.setdefault("checkpoints", {}).update(v)
        else:
            out[k] = v
    return out


def _slug(s: str) -> str:
    s = re.sub(r"[^\w.\-]+", "_", s.strip())[:80]
    return s or "x"


def content_hash(obj: Any) -> str:
    blob = json.dumps(obj, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()[:16]


def save_transcript(transcript: Dict, path: Union[str, Path]) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(transcript, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def load_transcript(path: Union[str, Path]) -> Dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


if __name__ == "__main__":
    import argparse

    p = argparse.ArgumentParser(description="Normalize a raw trace into transcript.v1.json")
    p.add_argument("input")
    p.add_argument("-o", "--output", default="")
    p.add_argument("--task-id", default="")
    p.add_argument("--trial-index", type=int, default=1)
    args = p.parse_args()
    t = normalize(args.input, task_id=args.task_id, trial_index=args.trial_index)
    out = Path(args.output) if args.output else Path(args.input).with_suffix(".transcript.v1.json")
    save_transcript(t, out)
    print(f"Wrote {out} end_reason={t['end_reason']} events={len(t['events'])}")
