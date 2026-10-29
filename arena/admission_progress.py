"""Read admission outputs without importing the pipeline or calling services."""
import argparse
from collections import Counter
from datetime import datetime
import fcntl
import json
from pathlib import Path
import sys
import time


STAGES = dict(generation="轨迹生成", selection="轨迹校验与选择", battles="新增对战",
              leaderboard="全榜评分", metrics="详细指标", html="榜单页面", report="评测报告")
STATUS = dict(complete="完成", running="进行中", pending="待补齐", error="错误",
              interrupted="已中断", waiting="等待", skipped="已跳过")


def read_json(path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default
    except ValueError:
        raise ValueError("无法解析 JSON 文件：" + path.name) from None


def read_rows(path):
    if not path.exists():
        return []
    rows = []
    with path.open("rb") as stream:
        for line in stream:
            # Appenders may be in the middle of writing the last record.
            if not line.endswith(b"\n"):
                break
            if line.strip():
                try:
                    rows.append(json.loads(line))
                except ValueError:
                    raise ValueError("无法解析 JSONL 文件：" + path.name) from None
    return rows


def writer_active(path):
    try:
        with path.open("r") as stream:
            try:
                fcntl.flock(stream, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                return True
            fcntl.flock(stream, fcntl.LOCK_UN)
    except FileNotFoundError:
        pass
    return False


def estimate(timestamps, remaining, now):
    """Use recent judge completion intervals, excluding deterministic routing."""
    if remaining == 0:
        return None, 0
    samples = sorted(timestamps)[-61:]
    # Old cache entries before a long pause do not describe the resumed run.
    for idx in range(len(samples) - 1, 0, -1):
        if samples[idx] - samples[idx - 1] > 300:
            samples = samples[idx:]
            break
    if len(samples) < 10 or now - samples[-1] > 300:
        return None, None
    elapsed = max(now, samples[-1]) - samples[0]
    if elapsed < 30:
        return None, None
    rate = (len(samples) - 1) / elapsed
    return rate * 60, remaining / rate


def battle_progress(out, now):
    directory = out / "incremental"
    schedule = read_json(directory / "schedule.json")
    if schedule is None:
        return None
    scheduled = {item["uid"]: item for item in schedule}
    records, timestamps, times = {}, [], []
    pairs = Counter(tuple(sorted((item["model_a"], item["model_b"]))) for item in schedule)
    completed_pairs = Counter()
    for uid, item in scheduled.items():
        path = directory / "results" / (uid + ".json")
        row = read_json(path)
        if row is None:
            continue
        if any(row.get(k) != item[k] for k in ("uid", "model_a", "model_b", "task_id")):
            raise ValueError("对战缓存与调度不匹配")
        action = row.get("routing", {}).get("action")
        if action not in {"judge", "auto", "skip"} or (action != "skip" and not row.get("outcome")):
            continue
        records[uid] = action
        stamp = path.stat().st_mtime
        times.append(stamp)
        completed_pairs[tuple(sorted((item["model_a"], item["model_b"])))] += 1
        if action == "judge":
            timestamps.append(stamp)
    failures = {row.get("uid") for row in read_rows(directory / "skipped.jsonl")
                if row.get("uid") in scheduled and row.get("routing", {}).get("action") == "judge_error"}
    failures.difference_update(records)
    counts = Counter(records.values())
    remaining = len(schedule) - len(records)
    rate, eta = estimate(timestamps, remaining, now)
    return dict(total=len(schedule), completed=len(records), remaining=remaining,
                judge=counts["judge"], automatic=counts["auto"], skipped=counts["skip"],
                failed=len(failures), judge_per_minute=rate, eta_seconds=eta,
                last_activity_seconds=max(0, now - max(times)) if times else None,
                pairs=[dict(models=list(pair), completed=completed_pairs[pair], total=total)
                       for pair, total in sorted(pairs.items())])


def metric_progress(out):
    directory = out / "metrics"
    if not directory.exists():
        return None
    plan = read_json(directory / "plan.json")
    jobs = {job["id"]: job for job in plan["jobs"]} if plan else None
    successes, failures, imported = set(), set(), set()
    for row in read_rows(directory / "judgments.jsonl"):
        key = row.get("job_id")
        if not key:
            continue
        if jobs is not None:
            job = jobs.get(key)
            if (not job or row.get("prompt_sha256") != job.get("prompt_sha256")
                    or row.get("judge_model") != plan["provenance"]["judge_model"]):
                continue
        if row.get("status") == "ok":
            successes.add(key)
            if row.get("imported_from"):
                imported.add(key)
        elif row.get("status") == "error":
            failures.add(key)
    automatic = {key for key, job in (jobs or {}).items() if job["status"] == "automatic"}
    resolved = successes | automatic
    return dict(total=len(jobs) if jobs is not None else None,
                resolved=len(resolved), judgments=len(successes), imported=len(imported),
                automatic=len(automatic), failed=len(failures - resolved))


def analysis_progress(plan, archive, model=None):
    if plan is None or (model is not None and plan["model"] != model):
        return None
    jobs = {job["id"]: job for job in plan["jobs"]}
    successes = {row["job_id"] for row in read_rows(archive) if row.get("status") == "ok"
                 and row.get("job_id") in jobs
                 and row.get("prompt_sha256") == jobs[row["job_id"]]["prompt_sha256"]
                 and row.get("model") == plan["model"]}
    return dict(total=len(jobs), completed=len(successes))


def report_progress(out):
    directory = out / "model_report"
    if not directory.exists():
        return None
    cache = directory / "analysis_cache"
    case_plan = read_json(directory / "category_case_plan.json")
    if case_plan is None:
        case_plan = read_json(cache / "case_plan.json")
    model = case_plan["model"] if case_plan is not None else None
    track_cache = directory / "track_analysis_cache"
    track_plan = read_json(track_cache / "track_plan.json")
    report = read_json(directory / "report.json", {})
    if case_plan is not None and "track_required" in case_plan:
        track_required = case_plan["track_required"]
    else:
        track_required = track_plan is not None or "dimensions" in report
    summary_cache = directory / "summary_analysis_cache" if track_required else cache
    summary_plan = read_json(summary_cache / "summary_plan.json")
    generation = report.get("analysis_generation", {})
    return dict(cases=analysis_progress(case_plan, cache / "analyses.jsonl"),
                track=analysis_progress(track_plan, track_cache / "analyses.jsonl", model) if track_required else None,
                summary=analysis_progress(summary_plan, summary_cache / "analyses.jsonl", model),
                track_required=track_required, status=generation.get("status"))


def snapshot(out, now=None):
    state = read_json(out / "pipeline.json")
    if state is None:
        raise ValueError("输出目录中没有 pipeline.json")
    now = time.time() if now is None else now
    stages = {stage: state.get("stages", {}).get(stage, {}).get("status", "waiting") for stage in STAGES}
    current = next((stage for stage, status in stages.items() if status not in {"complete", "skipped"}), None)
    return dict(time=datetime.fromtimestamp(now).astimezone().isoformat(timespec="seconds"),
                stages=stages, current_stage=current, complete=current is None,
                writer_active=writer_active(out / ".pipeline.lock"), battles=battle_progress(out, now),
                metrics=metric_progress(out), report=report_progress(out))


def duration(seconds):
    minutes = max(1, int((seconds + 59) // 60))
    return f"{minutes // 60} 小时 {minutes % 60} 分钟" if minutes >= 60 else f"{minutes} 分钟"


def render(data):
    stage = data["current_stage"]
    lines = [f"更新时间：{data['time']}",
             "当前阶段：" + (STAGES[stage] + "（" + STATUS.get(data["stages"][stage], data["stages"][stage]) + "）" if stage else "全部完成"),
             "流程：" + " → ".join(f"{label}[{STATUS.get(data['stages'][key], data['stages'][key])}]" for key, label in STAGES.items())]
    if not data["writer_active"] and not data["complete"]:
        lines.append("未检测到运行锁；阶段状态为上次记录，当前可能已停止。")
    battles = data["battles"]
    if battles:
        total = battles["total"]
        percent = 100 * battles["completed"] / total if total else 100
        lines.extend(["", f"新增对战：{battles['completed']}/{total}（{percent:.1f}%），剩余 {battles['remaining']} 个组合",
                      f"judge 已判定 {battles['judge']}；规则自动判定 {battles['automatic']}；跳过 {battles['skipped']}；请求/校验失败待补判 {battles['failed']}"])
        if battles["failed"]:
            lines.append("失败项需要本轮结束后用原 --run 命令续跑；成功结果会复用。")
        for pair in battles["pairs"]:
            lines.append(f"  {' vs '.join(pair['models'])}：{pair['completed']}/{pair['total']}")
        if stage == "battles" and data["writer_active"]:
            if battles["remaining"] == 0:
                lines.append("对战组合已全部落盘，等待阶段汇总。")
            elif battles["eta_seconds"] is not None:
                lines.append(f"近期 judge 落盘速度：{battles['judge_per_minute']:.1f} 场/分钟；对战阶段预计还需约 {duration(battles['eta_seconds'])}")
            else:
                lines.append("对战阶段预计剩余时间：暂无法估算（样本不足或近期无新结果）。")
            if battles["last_activity_seconds"] is not None:
                lines.append(f"最近对战结果：{int(battles['last_activity_seconds'])} 秒前。按提交顺序保存，慢请求可能使计数暂时不变。")
    metrics = data["metrics"]
    if metrics:
        count = f"{metrics['resolved']}/{metrics['total']}" if metrics["total"] is not None else f"{metrics['judgments']} 条成功 judge 记录（总任务数尚未落盘）"
        lines.extend(["", "详细指标：" + count,
                      f"其中复用旧缓存 {metrics['imported']} 条；失败待补判 {metrics['failed']} 项。"])
    report = data["report"]
    if report:
        parts = [("cases", "报告案例分析")]
        if report.get("track_required"):
            parts.append(("track", "报告赛道能力分析"))
        parts.append(("summary", "报告综合分析"))
        for key, label in parts:
            part = report[key]
            lines.append(f"{label}：{part['completed']}/{part['total']}" if part else label + "：尚未开始")
        if report.get("status"):
            lines.append("报告文件状态：" + STATUS.get(report["status"], report["status"]))
    if not data["complete"]:
        lines.append("\n剩余时间仅估算对战阶段；后续指标与报告耗时另计，服务速度、失败补判会影响估算。")
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--watch", action="store_true", help="refresh until pipeline completion; Ctrl+C exits monitor only")
    parser.add_argument("--interval", type=float, default=10, help="refresh interval in seconds (default: 10)")
    parser.add_argument("--json", action="store_true", help="print structured snapshots")
    args = parser.parse_args(argv)
    if not 1 <= args.interval <= 60:
        parser.error("--interval must be between 1 and 60 seconds")
    try:
        while True:
            data = snapshot(args.out)
            if args.watch and not args.json and sys.stdout.isatty():
                print("\033[2J\033[H", end="")
            print(json.dumps(data, ensure_ascii=False) if args.json else render(data), flush=True)
            if not args.watch or data["complete"]:
                return 0
            time.sleep(args.interval)
    except KeyboardInterrupt:
        return 0
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print("progress error: " + type(exc).__name__, file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
