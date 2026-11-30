#!/usr/bin/env python
# encoding: utf-8
"""
用自定义镜像创建评测沙箱，并对 OpenCode harness 做冒烟验证。

沿用 0812-e2b-test/test_regular_sandbox.py 的连接方式，
补上教程「网络专线」章节要求的两段式初始化（create 后再 connect）。

用法:
    export EVAL_IMAGE=modelbest.tencentcloudcr.com/code-interpreter/tigan-agent-eval-opencode:0.1.0
    export EVAL_LLM_BASE_URL=http://<内网模型网关>/v1
    export EVAL_LLM_API_KEY=<key>
    python create_eval_sandbox.py
"""

import json
import os
import shlex
import sys
import time
import traceback
from pathlib import Path
from urllib.parse import urlparse

from dotenv import load_dotenv
from e2b import Sandbox
from e2b_model_relay import relay_enabled, require_request_params, start_model_relay_from_env
from lfm_tool_adapter import configured_profile
from opencode_runtime_config import (
    VERIFIED_OPENCODE_VERSION,
    configured_extra_body,
    normalize_extra_body,
    selected_model_id,
    sync_runtime_opencode_config,
    validate_opencode_version,
)

ROOT = Path(__file__).resolve().parent
# 优先读本目录 .env；其次复用仓库根目录 .env（不覆盖已有值）
load_dotenv(ROOT / ".env")
load_dotenv(ROOT.parent / ".env", override=False)

IMAGE = os.getenv(
    "EVAL_IMAGE",
    "modelbest.tencentcloudcr.com/code-interpreter/tigan-agent-eval-opencode:0.1.0",
)
TEMPLATE = os.getenv("E2B_TEMPLATE") or os.getenv("AGS_TEMPLATE") or "sdt-51pop08c"
API_KEY = os.getenv("E2B_API_KEY")
DOMAIN = os.getenv("E2B_DOMAIN")
PROXY = os.getenv("http_proxy") or os.getenv("HTTP_PROXY") or None

# 是否走专线（走专线时 create 不传 proxy，create 后需重新 connect）
USE_DEDICATED_LINE = os.getenv("E2B_DEDICATED_LINE", "0") == "1"
# env: 仅 1-3 级（不依赖模型网关）；full: 四级全跑
SMOKE_LEVEL = os.getenv("SMOKE_LEVEL", "full").strip().lower()
# 评测隔离：默认禁止公网；需要调试外网时设 ALLOW_INTERNET=1
ALLOW_INTERNET = os.getenv("ALLOW_INTERNET", "0") == "1"


def create_sandbox():
    """创建沙箱。资源给 2C4G——1C1G 跑不动 opencode + 本地服务。"""
    configured_profile()  # Validate before creating a cloud sandbox.
    extra_body = configured_extra_body()
    relay_mode = relay_enabled()
    if require_request_params() and (not relay_mode or not extra_body):
        raise ValueError("Strict request parameter validation requires relay mode and nonempty extra_body")
    if extra_body and os.getenv("EVAL_OPENCODE_MODEL", f"openai/{selected_model_id()}") != f"openai/{selected_model_id()}":
        raise ValueError("Thinking configuration conflicts with EVAL_OPENCODE_MODEL")
    relay_port = int(os.getenv("E2B_MODEL_RELAY_PORT", "18080"))
    sandbox_llm_base_url = (
        f"http://127.0.0.1:{relay_port}/v1"
        if relay_mode
        else os.getenv("EVAL_LLM_BASE_URL", "")
    )
    sandbox_llm_api_key = (
        "e2b-local-relay" if relay_mode else os.getenv("EVAL_LLM_API_KEY", "")
    )
    custom_config = {
        "image": IMAGE,
        "imageRegistryType": "enterprise",
        "command": ["/bin/sh", "-c"],
        # 注意：这里指向我们的启动脚本，它会拉起后台服务后 exec envd
        "args": ["/opt/eval/start-services.sh"],
        "resources": {"cpu": "2", "memory": "4Gi"},
    }

    kwargs = dict(
        timeout=3600,
        api_key=API_KEY,
        template=TEMPLATE,
        metadata={"x-custom-config": json.dumps(custom_config)},
        allow_internet_access=ALLOW_INTERNET,
        envs={
            # e2b commands.run 不继承镜像 ENV PATH；通过沙箱级 envs 补齐
            "PATH": "/opt/opencode/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
            "OPENCODE_CONFIG": "/opt/opencode/config/opencode.json",
            "OPENCODE_MODELS_PATH": "/opt/opencode/config/models.json",
            "OPENCODE_DISABLE_MODELS_FETCH": "1",
            "OPENCODE_DISABLE_AUTOUPDATE": "1",
            "OPENCODE_DISABLE_SHARE": "1",
            "OPENCODE_DISABLE_APP_PROXY": "1",
            "OPENCODE_DISABLE_DEFAULT_PLUGINS": "1",
            "OPENCODE_DISABLE_LSP_DOWNLOAD": "1",
            "EVAL_OPENCODE_SERVE": os.getenv("EVAL_OPENCODE_SERVE", "0"),
            "EVAL_LLM_BASE_URL": sandbox_llm_base_url,
            "EVAL_LLM_API_KEY": sandbox_llm_api_key,
            "EVAL_LLM_EXTRA_BODY": json.dumps(extra_body, separators=(",", ":")),
            "EVAL_LLM_REQUIRE_REQUEST_PARAMS": "1" if require_request_params() else "0",
        },
    )
    if DOMAIN:
        kwargs["domain"] = DOMAIN
    if PROXY and not USE_DEDICATED_LINE:
        kwargs["proxy"] = PROXY

    print(f"正在创建 sandbox (image={IMAGE}, allow_internet={ALLOW_INTERNET}) ...")
    t0 = time.time()
    sbx = Sandbox.create(**kwargs)
    print(f"创建成功, sandbox_id={sbx.sandbox_id}, 耗时={time.time() - t0:.2f}s")

    # 教程「网络专线」：走专线时 create 只是拿到 id，
    # 必须再 connect 一次才能重建带正确 sandbox_url 的 envd client
    if USE_DEDICATED_LINE and DOMAIN:
        print("走专线，重新 connect ...")
        sbx = Sandbox.connect(
            sbx.sandbox_id,
            timeout=3600,
            api_key=API_KEY,
            domain=DOMAIN,
            sandbox_url=f"https://49983-{sbx.sandbox_id}.{DOMAIN}",
        )
    return sbx


# e2b commands.run 不一定继承镜像 Dockerfile 的 ENV PATH；
# 实测传 envs["PATH"] 也可能被覆盖，因此命令里显式 export。
DEFAULT_PATH = "/opt/opencode/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"


def run(sbx, cmd, envs=None, timeout=300, check=False):
    wrapped = f'export PATH="{DEFAULT_PATH}"; {cmd}'
    try:
        r = sbx.commands.run(wrapped, user="root", envs=envs or {}, timeout=timeout)
        return r
    except Exception as e:
        # e2b 对非 0 exit 抛 CommandExitException；冒烟探测常用 || true / test 需吞掉
        if check:
            raise
        class _R:
            exit_code = getattr(e, "exit_code", -1)
            stdout = getattr(e, "stdout", "") or ""
            stderr = f"{type(e).__name__}: {e}"
        return _R()


def probe_model_gateway(sbx, base, model, llm_envs, extra_body=None):
    """Check sandbox-side DNS and chat connectivity without hiding curl errors."""
    extra = configured_extra_body() if extra_body is None else normalize_extra_body(extra_body)
    hostname = urlparse(base).hostname
    if hostname:
        quoted_hostname = shlex.quote(hostname)
        dns_probe = run(
            sbx,
            f"getent hosts {quoted_hostname} || echo DNS_LOOKUP_FAILED",
            timeout=20,
        )
        print(f"  沙箱 DNS ({hostname}): {(dns_probe.stdout or '').strip() or 'NO_OUTPUT'}")

    proxy_probe = run(
        sbx,
        "python -c 'import os; names=(\"http_proxy\",\"https_proxy\","
        "\"HTTP_PROXY\",\"HTTPS_PROXY\"); "
        "print(\"SANDBOX_PROXY_SET=\" + str(any(os.getenv(name) for name in names)))'",
        envs=llm_envs,
        timeout=20,
    )
    print(f"  {(proxy_probe.stdout or '').strip() or 'SANDBOX_PROXY_SET=UNKNOWN'}")

    request_path = "/tmp/gw_chat_request.json"
    body_path = "/tmp/gw_chat_response.json"
    error_path = "/tmp/gw_chat_error.log"
    sbx.files.write(
        request_path,
        json.dumps(
            {
                "model": model,
                "messages": [{"role": "user", "content": "ping"}],
                "stream": False,
                "max_tokens": 8,
                **extra,
            },
            ensure_ascii=False,
        ),
    )
    quoted_url = shlex.quote(f"{base}/chat/completions")
    chat_probe = run(
        sbx,
        "curl -sS --connect-timeout 10 --max-time 30 "
        f"-o {body_path} -w 'HTTP=%{{http_code}}' "
        f"-X POST {quoted_url} "
        "-H 'Content-Type: application/json' "
        '-H "Authorization: Bearer $EVAL_LLM_API_KEY" '
        f"--data @{request_path} 2>{error_path}; "
        "curl_exit=$?; printf '\\nCURL_EXIT=%s\\n' \"$curl_exit\"; "
        f"printf 'RESPONSE='; head -c 500 {body_path} 2>/dev/null; "
        f"printf '\\nCURL_ERROR='; head -c 500 {error_path} 2>/dev/null; echo",
        envs=llm_envs,
        timeout=50,
    )
    output = (chat_probe.stdout or "").strip()
    if output:
        print("  chat probe:\n    " + output.replace("\n", "\n    "))
    else:
        print(f"  chat probe: NO_OUTPUT ({chat_probe.stderr or 'unknown error'})")

    lines = output.splitlines()
    http_status = next(
        (line.strip().split("=", 1)[1] for line in lines if line.strip().startswith("HTTP=")),
        "000",
    )
    curl_exit = next(
        (
            line.strip().split("=", 1)[1]
            for line in lines
            if line.strip().startswith("CURL_EXIT=")
        ),
        "unknown",
    )
    if curl_exit != "0":
        print(
            "  ❌ E2B 沙箱无法正常访问模型网关；"
            "请检查沙箱 DNS、Cybertron 内网访问配置，以及沙箱到 Router 的网络路径。"
        )
        return False
    if http_status != "200":
        print(
            f"  ❌ 已成功连接模型网关，但网关返回 HTTP {http_status}；"
            "请根据 RESPONSE 检查模型路径、worker 健康状态或请求参数。"
        )
        return False
    return True


def smoke(sbx):
    """四级冒烟：环境 → harness → 网络隔离 → agent 工具调用。"""
    extra_body = configured_extra_body()
    model = selected_model_id()
    model_ref = os.getenv("EVAL_OPENCODE_MODEL", f"openai/{model}")
    if extra_body and model_ref != f"openai/{model}":
        raise ValueError("Thinking configuration conflicts with EVAL_OPENCODE_MODEL")
    llm_envs = {
        "EVAL_LLM_BASE_URL": os.getenv("EVAL_LLM_BASE_URL", ""),
        "EVAL_LLM_API_KEY": os.getenv("EVAL_LLM_API_KEY", ""),
        "OPENCODE_CONFIG": "/opt/opencode/config/opencode.json",
        "OPENCODE_MODELS_PATH": "/opt/opencode/config/models.json",
        "OPENCODE_DISABLE_MODELS_FETCH": "1",
        "OPENCODE_DISABLE_AUTOUPDATE": "1",
        "OPENCODE_DISABLE_SHARE": "1",
        "OPENCODE_DISABLE_APP_PROXY": "1",
        "OPENCODE_DISABLE_DEFAULT_PLUGINS": "1",
        "OPENCODE_DISABLE_LSP_DOWNLOAD": "1",
        "EVAL_LLM_EXTRA_BODY": json.dumps(extra_body, separators=(",", ":")),
    }

    print("\n[1/4] 基础环境")
    # `rg` is useful for diagnostics but is not a harness dependency.  Keep the
    # required checks separate so a minimal image does not fail before OpenCode
    # or the model gateway is tested, and print stderr for actionable failures.
    required_checks = ["uname -m", "python --version"]
    for command in required_checks:
        result = run(sbx, command)
        output = ((result.stdout or "") + (result.stderr or "")).strip()
        print(f"  {command}: exit={result.exit_code} {output}")
        assert result.exit_code == 0, f"基础环境检查失败: {command}: {output}"
    optional_rg = run(sbx, "rg --version")
    rg_output = ((optional_rg.stdout or "") + (optional_rg.stderr or "")).strip()
    if optional_rg.exit_code == 0:
        print(f"  rg --version: {rg_output}")
    else:
        print(f"  rg --version: unavailable (exit={optional_rg.exit_code}) {rg_output}")

    print("\n[2/4] OpenCode 可执行 + 模型目录已离线固化")
    r = run(
        sbx,
        "command -v opencode && opencode --version && "
        "test -s /opt/opencode/config/models.json && echo 'models.json OK'",
        envs=llm_envs,
    )
    print(r.stdout.strip())
    assert r.exit_code == 0, f"opencode 启动失败: {r.stderr}"
    if extra_body:
        version = next(
            (line.strip() for line in r.stdout.splitlines() if line.strip() == VERIFIED_OPENCODE_VERSION),
            "",
        )
        validate_opencode_version(version, extra_body)

    print("\n[3/4] 无外网确认（应当失败才对）")
    r = run(
        sbx,
        "timeout 5 curl -sS -o /dev/null -w '%{http_code}' "
        "https://models.dev/api.json || true",
    )
    network_result = r.stdout.strip()
    print(f"  外网探测结果: {network_result or 'BLOCKED'}")
    if network_result not in ("", "000"):
        # 腾讯云 e2b 实测：allow_internet_access=False / deny_out 均未生效（仍 HTTP 200）。
        # 先记为警告，避免挡住 harness 冒烟；隔离能力需平台侧确认后再改回硬失败。
        print(
            f"  ⚠️ 沙箱仍能访问公网（HTTP {network_result}）。"
            "当前集群似乎未执行 allow_internet_access/deny_out；"
            "离线评测隔离未满足，后续需找 e2b 对接人确认。"
        )
        if os.getenv("REQUIRE_NETWORK_ISOLATION", "0") == "1":
            assert False, (
                f"沙箱仍能访问公网（HTTP {network_result}），不满足评测隔离要求"
            )
    else:
        print("  ✅ 公网不可达")

    if SMOKE_LEVEL in ("env", "harness", "1", "2", "3"):
        print("\n[4/4] 跳过（SMOKE_LEVEL=%s，不依赖模型网关）" % SMOKE_LEVEL)
        print("\n✅ 环境冒烟通过：镜像可启动、OpenCode 可用")
        return True

    print("\n[4/4] agent 循环 + 工具调用")
    # 按当前模型生成运行时配置；默认 DeepSeek 配置和镜像均无需修改。
    local_cfg = ROOT / "opencode.json"
    if local_cfg.is_file():
        sync_runtime_opencode_config(sbx, local_cfg, model, extra_body)
        print(f"  已同步运行时 OpenCode 配置 → 沙箱 (model={model})")
        print(f"  本次模型额外请求参数: {json.dumps(extra_body, sort_keys=True)}")

    model_relay = None
    try:
        if relay_enabled():
            upstream = llm_envs["EVAL_LLM_BASE_URL"]
            model_relay = start_model_relay_from_env(sbx)
            llm_envs = model_relay.client_envs(llm_envs)
            print(f"  使用 E2B 控制通道中继: {llm_envs['EVAL_LLM_BASE_URL']} → {upstream}")

        base = llm_envs["EVAL_LLM_BASE_URL"].rstrip("/")
        print(f"  探测网关: {base}/models (model={model}, opencode={model_ref})")
        probe = run(
            sbx,
            "timeout 20 curl -sS -o /tmp/gw_models.json -w '%{http_code}' "
            f'"{base}/models" -H "Authorization: Bearer $EVAL_LLM_API_KEY" || echo FAIL',
            envs=llm_envs,
            timeout=40,
        )
        print(f"  /models => {probe.stdout.strip()}")
        if "200" not in probe.stdout:
            print("  ⚠️ 网关 /models 未返回 200，继续尝试 chat（部分网关无此端点）")

        if not probe_model_gateway(sbx, base, model, llm_envs, extra_body):
            return False

        # `opencode run` 在该沙箱内核下会卡住；统一走 serve API 记录结构化轨迹。
        prov_id = model_ref.split("/", 1)[0] if "/" in model_ref else "openai"
        ok = drive_via_serve(sbx, llm_envs, prov_id, model)
        if model_relay is not None:
            if extra_body or model_relay.require_params:
                model_relay.wait_until_idle()
            audit = model_relay.request_audit()
            if audit["strict"] and audit["rejected_requests"]:
                print("  严格请求参数校验拒绝了推理请求")
                return False
        return ok
    finally:
        if model_relay is not None:
            model_relay.stop()
            print("  MODEL_REQUEST_AUDIT=" + json.dumps(model_relay.request_audit(), sort_keys=True))
            print(
                f"  中继已停止: requests={model_relay.request_count} "
                f"last_error={model_relay.last_error or 'none'}"
            )


def drive_via_serve(sbx, llm_envs, provider_id, model_id):
    """用 opencode serve 的 HTTP API 驱动一轮 agent：读 m.py → 写 test_m.py。"""
    port = int(os.getenv("EVAL_OPENCODE_PORT", "4096"))
    base = f"http://127.0.0.1:{port}"
    workdir = "/workspace/smoke"

    run(
        sbx,
        f"mkdir -p {workdir} && cd {workdir} && "
        "printf 'def add(a,b):\\n    return a+b\\n' > m.py && rm -f test_m.py",
    )

    # 若已有 serve 在跑先复用，否则后台拉起（工作目录即会话根目录）
    alive = run(sbx, "pgrep -f '[o]pencode serve' >/dev/null && echo yes || echo no")
    if "yes" not in (alive.stdout or ""):
        print(f"  后台启动 opencode serve (127.0.0.1:{port}) …")
        sbx.commands.run(
            f'export PATH="{DEFAULT_PATH}"; cd {workdir} && '
            f"opencode serve --hostname 127.0.0.1 --port {port} "
            "--print-logs --log-level INFO > /tmp/opencode_serve.log 2>&1",
            user="root",
            envs=llm_envs,
            background=True,
            timeout=0,
        )

    # 等 /config 就绪
    ready = False
    for _ in range(24):
        time.sleep(3)
        hp = run(
            sbx,
            f"timeout 4 curl -sS -o /dev/null -w '%{{http_code}}' {base}/config 2>/dev/null || echo 000",
        )
        if (hp.stdout or "").strip() == "200":
            ready = True
            break
    if not ready:
        print("  ❌ opencode serve 未就绪:")
        print(run(sbx, "tail -n 30 /tmp/opencode_serve.log").stdout)
        return False
    print("  serve 就绪，/config = 200")

    # 建会话
    sess = run(
        sbx,
        f"timeout 20 curl -sS -X POST {base}/session "
        "-H 'Content-Type: application/json' -d '{}'",
        timeout=40,
    )
    try:
        sid = json.loads((sess.stdout or "").strip().splitlines()[0])["id"]
    except Exception:
        print("  ❌ 建会话失败:", (sess.stdout or "")[:300], (sess.stderr or "")[:200])
        return False
    print(f"  会话 id = {sid}")

    prompt = (
        "Read the file m.py in the current directory, then create a new file "
        "test_m.py containing a pytest unit test for the add function. "
        "Use your tools to read and write files."
    )
    body = json.dumps(
        {
            "model": {"providerID": provider_id, "modelID": model_id},
            "parts": [{"type": "text", "text": prompt}],
        }
    )
    sbx.files.write("/tmp/eval_msg.json", body)

    # 后台发消息（同步接口可能长跑），轮询产物 + 会话消息
    print("  发送任务消息，驱动 agent …")
    sbx.commands.run(
        f'export PATH="{DEFAULT_PATH}"; cd {workdir} && '
        f"timeout 300 curl -sS -X POST {base}/session/{sid}/message "
        "-H 'Content-Type: application/json' --data @/tmp/eval_msg.json "
        "> /tmp/eval_msg_resp.json 2> /tmp/eval_msg_err.log",
        user="root",
        background=True,
        timeout=0,
    )

    deadline = time.time() + int(os.getenv("OPENCODE_SMOKE_WAIT", "300"))
    started = time.time()
    produced = False
    while time.time() < deadline:
        time.sleep(8)
        st = run(
            sbx,
            f"test -s {workdir}/test_m.py && echo HAS_FILE || echo NO_FILE; "
            "test -s /tmp/eval_msg_resp.json && echo RESP_DONE || echo RESP_RUN; "
            f"timeout 8 curl -sS {base}/session/{sid}/message 2>/dev/null | "
            "python3 -c 'import sys,json;d=json.load(sys.stdin);"
            "ps=[p for m in d for p in m.get(\"parts\",[])];"
            "print(\"tools=\",[p.get(\"tool\") for p in ps if p.get(\"type\")==\"tool\"])' 2>/dev/null || true",
            timeout=40,
        )
        out = st.stdout or ""
        print(f"  poll t+{int(time.time() - started)}s: {out.strip()[:200]}")
        if "HAS_FILE" in out and "RESP_DONE" in out:
            produced = True
            break
        if "HAS_FILE" in out:
            produced = True
        elif "RESP_DONE" in out:
            print("  agent 请求已结束但没有生成文件，提前输出诊断信息。")
            break

    r2 = run(
        sbx,
        f"ls -l {workdir}/; echo ---FILE---; cat {workdir}/test_m.py 2>&1 | head -40; "
        "echo ---RESP---; head -c 1200 /tmp/eval_msg_resp.json 2>/dev/null; "
        "echo; echo ---ERR---; head -c 300 /tmp/eval_msg_err.log 2>/dev/null",
        timeout=60,
    )
    print("\n工作区/响应:\n" + (r2.stdout or ""))

    check = run(sbx, f"test -s {workdir}/test_m.py && echo HAS_FILE || echo NO_FILE")
    if "HAS_FILE" in (check.stdout or "") or produced:
        print("\n✅ 全部通过：agent 经 serve API 调用工具(read/write)并写出了文件")
        return True

    print(
        "\n❌ agent 没有产出文件。\n"
        "   常见原因：网关不可达 / model id 不匹配 / tool_call 未启用。\n"
        "   注意：务必用 serve+API 驱动，`opencode run` 子命令在该环境会卡死。"
    )
    return False


def main():
    print(f"E2B_DOMAIN={DOMAIN}")
    print(f"E2B_API_KEY set={bool(API_KEY)}")
    print(f"template={TEMPLATE}")
    print(f"image={IMAGE}")
    print(f"dedicated_line={USE_DEDICATED_LINE}")
    print(f"smoke_level={SMOKE_LEVEL}")
    print(f"allow_internet={ALLOW_INTERNET}")
    print(f"proxy_set={bool(PROXY)}")

    missing = [
        name
        for name, value in (
            ("E2B_API_KEY", API_KEY),
        )
        if not value
    ]
    if SMOKE_LEVEL not in ("env", "harness", "1", "2", "3"):
        missing.extend(
            name
            for name, value in (
                ("EVAL_LLM_BASE_URL", os.getenv("EVAL_LLM_BASE_URL")),
                ("EVAL_LLM_API_KEY", os.getenv("EVAL_LLM_API_KEY")),
            )
            if not value
        )
    if missing:
        print(f"缺少必需环境变量: {', '.join(missing)}")
        return 2

    sbx = None
    try:
        extra_body = configured_extra_body()
        if require_request_params() and (not relay_enabled() or not extra_body):
            raise ValueError("Strict request parameter validation requires relay mode and nonempty extra_body")
        sbx = create_sandbox()
        ok = smoke(sbx)
        return 0 if ok else 1
    except Exception as e:
        print(traceback.format_exc())
        print(f"出错: {type(e).__name__}: {e}")
        return 1
    finally:
        if sbx:
            if os.getenv("KEEP_SANDBOX") == "1":
                print(f"\n保留沙箱以便调试: {sbx.sandbox_id}")
            else:
                print(f"\n正在 kill sandbox {sbx.sandbox_id} ...")
                sbx.kill()
                print("已 kill")


if __name__ == "__main__":
    sys.exit(main())
