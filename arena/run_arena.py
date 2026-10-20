#!/usr/bin/env python
# encoding: utf-8
"""Stage 3：配对调度 → 裁判判分 → 三层归档。

一场对战 = 一个 (pair, task)：同一道题、A 的整条轨迹、B 的整条轨迹，
裁判读完两段后输出四分类之一。不是逐轮判——prompt 第 1 行要求评"一整段多轮交互"。

数据流（字段级）：

  tasks_with_rubrics.jsonl        138 条，每条 {task_id, turns[], rubrics.turns[].checkpoints[]}
    └─ rubrics 门禁：review_status != draft，否则报错列出（--allow-draft 放行并打标）
    └─ 转成 questions 载荷 [{question_id: task_id, question: 首轮题面, model_tag1: 来源前缀}]

  out/trajectories/<model>/*.trajectory.json   每个模型一个目录
  out/trajectories/<model>/*.failure.json      失败的运行走这套 schema，没有 trajectory
    └─ index_runs()  同一 task_id 多次运行时定向选一条：completed > failed > redaction_failed，
                     同档取 captured_at 最新。选择结果写进 battle 的 extra.run_choice，可审计

  ArenaEngine.next_batch(questions=...)  → pairs[{model_a, model_b, question_id, slot_index, ...}]
    └─ route()  按两侧 run_status 分流（见 config.failure_routing）
    └─ render_trajectory.build_payload()  → 六个占位符 + 填好的 prompt
    └─ 并发调裁判 → {"result": 四分类, "reason": ...}
  ArenaEngine.submit_results(batch_id, results=[{model_a, model_b, outcome, ...}])

  三层归档，uid 贯穿：
    out/battles/raw/<batch_id>.jsonl.gz   全量，含 prompt 原文与裁判原始响应
    out/battles_full.jsonl                去掉 prompt 原文，留 reason / render_meta / 分流依据
    out/battles.jsonl                     喂 BT 的最小集：uid / a / b / task / outcome / 口径三件套

用法：
  # 只渲染不发请求，payload 落盘人工看（本轮就跑这个）
  python arena/run_arena.py --dry-run --models A,B --allow-draft --limit 3

  # 引擎往返自检：合成结果跑一遍 next_batch → submit_results → leaderboard，用临时库
  python arena/run_arena.py --selftest-engine --models A,B

  # 正式判分（需要 arena/.env 里的 ARENA_JUDGE_BASE_URL / ARENA_JUDGE_API_KEY）
  python arena/run_arena.py --models A,B,C --allow-draft

解释器：/opt/conda/envs/e2b-arena/bin/python（BT 拟合需要 jax + arena_rank）
"""

from __future__ import annotations

import argparse
import gzip
import itertools
import hashlib
import json
import os
import random
import re
import shutil
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Sequence

ROOT = Path(__file__).resolve().parent.parent
ARENA = ROOT / "arena"

sys.path.insert(0, str(ARENA))
sys.path.insert(0, str(ARENA / "vendor" / "arena_plugin"))

import render_trajectory as RT  # noqa: E402

from arena_plugin.engine import (  # noqa: E402
    ArenaEngine,
    EngineConfig,
    SessionConflict,
    SessionStateError,
)
from arena_plugin.store import SQLiteStore  # noqa: E402

DEFAULT_CONFIG = ARENA / "config.json"
DEFAULT_OUT = ARENA / "out"

# 一次运行只允许有一把尺子。这三个值任一不同都不能进同一个 battles 池。
RULER_KEYS = ("judge_model", "prompt_sha256", "criteria_mode")


# ---------------------------------------------------------------------------
# 配置与凭证
# ---------------------------------------------------------------------------

def load_config(path: Path) -> dict[str, Any]:
    cfg = json.loads(path.read_text(encoding="utf-8"))
    local = path.with_name("config.local.json")
    if local.is_file():
        # 本机私有的路径/并发这类不影响口径的设置，浅合并一层
        for key, value in json.loads(local.read_text(encoding="utf-8")).items():
            if isinstance(value, dict) and isinstance(cfg.get(key), dict):
                cfg[key].update(value)
            else:
                cfg[key] = value
    return cfg


def load_env_file(path: Path) -> None:
    """读 arena/.env 填进 os.environ，已存在的不覆盖。

    不用 python-dotenv —— e2b-arena 环境刻意没装它（见 config.json 的
    _arena_python_not_installed）。格式简单，自己解析就够。
    """
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip().strip('"').strip("'")
        if key and value and key not in os.environ:
            os.environ[key] = value


# ---------------------------------------------------------------------------
# 轨迹索引
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class RunChoice:
    """一个模型在一道题上最终选用的那次运行。"""

    task_id: str
    status: str                 # completed / failed / redaction_failed / missing
    path: Path | None
    captured_at: str
    error_type: str | None
    candidates: int             # 同一 task_id 下总共有几次运行

    def as_meta(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "file": self.path.name if self.path else None,
            "captured_at": self.captured_at,
            "error_type": self.error_type,
            "candidates": self.candidates,
        }


# completed 最优，redaction_failed 最次（它连看都不能看）
_STATUS_RANK = {"completed": 0, "failed": 1, "redaction_failed": 2}

_RUN_NAME = re.compile(r"^(?P<task>.+?)__(?P<stamp>\d{8}_\d{6})\.(?:trajectory|failure)\.json$")


def index_runs(directory: Path) -> dict[str, RunChoice]:
    """扫一个模型的轨迹目录，每个 task_id 定向选出一次运行。

    选择规则必须确定性 —— 断点续跑时选到不同的运行会产生前后不一致的对战。
    """
    pool: dict[str, list[dict[str, Any]]] = {}
    for path in sorted(directory.glob("*.json")):
        m = _RUN_NAME.match(path.name)
        if not m:
            continue
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            continue
        task_id = (record.get("task") or {}).get("task_id") or m.group("task")
        pool.setdefault(str(task_id), []).append({
            "path": path,
            "status": record.get("run_status") or "failed",
            "captured_at": str(record.get("captured_at") or m.group("stamp")),
            "error_type": (record.get("error") or {}).get("type"),
        })

    chosen: dict[str, RunChoice] = {}
    for task_id, runs in pool.items():
        runs.sort(key=lambda r: (_STATUS_RANK.get(r["status"], 9), _neg_stamp(r["captured_at"])))
        best = runs[0]
        chosen[task_id] = RunChoice(
            task_id=task_id,
            status=best["status"],
            path=best["path"],
            captured_at=best["captured_at"],
            error_type=best["error_type"],
            candidates=len(runs),
        )
    return chosen


def _neg_stamp(value: str) -> tuple:
    """让 captured_at 越新排越前。字符串按位取反不现实，直接反向比较。"""
    return tuple(-ord(c) for c in value)


MISSING = RunChoice("", "missing", None, "", None, 0)


def resolve_dirs(models: Sequence[str], overrides: dict[str, str]) -> dict[str, Path]:
    out: dict[str, Path] = {}
    for name in models:
        raw = overrides.get(name)
        path = Path(raw) if raw else (DEFAULT_OUT / "trajectories" / name)
        if not path.is_absolute():
            path = ROOT / path
        if not path.is_dir():
            raise SystemExit(
                f"模型 {name} 的轨迹目录不存在: {path}\n"
                f"用 --trajectory-dir {name}=<路径> 指定，或先跑 gen_trajectories.py"
            )
        out[name] = path
    return out


# ---------------------------------------------------------------------------
# rubric 门禁
# ---------------------------------------------------------------------------

def gate_rubrics(tasks: dict[str, dict[str, Any]], *, allow_draft: bool) -> dict[str, bool]:
    """返回 {task_id: 是否草稿}。缺 rubric 一律报错退出，绝不静默跳过。"""
    missing: list[str] = []
    draft: list[str] = []
    flags: dict[str, bool] = {}

    for task_id in sorted(tasks):
        rubrics = tasks[task_id].get("rubrics") or {}
        turns = rubrics.get("turns") or []
        has_question = any(
            (cp.get("question") or "").strip()
            for turn in turns
            for cp in (turn.get("checkpoints") or [])
        )
        if not turns or not has_question:
            missing.append(task_id)
            continue
        is_draft = str(rubrics.get("review_status") or "draft") != "reviewed"
        flags[task_id] = is_draft
        if is_draft:
            draft.append(task_id)

    if missing:
        raise SystemExit(
            f"❌ {len(missing)} 条 task 缺 rubric，拒绝开跑（不静默跳过）：\n  "
            + "\n  ".join(missing[:20])
            + (f"\n  …另有 {len(missing) - 20} 条" if len(missing) > 20 else "")
        )
    if draft and not allow_draft:
        raise SystemExit(
            f"❌ {len(draft)} 条 rubric 还是 draft（未人工过审），config.allow_draft_rubric=false。\n"
            f"   要用草稿跑，显式加 --allow-draft —— 这些场次会在 battles 里打 rubric_draft: true。\n"
            f"   例：{', '.join(draft[:5])}"
        )
    return flags


def build_questions(tasks: dict[str, dict[str, Any]], task_ids: Sequence[str]) -> list[dict[str, Any]]:
    """转成引擎的 questions 载荷。

    question_id 用 task_id（引擎 _question_records_from_payload 会原样保留）。
    model_tag1 给来源前缀，让 assign_questions_to_pairs 能按题型均衡分配。
    """
    rows = []
    for task_id in task_ids:
        task = tasks[task_id]
        turns = task.get("turns") or []
        first = (turns[0].get("user_message") if turns else "") or ""
        rows.append({
            "question_id": task_id,
            "question": first.strip()[:2000],
            "model_tag1": task_id.split("_")[0],
            "turn_count": len(turns),
        })
    return rows


# ---------------------------------------------------------------------------
# 失败分流
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Routing:
    action: str                 # judge / auto / skip
    outcome: str | None
    reason: str


def route(a: RunChoice, b: RunChoice) -> Routing:
    """按 config.failure_routing 决定这一场怎么处理。

    关键事实：失败的运行不产出 trajectory.json，只产出 failure.json（另一套 schema）。
    所以"能不能渲染"与"跑没跑成"是同一件事。

    redaction_failed 单独拎出来：脱敏失败意味着轨迹里可能残留凭证，
    绝不能进裁判 prompt（redaction 策略 fail_closed）。一律进 skipped 人工看。
    """
    for side, choice in (("A", a), ("B", b)):
        if choice.status == "redaction_failed":
            return Routing("skip", None, f"{side} 脱敏失败，轨迹可能含凭证，不送裁判")
        if choice.status == "missing":
            return Routing("skip", None, f"{side} 没有这道题的运行记录")

    ok_a, ok_b = a.status == "completed", b.status == "completed"
    if ok_a and ok_b:
        return Routing("judge", None, "双方均 completed")

    # TurnTimeoutError = 模型把轮次预算烧光了，归模型。参战且判负。
    def attributable(choice: RunChoice) -> bool:
        return choice.status == "failed" and choice.error_type == "TurnTimeoutError"

    if ok_a and attributable(b):
        return Routing("auto", "A比B好", f"B 失败（{b.error_type}），模型归因，判负")
    if ok_b and attributable(a):
        return Routing("auto", "B比A好", f"A 失败（{a.error_type}），模型归因，判负")
    if attributable(a) and attributable(b):
        return Routing("auto", "A和B都不好", "双方均超时失败，模型归因")

    # 剩下的都是没见过的失败类型 —— 不猜，进 skipped 人工看
    return Routing("skip", None, f"失败类型未归类：A={a.status}/{a.error_type} B={b.status}/{b.error_type}")


# ---------------------------------------------------------------------------
# 裁判调用
# ---------------------------------------------------------------------------

class JudgeError(RuntimeError):
    pass


_FENCE = re.compile(r"^\s*```(?:json)?\s*|\s*```\s*$")


def parse_verdict(text: str, valid: Sequence[str]) -> dict[str, str]:
    """解析裁判返回。只认合法 JSON 里的 result/reason。"""
    cleaned = _FENCE.sub("", (text or "").strip())
    try:
        data = json.loads(cleaned)
    except json.JSONDecodeError:
        # 模型偶尔在 JSON 前后加话。取第一个完整对象。
        start, end = cleaned.find("{"), cleaned.rfind("}")
        if start < 0 or end <= start:
            raise JudgeError(f"响应不是 JSON: {cleaned[:200]!r}")
        try:
            data = json.loads(cleaned[start:end + 1])
        except json.JSONDecodeError as exc:
            raise JudgeError(f"JSON 解析失败: {exc}; 原文 {cleaned[:200]!r}") from exc
    if not isinstance(data, dict):
        raise JudgeError(f"JSON 顶层不是对象: {type(data).__name__}")
    result = str(data.get("result") or "").strip()
    if result not in valid:
        raise JudgeError(f"result 不在四分类里: {result!r}")
    return {"result": result, "reason": str(data.get("reason") or "").strip()}


def call_judge(prompt: str, *, cfg: dict[str, Any], base_url: str, api_key: str) -> dict[str, Any]:
    """POST /chat/completions。用 stdlib urllib —— e2b-arena 没装 openai SDK。"""
    body = json.dumps({
        "model": cfg["model"],
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0,
    }).encode("utf-8")
    url = base_url.rstrip("/") + "/chat/completions"
    timeout = float(cfg.get("timeout") or 300)
    max_retries = int(cfg.get("max_retries") or 6)

    last: Exception | None = None
    for attempt in range(max_retries + 1):
        req = urllib.request.Request(
            url, data=body,
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            choice = (payload.get("choices") or [{}])[0]
            content = (choice.get("message") or {}).get("content") or ""
            if not content.strip():
                raise JudgeError("裁判返回空 content")
            return {"content": content, "usage": payload.get("usage")}
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, JudgeError, OSError) as exc:
            last = exc
            if attempt < max_retries:
                time.sleep(min(2 ** attempt, 30) + random.random())
    raise JudgeError(f"裁判调用失败（已重试 {max_retries} 次）: {last}")


# ---------------------------------------------------------------------------
# 归档
# ---------------------------------------------------------------------------

def make_uid(session_id: str, batch_id: str, slot: int, a: str, b: str, task_id: str) -> str:
    blob = f"{session_id}|{batch_id}|{slot}|{a}|{b}|{task_id}"
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


class Archive:
    """三层归档。uid 贯穿三层，raw 里能查到发出去的每一个字。"""

    def __init__(self, out_dir: Path) -> None:
        self.raw_dir = out_dir / "battles" / "raw"
        self.raw_dir.mkdir(parents=True, exist_ok=True)
        self.full_path = out_dir / "battles_full.jsonl"
        self.slim_path = out_dir / "battles.jsonl"
        self.skipped_path = out_dir / "skipped.jsonl"
        self._lock = threading.Lock()

    def write_batch(self, batch_id: str, rows: list[dict[str, Any]]) -> None:
        raw_path = self.raw_dir / f"{batch_id}.jsonl.gz"
        with self._lock:
            with gzip.open(raw_path, "wt", encoding="utf-8") as fh:
                for row in rows:
                    fh.write(json.dumps(row, ensure_ascii=False) + "\n")
            with self.full_path.open("a", encoding="utf-8") as fh:
                for row in rows:
                    trimmed = {k: v for k, v in row.items() if k != "prompt"}
                    fh.write(json.dumps(trimmed, ensure_ascii=False) + "\n")
            with self.slim_path.open("a", encoding="utf-8") as fh:
                for row in rows:
                    if not row.get("outcome"):
                        continue
                    fh.write(json.dumps({
                        "uid": row["uid"],
                        "model_a": row["model_a"],
                        "model_b": row["model_b"],
                        "task_id": row["task_id"],
                        "outcome": row["outcome"],
                        "decided_by": row["decided_by"],
                        **{k: row["ruler"][k] for k in RULER_KEYS},
                        "rubric_draft": row.get("rubric_draft", False),
                    }, ensure_ascii=False) + "\n")

    def write_skipped(self, rows: Iterable[dict[str, Any]]) -> None:
        with self._lock, self.skipped_path.open("a", encoding="utf-8") as fh:
            for row in rows:
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------

@dataclass
class Context:
    cfg: dict[str, Any]
    tasks: dict[str, dict[str, Any]]
    draft_flags: dict[str, bool]
    runs: dict[str, dict[str, RunChoice]]
    template: str
    ruler: dict[str, str]
    out_dir: Path
    bundle_cache: dict[tuple[str, str], Any] = field(default_factory=dict)
    cache_lock: threading.Lock = field(default_factory=threading.Lock)

    def bundle(self, model: str, task_id: str):
        key = (model, task_id)
        with self.cache_lock:
            if key in self.bundle_cache:
                return self.bundle_cache[key]
        choice = self.runs[model].get(task_id, MISSING)
        if choice.path is None:
            raise KeyError(f"{model} 没有 {task_id} 的轨迹")
        loaded = RT.load_bundle(choice.path)
        with self.cache_lock:
            self.bundle_cache[key] = loaded
        return loaded


def prepare_battle(ctx: Context, pair: dict[str, Any], *, session_id: str, batch_id: str) -> dict[str, Any]:
    """渲染一场对战，决定它走判分还是自动定论还是跳过。不发任何网络请求。"""
    model_a, model_b = str(pair["model_a"]), str(pair["model_b"])
    task_id = str(pair.get("question_id") or "")
    slot = int(pair.get("slot_index") or 0)
    choice_a = ctx.runs[model_a].get(task_id, MISSING)
    choice_b = ctx.runs[model_b].get(task_id, MISSING)
    decision = route(choice_a, choice_b)

    row: dict[str, Any] = {
        "uid": make_uid(session_id, batch_id, slot, model_a, model_b, task_id),
        "session_id": session_id,
        "batch_id": batch_id,
        "slot_index": slot,
        "model_a": model_a,
        "model_b": model_b,
        "task_id": task_id,
        "outcome": decision.outcome,
        "decided_by": {"judge": "pending", "auto": "failure_routing", "skip": "skipped"}[decision.action],
        "routing": {"action": decision.action, "reason": decision.reason},
        "run_choice": {"a": choice_a.as_meta(), "b": choice_b.as_meta()},
        "ruler": dict(ctx.ruler),
        "rubric_draft": ctx.draft_flags.get(task_id, True),
        "scheduled_pair": {k: v for k, v in pair.items() if k not in ("question", "reference_answer")},
    }

    if decision.action != "judge":
        return row

    payload = RT.build_payload(
        ctx.bundle(model_a, task_id),
        ctx.bundle(model_b, task_id),
        ctx.tasks[task_id],
        config=ctx.cfg,
        template=ctx.template,
    )
    row["prompt"] = payload["prompt"]
    row["render_meta"] = payload["render_meta"]
    row["prompt_chars"] = len(payload["prompt"])
    return row


def judge_batch(ctx: Context, rows: list[dict[str, Any]], *, base_url: str, api_key: str) -> None:
    """并发判分，就地把 outcome / reason 写回 rows。"""
    judge_cfg = ctx.cfg["judge"]
    valid = ctx.cfg["valid_outcomes"]
    pending = [r for r in rows if r["routing"]["action"] == "judge"]
    if not pending:
        return

    def work(row: dict[str, Any]) -> None:
        try:
            resp = call_judge(row["prompt"], cfg=judge_cfg, base_url=base_url, api_key=api_key)
            verdict = parse_verdict(resp["content"], valid)
            row["outcome"] = verdict["result"]
            row["reason"] = verdict["reason"]
            row["decided_by"] = "judge"
            row["judge_raw"] = resp["content"]
            row["judge_usage"] = resp["usage"]
        except JudgeError as exc:
            row["outcome"] = None
            row["decided_by"] = "skipped"
            row["routing"] = {"action": "skip", "reason": f"裁判失败: {exc}"}

    threads = max(1, int(judge_cfg.get("threads") or 8))
    with ThreadPoolExecutor(max_workers=threads) as pool:
        list(pool.map(work, pending))


def to_engine_results(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "model_a": r["model_a"],
            "model_b": r["model_b"],
            "outcome": r["outcome"],
            "question_id": r["task_id"],
            "uid": r["uid"],
            "decided_by": r["decided_by"],
            "rubric_draft": r["rubric_draft"],
            **{k: r["ruler"][k] for k in RULER_KEYS},
        }
        for r in rows
        if r.get("outcome")
    ]


def build_context(args: argparse.Namespace, models: Sequence[str]) -> tuple[Context, list[str]]:
    cfg = load_config(Path(args.config))
    tasks = RT.load_tasks(ROOT / cfg["dataset"].get("tasks_with_rubrics", "data/14_final/tasks_with_rubrics.jsonl"))

    overrides = dict(kv.split("=", 1) for kv in (args.trajectory_dir or []))
    dirs = resolve_dirs(models, overrides)
    runs = {name: index_runs(path) for name, path in dirs.items()}

    # 只有所有模型都跑过的题才能进场 —— 缺一边就没法对战
    available = set.intersection(*(set(v) for v in runs.values())) if runs else set()
    available &= set(tasks)
    if args.task_id:
        available &= set(args.task_id)
    task_ids = sorted(available)
    if not task_ids:
        raise SystemExit("没有任何一道题是所有选中模型都跑过的，无法组对战")

    draft_flags = gate_rubrics({t: tasks[t] for t in task_ids}, allow_draft=args.allow_draft)

    judge_cfg = cfg["judge"]
    template_path = ARENA / judge_cfg["prompt_template"]
    template = template_path.read_text(encoding="utf-8")
    actual_sha = hashlib.sha256(template.encode("utf-8")).hexdigest()
    frozen = judge_cfg.get("prompt_sha256")
    if frozen and frozen != actual_sha:
        raise SystemExit(
            f"❌ prompt 模板与冻结的 sha256 不符 —— 口径已漂移。\n"
            f"   config: {frozen}\n   实际:   {actual_sha}\n   文件:   {template_path}"
        )
    if not frozen:
        print(f"⚠️  judge.prompt_sha256 尚未冻结，本轮用实测值 {actual_sha[:16]}… 打标。")

    ctx = Context(
        cfg=cfg,
        tasks=tasks,
        draft_flags=draft_flags,
        runs=runs,
        template=template,
        ruler={
            "judge_model": judge_cfg["model"],
            "prompt_sha256": actual_sha,
            "criteria_mode": judge_cfg["criteria_mode"],
        },
        out_dir=Path(args.out) if args.out else DEFAULT_OUT,
    )

    print(f"模型 {len(models)} 个：{', '.join(models)}")
    for name in models:
        stats: dict[str, int] = {}
        for choice in runs[name].values():
            stats[choice.status] = stats.get(choice.status, 0) + 1
        print(f"  {name:38s} {dirs[name]}  {stats}")
    print(f"共同覆盖的题 {len(task_ids)} 条；草稿 rubric {sum(draft_flags.values())} 条")
    return ctx, task_ids


def resolve_credentials(cfg: dict[str, Any]) -> tuple[str, str]:
    load_env_file(ARENA / ".env")
    judge_cfg = cfg["judge"]
    base_url = os.environ.get(judge_cfg["base_url_env"], "").strip()
    api_key = os.environ.get(judge_cfg["api_key_env"], "").strip()
    missing = [k for k, v in ((judge_cfg["base_url_env"], base_url), (judge_cfg["api_key_env"], api_key)) if not v]
    if missing:
        raise SystemExit(
            f"❌ 缺裁判凭证：{', '.join(missing)}\n"
            f"   填到 {ARENA / '.env'}。裁判凭证只在宿主机用，绝不进沙箱。\n"
            f"   只想看渲染结果就加 --dry-run。"
        )
    return base_url, api_key


# ---------------------------------------------------------------------------
# 三个子命令
# ---------------------------------------------------------------------------

def cmd_dry_run(args: argparse.Namespace, models: list[str]) -> int:
    """渲染全部 payload 落盘，一个请求都不发。

    刻意不走引擎调度：next_batch 每批每对只发一道题，且未提交结果时会拒绝出下一批，
    在这里只会挡住我们想看的渲染结果。调度路径由 --selftest-engine 单独覆盖。
    所以这里直接穷举 pair × task，顺序确定、与运行次数无关。
    """
    ctx, task_ids = build_context(args, models)
    payload_dir = ctx.out_dir / "judge_payloads"
    payload_dir.mkdir(parents=True, exist_ok=True)

    combos = [
        {"model_a": a, "model_b": b, "question_id": task_id, "slot_index": idx}
        for idx, (a, b, task_id) in enumerate(
            (a, b, t)
            for a, b in itertools.combinations(models, 2)
            for t in task_ids
        )
    ]
    if args.limit:
        combos = combos[: args.limit]

    counts = {"judge": 0, "auto": 0, "skip": 0}
    chars: list[int] = []
    for pair in combos:
        row = prepare_battle(ctx, pair, session_id="dry-run", batch_id="dry-run")
        counts[row["routing"]["action"]] += 1
        if "prompt_chars" in row:
            chars.append(row["prompt_chars"])
        name = f"{row['task_id']}__{row['model_a']}__vs__{row['model_b']}.json"
        (payload_dir / name.replace("/", "_")).write_text(
            json.dumps(row, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    print(f"\n✅ dry-run 完成，{len(combos)} 场，分流 {counts}")
    if chars:
        print(f"   prompt 长度：中位 {sorted(chars)[len(chars) // 2]} / 最大 {max(chars)} 字符")
    print(f"   payload: {payload_dir}")
    print(f"   一个请求都没发。人工抽一份看：criteria 是否只含 question 且按轮分组、")
    print(f"   query 里「初始工作区文件（任务自带，非 Agent 产出）」一行是否在位、占位符有无残留。")
    return 0


def cmd_selftest_engine(args: argparse.Namespace, models: list[str]) -> int:
    """用合成结果跑一遍引擎往返，验接口不验模型。临时库，不碰正式池。"""
    cfg = load_config(Path(args.config))
    tmp = Path(tempfile.mkdtemp(prefix="arena-selftest-"))
    try:
        store = SQLiteStore(tmp / "arena.sqlite")
        engine = ArenaEngine.create(
            store, model_names=models, session_id="selftest",
            config=EngineConfig.from_dict(cfg.get("engine_config")),
        )
        questions = [{"question_id": f"t{i:03d}", "question": f"题 {i}", "model_tag1": "selftest"}
                     for i in range(1, 41)]
        rng = random.Random(0)
        total = 0
        for _ in range(3):
            batch = engine.next_batch(batch_size=8, questions=questions)
            results = [{
                "model_a": p["model_a"],
                "model_b": p["model_b"],
                "outcome": rng.choice(cfg["valid_outcomes"]),
                "question_id": p.get("question_id"),
            } for p in batch["pairs"]]
            ack = engine.submit_results(batch_id=batch["batch_id"], results=results)
            accepted = ack.get("accepted", len(results))
            total += accepted
            print(f"  batch {batch['batch_id'][:8]} phase={batch['phase']:<14} "
                  f"排 {len(batch['pairs'])} 收 {accepted} 跳 {len(ack.get('skipped') or [])}")
        board = engine.leaderboard()
        rows = (board.get("leaderboard") or {}).get("rows_fit") or []
        print(f"\n✅ 引擎往返正常：{total} 场 → 榜单 {len(rows)} 行（合成结果，仅验接口）")
        # 字段名是 BT 内核的：r_i 评分、CIWidth_i 置信区间宽度、N_vote_i 票数
        for r in sorted(rows, key=lambda x: x.get("rawRank_i") or 0):
            print(f"   #{r.get('rawRank_i')}  {str(r.get('model')):38s} "
                  f"r={r.get('r_i'):.1f}  CI宽={r.get('CIWidth_i'):.1f}  票={r.get('N_vote_i')}")
        ckpt = board.get("stability_checkpoint") or {}
        print(f"   stable={board.get('stable')} phase={board.get('phase')} "
              f"max_ci_half={ckpt.get('max_ci_half_width', 0):.1f}")
        return 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def cmd_run(args: argparse.Namespace, models: list[str]) -> int:
    ctx, task_ids = build_context(args, models)
    base_url, api_key = resolve_credentials(ctx.cfg)
    archive = Archive(ctx.out_dir)

    store = SQLiteStore(ctx.out_dir / "arena.sqlite")
    session_id = args.session_id or f"{ctx.cfg['session_id_prefix']}-{ctx.cfg['version']}"
    engine_cfg = EngineConfig.from_dict(ctx.cfg.get("engine_config"))
    try:
        engine = ArenaEngine.create(store, model_names=models, session_id=session_id, config=engine_cfg)
        print(f"新建会话 {session_id}")
    except SessionConflict:
        engine = ArenaEngine.load(store, session_id) if hasattr(ArenaEngine, "load") else None
        if engine is None:
            raise SystemExit(f"会话 {session_id} 已存在但无法加载，换 --session-id")
        print(f"续跑会话 {session_id}")

    questions = build_questions(ctx.tasks, task_ids)

    # 判分上限有两道闸，缺一道就会烧钱空转。
    # 闸一：可判的唯一组合只有 pair × task 这么多，配置里的 target_total 是按 18 个模型
    #       拍的数，模型少或题少时它远大于实际可判量，循环会把同几道题反复发给裁判。
    #       2026-09-20 实测：1 对模型 × 3 道题，没设闸时判了 416 场、烧掉 307 万 token。
    # 闸二：同一 (模型对, 题) 在本会话里只判一次，续跑时从已归档的 battles 里恢复去重集。
    max_unique = len(list(itertools.combinations(sorted(models), 2))) * len(task_ids)
    requested = args.limit or int(ctx.cfg["battles"]["target_total"])
    target = min(requested, max_unique)
    if target < requested:
        print(f"⚠️  可判的唯一组合只有 {max_unique} 场"
              f"（{len(models)} 模型 = {max_unique // max(len(task_ids), 1)} 对 × {len(task_ids)} 题），"
              f"已把上限从 {requested} 压到 {target}，不重复判同一组合。")

    def combo(a: str, b: str, task: str) -> tuple[str, str, str]:
        lo, hi = sorted((a, b))
        return (lo, hi, task)

    seen: set[tuple[str, str, str]] = set()
    if archive.full_path.exists():
        with archive.full_path.open(encoding="utf-8") as fh:
            for line in fh:
                try:
                    old = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if old.get("session_id") == session_id and old.get("outcome"):
                    seen.add(combo(old.get("model_a", ""), old.get("model_b", ""), old.get("task_id", "")))
    if seen:
        print(f"续跑：已判过 {len(seen)} 个组合，本轮跳过它们。")

    # 全覆盖了就别叫引擎出批次——出了也全被去重拦掉，还会留下一个没提交的批次挡住下次。
    all_combos = {combo(a, b, t)
                  for a, b in itertools.combinations(sorted(models), 2)
                  for t in task_ids}
    if all_combos <= seen:
        print(f"✅ {len(all_combos)} 个组合已全部判过，无事可做。归档在 {archive.slim_path}")
        return 0

    done = 0
    while done < target:
        size = min(int(engine_cfg.batch_size), target - done)
        try:
            batch = engine.next_batch(batch_size=size, questions=questions)
        except SessionStateError as exc:
            print(f"调度停止: {exc}")
            break
        except SessionConflict as exc:
            # 上一轮被强杀在批次中途，引擎里留着未提交的批次。换 --session-id 起新会话，
            # 或删掉 out/arena.sqlite 重建。不自动清理——那会悄悄丢掉已判的场次。
            print(f"❌ 会话里有未提交的批次，拒绝继续：{exc}")
            print(f"   换个会话跑：--session-id {session_id}-r2")
            return 1

        fresh = [p for p in batch["pairs"]
                 if combo(str(p["model_a"]), str(p["model_b"]),
                          str(p.get("question_id") or "")) not in seen]
        if not fresh:
            print("本批全是判过的组合，已全覆盖，停止。")
            break

        rows = [
            prepare_battle(ctx, p, session_id=batch["session_id"], batch_id=batch["batch_id"])
            for p in fresh
        ]
        judge_batch(ctx, rows, base_url=base_url, api_key=api_key)
        archive.write_batch(batch["batch_id"], rows)
        archive.write_skipped(r for r in rows if not r.get("outcome"))

        results = to_engine_results(rows)
        if not results:
            print("本批全部被跳过，停止（继续跑只会空转）")
            break
        ack = engine.submit_results(batch_id=batch["batch_id"], results=results)
        accepted = int(ack.get("accepted") or len(results))
        done += accepted
        for r in rows:
            if r.get("outcome"):
                seen.add(combo(r["model_a"], r["model_b"], r["task_id"]))
        print(f"批 {batch['batch_id'][:8]} phase={batch['phase']:<14} "
              f"排 {len(rows)} 判 {len(results)} 收 {accepted} 跳 {len(rows) - len(results)} "
              f"｜累计 {done}/{target}")

    print(f"\n✅ 共 {done} 场。归档：")
    print(f"   {archive.slim_path}\n   {archive.full_path}\n   {archive.raw_dir}/")
    if archive.skipped_path.exists():
        print(f"   跳过的看 {archive.skipped_path}")
    print(f"出榜跑 build_leaderboard.py（它会校验整池 {', '.join(RULER_KEYS)} 唯一）")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="Stage 3：配对调度 → 裁判判分 → 三层归档")
    ap.add_argument("--models", required=True, help="逗号分隔的模型名，至少 2 个")
    ap.add_argument("--trajectory-dir", action="append", metavar="NAME=PATH",
                    help="覆盖某模型的轨迹目录，默认 arena/out/trajectories/<NAME>")
    ap.add_argument("--task-id", action="append", help="只跑指定 task_id，可重复")
    ap.add_argument("--config", default=str(DEFAULT_CONFIG))
    ap.add_argument("--out", help="输出根目录，默认 arena/out")
    ap.add_argument("--session-id")
    ap.add_argument("--limit", type=int, help="最多跑几场")
    ap.add_argument("--allow-draft", action="store_true", help="放行未过审的草稿 rubric，会在 battles 里打标")
    ap.add_argument("--dry-run", action="store_true", help="只渲染 payload 落盘，不发任何请求")
    ap.add_argument("--selftest-engine", action="store_true", help="合成结果验引擎往返，用临时库")
    args = ap.parse_args()

    models = [m.strip() for m in args.models.split(",") if m.strip()]
    models = list(dict.fromkeys(models))
    if len(models) < 2:
        raise SystemExit("至少要 2 个不同的模型才能组对战")

    if args.selftest_engine:
        return cmd_selftest_engine(args, models)
    if args.dry_run:
        return cmd_dry_run(args, models)
    return cmd_run(args, models)


if __name__ == "__main__":
    raise SystemExit(main())
