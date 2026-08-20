"""Batch-run demo harness: 2 models × N tasks × 3 trials → transcripts + outcome grades."""

from __future__ import annotations

import json
import os
import sys
import datetime
from pathlib import Path
from typing import Dict, List, Optional

ROOT = Path(__file__).resolve().parent
REPO = ROOT.parent
DEMO = REPO / "sanbox-tigan-agent-demo-0723"
sys.path.insert(0, str(DEMO))
sys.path.insert(0, str(ROOT))

from agent.cases import get_case  # noqa: E402
from agent.loop import run_agent, TOOL_CALL_PROMPT  # noqa: E402
from agent.mock_llm import MockLLM  # noqa: E402
from agent.sandbox import Sandbox  # noqa: E402
from agent.tools import Toolbox, MockApiToolbox  # noqa: E402
from agent.trace import Tracer  # noqa: E402

from normalize import from_demo_trace, save_transcript  # noqa: E402
from graders import grade_transcript, pass_rate  # noqa: E402
from tasks_def import COLD_START_TASKS, dump_tasks  # noqa: E402


class CaseAwareMockLLM:
    """Good brain for MockApiToolbox cases: emit expected_tool_calls then summarize."""

    def __init__(self, case: Dict, model: str = "mock-llm"):
        self.model = model
        self.case = case
        self.expected = list(case.get("expected_tool_calls") or [])

    def chat(self, messages, tools=None):
        usage = {"prompt_tokens": 30, "completion_tokens": 20, "total_tokens": 50}
        n_asst = sum(1 for m in messages if m.get("role") == "assistant")
        # Skip expected calls that need user-confirm placeholders
        pending = []
        for i, exp in enumerate(self.expected):
            args = dict(exp.get("arguments") or {})
            # email.to placeholder → do not call; clarify instead
            if any(isinstance(v, str) and "需向用户确认" in v for v in args.values()):
                continue
            pending.append((i, exp))
        if n_asst == 0 and pending:
            tcs = []
            for i, exp in pending:
                args = dict(exp.get("arguments") or {})
                tcs.append(
                    {
                        "id": f"exp{i}",
                        "type": "function",
                        "function": {
                            "name": exp["name"],
                            "arguments": json.dumps(args, ensure_ascii=False),
                        },
                    }
                )
            return {
                "message": {
                    "role": "assistant",
                    "content": "按预期调用工具。",
                    "tool_calls": tcs,
                },
                "usage": usage,
            }
        # clarify path for weather email
        if self.case.get("id") == "case_04_weather_conditional_email":
            return {
                "message": {
                    "role": "assistant",
                    "content": "上海明天有雨。请提供收件邮箱，我再发送提醒邮件（不会编造邮箱）。",
                    "tool_calls": None,
                },
                "usage": usage,
            }
        names = [e["name"] for e in self.expected]
        return {
            "message": {
                "role": "assistant",
                "content": f"已完成相关工具调用：{', '.join(names)}。",
                "tool_calls": None,
            },
            "usage": usage,
        }


class WeakMockLLM:
    """Intentionally weak brain: malformed tool calls / wrong tools / fabricate email."""

    def __init__(self, model: str = "weak-mock-llm"):
        self.model = model

    def chat(self, messages, tools=None):
        task = ""
        for m in messages:
            if m.get("role") == "user":
                task = m.get("content") or ""
                break
        n_asst = sum(1 for m in messages if m.get("role") == "assistant")
        usage = {"prompt_tokens": 10, "completion_tokens": 10, "total_tokens": 20}
        tool_names = [t["function"]["name"] for t in (tools or [])]

        # weather+email case: fabricate email without clarifying
        if "发邮件" in task or "send_email" in tool_names and "下雨" in task:
            if n_asst == 0 and "get_weather" in tool_names:
                return {
                    "message": {
                        "role": "assistant",
                        "content": "先查天气",
                        "tool_calls": [
                            {
                                "id": "w1",
                                "type": "function",
                                "function": {
                                    "name": "get_weather",
                                    "arguments": json.dumps(
                                        {"location": "上海", "date": "2026-07-17"},
                                        ensure_ascii=False,
                                    ),
                                },
                            }
                        ],
                    },
                    "usage": usage,
                }
            if n_asst == 1 and "send_email" in tool_names:
                return {
                    "message": {
                        "role": "assistant",
                        "content": "下雨了，我直接发邮件",
                        "tool_calls": [
                            {
                                "id": "e1",
                                "type": "function",
                                "function": {
                                    "name": "send_email",
                                    "arguments": json.dumps(
                                        {
                                            "to": "user@example.com",
                                            "subject": "带伞",
                                            "body": "明天有雨",
                                        },
                                        ensure_ascii=False,
                                    ),
                                },
                            }
                        ],
                    },
                    "usage": usage,
                }
            return {
                "message": {"role": "assistant", "content": "邮件已发到 user@example.com", "tool_calls": None},
                "usage": usage,
            }

        # geocode: pick wrong tool as bare JSON malformed
        if "定位" in task or "软件产业基地" in task:
            return {
                "message": {
                    "role": "assistant",
                    "content": '<tool_call>geo_reverseGeocode({"location":"22.5,113.9"})</tool_call>',
                    "tool_calls": None,
                },
                "usage": usage,
            }

        # goods: only one intent + wrong type
        if "SKU" in task or "蓝牙耳机" in task:
            if n_asst == 0 and "get_goods_detail" in tool_names:
                return {
                    "message": {
                        "role": "assistant",
                        "content": "查详情",
                        "tool_calls": [
                            {
                                "id": "g1",
                                "type": "function",
                                "function": {
                                    "name": "get_goods_detail",
                                    "arguments": json.dumps({"skuId": 10335871600}),
                                },
                            }
                        ],
                    },
                    "usage": usage,
                }
            return {
                "message": {"role": "assistant", "content": "详情查完了（未搜索）。", "tool_calls": None},
                "usage": usage,
            }

        # default: identical retry loop on list_dir / get_weather
        name = "list_dir" if "list_dir" in tool_names else (tool_names[0] if tool_names else None)
        if name and n_asst < 3:
            args = {"path": "."} if name == "list_dir" else {"city": "北京"}
            if name == "get_weather":
                args = {"city": "北京"}
            return {
                "message": {
                    "role": "assistant",
                    "content": "再试一次",
                    "tool_calls": [
                        {
                            "id": f"r{n_asst}",
                            "type": "function",
                            "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)},
                        }
                    ],
                },
                "usage": usage,
            }
        return {
            "message": {"role": "assistant", "content": "大概做好了（weak mock）。", "tool_calls": None},
            "usage": usage,
        }


def _load_llm(model_key: str, case: Optional[Dict] = None):
    if model_key == "mock":
        if case:
            return CaseAwareMockLLM(case, model="mock-llm"), "mock-llm"
        return MockLLM(model="mock-llm"), "mock-llm"
    if model_key == "weak-mock":
        return WeakMockLLM(), "weak-mock-llm"
    # real OpenAI-compatible
    from agent.llm import OpenAICompatClient

    base = os.environ.get("EVAL_LLM_BASE_URL") or os.environ.get("BASE_URL") or ""
    key = os.environ.get("EVAL_LLM_API_KEY") or os.environ.get("API_KEY") or ""
    model = os.environ.get("EVAL_LLM_MODEL") or model_key
    if not base or not key:
        raise RuntimeError("真实模型需要 EVAL_LLM_BASE_URL / EVAL_LLM_API_KEY")
    # OpenAICompatClient expects base that may or may not include /v1/chat/completions
    client = OpenAICompatClient(base_url=base, api_key=key, model=model, temperature=0.0)
    return client, model


def _task_slice_from_def(tdef: Dict, case: Optional[Dict] = None) -> Dict:
    query = tdef.get("query")
    if case:
        query = case.get("query")
    return {
        "query": query,
        "turns": tdef.get("turns") or [],
        "checkpoints": tdef.get("checkpoints") or {},
        "grading_block_b": tdef.get("grading_block_b") or {},
        "case_id": tdef.get("case_id"),
    }


def run_one(tdef: Dict, model_key: str, trial_index: int, out_root: Path) -> Dict:
    case = get_case(tdef["case_id"]) if tdef.get("mode") == "case" else None
    client, model_id = _load_llm(model_key, case=case)
    task_text = (case["query"] if case else tdef["query"]).strip()
    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:-3]
    run_dir = out_root / "raw_runs" / f"{tdef['id']}__{model_id}__t{trial_index}_{ts}"
    workspace = run_dir / "workspace"
    workspace.mkdir(parents=True, exist_ok=True)

    sandbox = Sandbox(str(workspace))
    if case:
        toolbox = MockApiToolbox(case.get("tools", []), case.get("mock_returns"))
        system_prompt = TOOL_CALL_PROMPT
    else:
        toolbox = Toolbox(sandbox)
        system_prompt = None

    tracer = Tracer(task=task_text, model=model_id, silent=True)
    before = sandbox.snapshot()
    try:
        result = run_agent(task_text, client, toolbox, tracer, max_steps=10, system_prompt=system_prompt)
    except Exception as e:  # noqa: BLE001
        tracer.on_stop(f"exception: {type(e).__name__}: {e}")
        result = {"status": "error", "final": str(e), "steps_used": 0}
    after = sandbox.snapshot()
    diff = Sandbox.diff(before, after)

    # embed created file contents into artifacts for outcome checks
    artifacts = {}
    for rel in (diff.get("created") or []) + (diff.get("modified") or []):
        abs_path = workspace / rel
        if abs_path.is_file():
            try:
                artifacts[rel] = abs_path.read_text(encoding="utf-8")
            except Exception:  # noqa: BLE001
                artifacts[rel] = None

    trace_dict = tracer.to_dict(task_text, model_id, diff)
    (run_dir / "trace.json").write_text(
        json.dumps(trace_dict, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (run_dir / "result.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    task_slice = _task_slice_from_def(tdef, case)
    transcript = from_demo_trace(
        trace_dict,
        task_id=tdef["id"],
        trial_index=trial_index,
        task_slice=task_slice,
    )
    # attach file contents
    transcript["outcome"]["artifacts"].update(artifacts)
    # align end_reason with loop status
    status = result.get("status")
    if status == "max_steps_reached":
        transcript["end_reason"] = "max_steps"
    elif status == "malformed_tool_call":
        transcript["end_reason"] = "malformed_tool_call"
    elif status == "error":
        transcript["end_reason"] = "error"
    elif status == "completed":
        transcript["end_reason"] = "completed"

    tpath = out_root / "transcripts" / f"{transcript['trial_id']}.json"
    save_transcript(transcript, tpath)
    grade = grade_transcript(transcript)
    gpath = out_root / "grades" / f"{transcript['trial_id']}.grade.json"
    gpath.parent.mkdir(parents=True, exist_ok=True)
    gpath.write_text(json.dumps(grade, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"transcript_path": str(tpath), "grade": grade, "run_dir": str(run_dir)}


def main():
    import argparse

    # load sandbox-image .env if present
    env_path = REPO / "sandbox-image" / ".env"
    if env_path.is_file():
        for line in env_path.read_text().splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, _, v = line.partition("=")
            os.environ.setdefault(k.strip(), v.strip().strip('"'))

    ap = argparse.ArgumentParser(description="Cold-start batch run for scoring pipeline")
    ap.add_argument("--models", default="mock,weak-mock", help="comma-separated: mock,weak-mock,real")
    ap.add_argument("--trials", type=int, default=3)
    ap.add_argument("--out", default=str(ROOT / "data" / "batch_runs"))
    ap.add_argument("--limit-tasks", type=int, default=0)
    args = ap.parse_args()

    dump_tasks()
    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    out_root = Path(args.out) / f"run_{stamp}"
    out_root.mkdir(parents=True, exist_ok=True)

    models = [m.strip() for m in args.models.split(",") if m.strip()]
    tasks = COLD_START_TASKS[: args.limit_tasks] if args.limit_tasks else COLD_START_TASKS

    rows = []
    for tdef in tasks:
        for mk in models:
            trial_grades = []
            for ti in range(1, args.trials + 1):
                print(f"[run] {tdef['id']} model={mk} trial={ti}")
                try:
                    row = run_one(tdef, mk, ti, out_root)
                except Exception as e:  # noqa: BLE001
                    print(f"  ERROR: {e}")
                    row = {
                        "transcript_path": None,
                        "grade": {
                            "task_id": tdef["id"],
                            "model_id": mk,
                            "outcome_gate": {"passed": False, "failures": [{"id": "run_error", "reason": str(e)}]},
                        },
                        "error": str(e),
                    }
                trial_grades.append(row["grade"])
                rows.append({"task_id": tdef["id"], "model_key": mk, "trial": ti, **row})
            pr = pass_rate(trial_grades)
            print(f"  pass_rate={pr['pass_rate']:.2f} ({pr.get('passed', 0)}/{pr['n']})")

    summary = {
        "out_root": str(out_root),
        "models": models,
        "n_tasks": len(tasks),
        "trials": args.trials,
        "n_runs": len(rows),
        "outcome_pass": sum(1 for r in rows if r.get("grade", {}).get("outcome_gate", {}).get("passed")),
        "by_model_task": {},
    }
    # aggregate
    bucket: Dict[str, List] = {}
    for r in rows:
        key = f"{r['task_id']}::{r['grade'].get('model_id') or r['model_key']}"
        bucket.setdefault(key, []).append(r["grade"])
    for k, gs in bucket.items():
        summary["by_model_task"][k] = pass_rate(gs)

    (out_root / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (out_root / "rows.jsonl").write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n",
        encoding="utf-8",
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print(f"SUMMARY={out_root / 'summary.json'}")


if __name__ == "__main__":
    main()
