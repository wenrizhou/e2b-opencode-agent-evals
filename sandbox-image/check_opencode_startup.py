#!/usr/bin/env python3
"""在全新 E2B 沙箱中重复检查 OpenCode serve 的启动稳定性。

这个脚本不调用模型、不生成正式轨迹。每轮只做：
1. 创建全新沙箱并同步当前 opencode.json；
2. 启动指定端口的 opencode serve；
3. 分层检查 TCP、HTTP 根路径、/config 和 POST /session；
4. 保存进程、资源、端口与 OpenCode 日志后销毁沙箱。

示例：
    cd sandbox-image
    python3 check_opencode_startup.py --runs 5
"""

from __future__ import annotations

import argparse
import json
import os
import re
import time
import traceback
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Optional

from create_eval_sandbox import DEFAULT_PATH, ROOT, create_sandbox, run
from opencode_runtime_config import selected_model_id, sync_runtime_opencode_config


def serve_envs() -> Dict[str, str]:
    base_url = os.environ.get("EVAL_LLM_BASE_URL", "")
    api_key = os.environ.get("EVAL_LLM_API_KEY", "")
    if not base_url or not api_key:
        raise RuntimeError(
            "需要 EVAL_LLM_BASE_URL 与 EVAL_LLM_API_KEY（见 sandbox-image/.env）"
        )
    return {
        "EVAL_LLM_BASE_URL": base_url,
        "EVAL_LLM_API_KEY": api_key,
        "OPENAI_API_KEY": api_key,
        "OPENCODE_CONFIG": "/opt/opencode/config/opencode.json",
        "OPENCODE_MODELS_PATH": "/opt/opencode/config/models.json",
        "OPENCODE_DISABLE_MODELS_FETCH": "1",
        "OPENCODE_DISABLE_AUTOUPDATE": "1",
        "OPENCODE_DISABLE_SHARE": "1",
        "OPENCODE_DISABLE_APP_PROXY": "1",
        "OPENCODE_DISABLE_DEFAULT_PLUGINS": "1",
        "OPENCODE_DISABLE_LSP_DOWNLOAD": "1",
    }


def compact_result(result: Any, limit: int = 4000) -> Dict[str, Any]:
    stdout = result.stdout or ""
    stderr = result.stderr or ""
    return {
        "exit_code": result.exit_code,
        "stdout": stdout[:limit],
        "stderr": stderr[:limit],
    }


def command_snapshot(sbx, command: str, *, timeout: int = 10) -> Dict[str, Any]:
    return compact_result(run(sbx, command, timeout=timeout))


def tcp_probe(sbx, host: str, port: int, timeout_s: int = 3) -> Dict[str, Any]:
    result = run(
        sbx,
        f"timeout {timeout_s} bash -lc '</dev/tcp/{host}/{port}'",
        timeout=timeout_s + 5,
    )
    return {
        "ok": result.exit_code == 0,
        **compact_result(result, limit=1000),
    }


def http_probe(
    sbx,
    url: str,
    *,
    timeout_s: int = 4,
    method: str = "GET",
    body: Optional[str] = None,
    name: str = "probe",
) -> Dict[str, Any]:
    response_path = f"/tmp/opencode_startup_{name}.body"
    error_path = f"/tmp/opencode_startup_{name}.err"
    body_arg = ""
    if body is not None:
        request_path = f"/tmp/opencode_startup_{name}.request.json"
        sbx.files.write(request_path, body)
        body_arg = f" --data @{request_path}"
    command = (
        f"rm -f {response_path} {error_path}; "
        f"code=$(timeout {timeout_s} curl -sS --connect-timeout 2 "
        f"-X {method} -o {response_path} -w '%{{http_code}}' "
        f"-H 'Content-Type: application/json'{body_arg} {json.dumps(url)} "
        f"2>{error_path}); rc=$?; "
        "printf 'rc=%s http=%s\\n' \"$rc\" \"$code\"; "
        f"printf 'stderr='; head -c 1000 {error_path} 2>/dev/null; echo; "
        f"printf 'body='; head -c 2000 {response_path} 2>/dev/null; echo"
    )
    started = time.monotonic()
    result = run(sbx, command, timeout=timeout_s + 6)
    elapsed = time.monotonic() - started
    text = result.stdout or ""
    match = re.search(r"rc=(\d+) http=([^\s]*)", text)
    rc = int(match.group(1)) if match else None
    status = match.group(2) if match else ""
    return {
        "ok": rc == 0 and status.isdigit() and 100 <= int(status) <= 599,
        "rc": rc,
        "http_status": status,
        "elapsed_s": round(elapsed, 3),
        **compact_result(result, limit=4000),
    }


def collect_diagnostics(sbx, port: int) -> Dict[str, Any]:
    port_hex = f"{port:04X}"
    return {
        "processes": command_snapshot(
            sbx,
            "ps -eo pid,ppid,stat,etime,pcpu,pmem,args | "
            "grep -E '[o]pencode|PID' || true",
        ),
        "port_table": command_snapshot(
            sbx,
            f"grep -i ':{port_hex} ' /proc/net/tcp /proc/net/tcp6 2>/dev/null || true",
        ),
        "resources": command_snapshot(
            sbx,
            "uptime; echo; head -n 12 /proc/meminfo; echo; cat /proc/loadavg",
        ),
        "opencode_log": command_snapshot(
            sbx,
            "tail -n 200 /tmp/opencode_serve.log 2>/dev/null || true",
        ),
        "service_log": command_snapshot(
            sbx,
            "tail -n 100 /tmp/eval-services.log 2>/dev/null || true",
        ),
    }


def check_once(
    run_index: int,
    *,
    port: int,
    wait_s: int,
    probe_timeout_s: int,
    interval_s: int,
    keep_failed: bool,
) -> Dict[str, Any]:
    started_at = datetime.now().astimezone()
    result: Dict[str, Any] = {
        "schema_version": "opencode_startup_check.v1",
        "run_index": run_index,
        "started_at": started_at.isoformat(),
        "port": port,
        "status": "error",
        "attempts": [],
    }
    sbx = None
    try:
        envs = serve_envs()
        sbx = create_sandbox()
        result["sandbox_id"] = getattr(sbx, "sandbox_id", None)

        config_path = ROOT / "opencode.json"
        if config_path.is_file():
            sync_runtime_opencode_config(sbx, config_path, selected_model_id())

        workdir = "/workspace/opencode-startup-check"
        run(sbx, f"mkdir -p {workdir}", timeout=10, check=True)
        base = f"http://127.0.0.1:{port}"
        sbx.commands.run(
            f'export PATH="{DEFAULT_PATH}"; cd {workdir} && '
            f"opencode serve --hostname 127.0.0.1 --port {port} "
            "--print-logs --log-level INFO > /tmp/opencode_serve.log 2>&1",
            user="root",
            envs=envs,
            background=True,
            timeout=0,
        )

        deadline = time.monotonic() + wait_s
        attempt_number = 0
        ready = False
        while time.monotonic() < deadline:
            attempt_number += 1
            time.sleep(interval_s)
            attempt = {
                "attempt": attempt_number,
                "elapsed_s": round(
                    (datetime.now().astimezone() - started_at).total_seconds(), 3
                ),
                "tcp": tcp_probe(sbx, "127.0.0.1", port),
                "root": http_probe(
                    sbx,
                    f"{base}/",
                    timeout_s=probe_timeout_s,
                    name=f"root_{attempt_number}",
                ),
                "config": http_probe(
                    sbx,
                    f"{base}/config",
                    timeout_s=probe_timeout_s,
                    name=f"config_{attempt_number}",
                ),
            }
            result["attempts"].append(attempt)
            config_status = attempt["config"].get("http_status")
            print(
                f"  probe {attempt_number}: tcp={attempt['tcp']['ok']} "
                f"root={attempt['root'].get('http_status') or '-'} "
                f"config={config_status or '-'}",
                flush=True,
            )
            if attempt["config"]["ok"] and config_status == "200":
                ready = True
                break

        if ready:
            result["session_probe"] = http_probe(
                sbx,
                f"{base}/session",
                timeout_s=max(probe_timeout_s, 8),
                method="POST",
                body="{}",
                name="session",
            )
            result["status"] = (
                "ready" if result["session_probe"]["http_status"] == "200" else "session_failed"
            )
        else:
            result["status"] = "config_not_ready"

        result["diagnostics"] = collect_diagnostics(sbx, port)
    except Exception as exc:  # noqa: BLE001
        result["status"] = "error"
        result["error"] = {
            "type": type(exc).__name__,
            "message": str(exc),
            "traceback": traceback.format_exc(),
        }
        if sbx is not None:
            try:
                result["diagnostics"] = collect_diagnostics(sbx, port)
            except Exception as diag_exc:  # noqa: BLE001
                result["diagnostics_error"] = f"{type(diag_exc).__name__}: {diag_exc}"
    finally:
        result["finished_at"] = datetime.now().astimezone().isoformat()
        result["elapsed_s"] = round(
            (datetime.now().astimezone() - started_at).total_seconds(), 3
        )
        if sbx is not None:
            if keep_failed and result.get("status") != "ready":
                result["sandbox_kept"] = True
                print(f"  保留失败 sandbox={result.get('sandbox_id')}", flush=True)
            else:
                try:
                    sbx.kill()
                    result["sandbox_killed"] = True
                except Exception as kill_exc:  # noqa: BLE001
                    result["sandbox_kill_error"] = (
                        f"{type(kill_exc).__name__}: {kill_exc}"
                    )
    return result


def main() -> int:
    ap = argparse.ArgumentParser(
        description="重复创建新沙箱，检查 OpenCode serve 启动稳定性"
    )
    ap.add_argument("--runs", type=int, default=5, help="创建并检查多少个新沙箱")
    ap.add_argument(
        "--port",
        type=int,
        default=int(os.getenv("EVAL_OPENCODE_PORT", "4096")),
    )
    ap.add_argument("--wait", type=int, default=72, help="每个沙箱最长等待秒数")
    ap.add_argument("--probe-timeout", type=int, default=4, help="单次 HTTP 探针超时")
    ap.add_argument("--interval", type=int, default=3, help="探针间隔秒数")
    ap.add_argument(
        "--out",
        default=str(ROOT / "results" / "opencode_startup_checks"),
    )
    ap.add_argument(
        "--keep-failed",
        action="store_true",
        help="保留未就绪的沙箱供人工进入检查；会继续占用沙箱资源",
    )
    args = ap.parse_args()

    if args.runs <= 0:
        ap.error("--runs 必须大于 0")
    if min(args.wait, args.probe_timeout, args.interval) <= 0:
        ap.error("--wait/--probe-timeout/--interval 必须大于 0")

    output_dir = Path(args.out).expanduser().resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    batch_stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    items = []

    for index in range(1, args.runs + 1):
        print(f"\n[{index}/{args.runs}] 创建并检查新 sandbox", flush=True)
        item = check_once(
            index,
            port=args.port,
            wait_s=args.wait,
            probe_timeout_s=args.probe_timeout,
            interval_s=args.interval,
            keep_failed=args.keep_failed,
        )
        items.append(item)
        item_path = output_dir / f"startup_{batch_stamp}_{index:02d}.json"
        item_path.write_text(
            json.dumps(item, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        print(
            f"  status={item['status']} elapsed={item['elapsed_s']}s result={item_path}",
            flush=True,
        )

    ready_count = sum(item.get("status") == "ready" for item in items)
    summary = {
        "schema_version": "opencode_startup_check_summary.v1",
        "created_at": datetime.now().astimezone().isoformat(),
        "runs": args.runs,
        "ready": ready_count,
        "failed": args.runs - ready_count,
        "ready_rate": ready_count / args.runs,
        "items": items,
    }
    summary_path = output_dir / f"startup_summary_{batch_stamp}.json"
    summary_path.write_text(
        json.dumps(summary, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(
        f"\n完成：ready={ready_count}/{args.runs} summary={summary_path}",
        flush=True,
    )
    return 0 if ready_count == args.runs else 1


if __name__ == "__main__":
    raise SystemExit(main())
