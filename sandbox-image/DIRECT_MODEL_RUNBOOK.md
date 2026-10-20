# E2B 沙箱直连模型生成轨迹

本指南记录 2026-10-12 对部署 job `1195199` 的成功验证，并提供可复用的操作步骤。
当时完成了聊天探活、OpenCode 工具调用冒烟和第一题完整四轮轨迹生成；
没有启动全量 138 题。这是当时的运行记录，不代表服务持续在线。

## 1. 理解两条连接

```text
宿主机上的 Python runner
  └─ E2B API / 控制通道：创建沙箱、执行命令、上传附件、下载轨迹

E2B 沙箱中的 OpenCode
  └─ HTTP 模型接口：北京 job expose 入口 → 部署的模型服务
```

`E2B_MODEL_RELAY=0` 使模型请求从沙箱直接发送到服务。
宿主机依然负责调度和保存结果，但不转发模型请求。

`E2B_DEDICATED_LINE=1` 控制宿主机如何连接 E2B：本仓库会在创建沙箱后，
按指定 `sandbox_url` 再执行一次 `Sandbox.connect()`。它不是模型中继开关。

## 2. 这次成功使用的配置

| 项目 | 实测值 / 含义 |
| --- | --- |
| 部署 job | `1195199` |
| API base URL | `http://modelbest-svc-bj.modelbest.co/beijing/job/1195199/expose/v1` |
| 聊天接口 | base URL 后追加 `/chat/completions` |
| 请求模型 ID | `EVAL_LLM_MODEL=default`，在这个 job 上实测可用 |
| OpenCode 模型引用 | `EVAL_OPENCODE_MODEL=openai/default` |
| 模型接口凭证 | `EVAL_LLM_API_KEY=EMPTY`，该部署接受此占位值 |
| 模型中继 | `E2B_MODEL_RELAY=0` |
| E2B 域名 | `ap-beijing.internal.tencentags.com` |
| E2B 连接方式 | `E2B_DEDICATED_LINE=1` |
| E2B key 兼容设置 | `E2B_VALIDATE_API_KEY=false` |
| 宿主机代理 | 对本次进程清空 `http_proxy/https_proxy/HTTP_PROXY/HTTPS_PROXY/ALL_PROXY/all_proxy` |
| Python 环境 | 仓库根目录 `.venv/bin/python`，当时安装的 E2B SDK 为 `2.39.1` |
| OpenCode | `1.18.16` |
| 上下文 / 输出上限 | `32768 / 8192`，继承现有 `opencode.json` |
| 首次每轮超时 | `--turn-wait 300` |
| 超时重试 | 首次 `EXIT:124` 后用新沙箱整题重跑一次，每轮固定 `600` 秒 |
| 沙箱清理 | `KEEP_SANDBOX=0` |
| 公网设置 | `ALLOW_INTERNET=1`，复现当时的配置；严格隔离未满足 |

固定镜像为历史成功直连批次使用的 digest：

```text
modelbest.tencentcloudcr.com/code-interpreter/tigan-agent-eval-opencode@sha256:f800c8124e6c334a38788145d5cfd4a1e854cbdfa84017f151cba9cc83dabcba
```

沙箱内 `/models` 返回的实际模型 ID 为：

```text
/user/zhouzihan/minicpm5/16a3b/MiniCPM5-15B-A2.5B-1009_job_1154545_step_32000_deepthink_rc260920_rc1
```

`1195199` 是部署任务 ID，上述路径中的 `1154545` 是服务报告的模型来源信息，
不能用来替换接口 URL 中的部署 job。请求中的 `default` 是服务接受的别名。
输出目录沿用的 `MiniCPM5-0913-step32000-deepthink` 也是显示名称，
不应靠目录名推断模型来源；以 `/models` 和实验清单为准。

## 3. 本次如何排障

| 现象 | 实测证据 | 处理方式 |
| --- | --- | --- |
| 沙箱能创建，但基础命令失败 | `Process/Start` 返回 `tls handshake eof`，尚未请求模型 | 排查宿主机到沙箱的控制通道 |
| 仅设置专线仍失败 | 原有代理环境变量仍存在，SDK 请求仍失败 | 对本次进程同时清空代理变量并启用专线 |
| 同一个沙箱地址经代理 TLS 失败，绕过代理可达 | `curl` 经代理失败，绕过代理的 `/health` 返回 HTTP 401；401 说明 TLS/HTTP 已通，缺少鉴权并非健康检查通过 | 随后用带鉴权的 SDK 执行基础命令，退出码为 0 |
| 原始 `model-svc-bx` 模型入口连接超时 | 沙箱 POST 的 `curl` 退出码 28，HTTP 000，TCP 建连约 10 秒超时 | 对照历史成功记录，测试同一 job 的北京入口 |
| 北京入口成功 | `/models`、`/chat/completions` 均 HTTP 200，随后 OpenCode 实际读写文件 | 使用该入口生成单题轨迹 |

原始入口是
`http://model-svc-bx.modelbest.co/paratera_train/job/1195199/expose/v1`。
不能把这次失败推广为该域名永远不可用，也不能假定每个 job 都同时存在于两个集群。
后续以实际部署集群和沙箱内探活结果决定入口。

历史参考包括 [MODEL_DEPLOYMENTS.md](MODEL_DEPLOYMENTS.md)、
本地 `results/data14_beijing_20260922_154643/` 中的成功轨迹，以及此前
job `1165461` 使用北京入口的探活记录。可复用的是连接方法和冻结条件，
不是旧 job 的在线状态。

## 4. 复现：探活、冒烟、单题生成

前提是本机已有可用 Python 环境、E2B 凭证和题库附件。
云管理凭证放在忽略的 `.env` 或 `sandbox-image/.env` 中，
不要把真实 key 写进命令、文档或日志。runner 会读取这些文件；
此操作不下载依赖，也不重建镜像。

以下是完整的单题验证流程。命令在子 shell 中执行，配置只影响本次运行。
输出使用北京时间生成的新目录，避免混入其他实验。

```bash
(
  set -euo pipefail
  cd /user/liuxinhang/projects/e2b-opencode-agent-evals/sandbox-image

  export EVAL_DEPLOY_JOB=1195199
  export E2B_DOMAIN=ap-beijing.internal.tencentags.com
  export E2B_DEDICATED_LINE=1
  export E2B_VALIDATE_API_KEY=false
  export E2B_MODEL_RELAY=0
  export http_proxy= https_proxy= HTTP_PROXY= HTTPS_PROXY= ALL_PROXY= all_proxy=
  export EVAL_IMAGE=modelbest.tencentcloudcr.com/code-interpreter/tigan-agent-eval-opencode@sha256:f800c8124e6c334a38788145d5cfd4a1e854cbdfa84017f151cba9cc83dabcba
  export EVAL_LLM_BASE_URL="http://modelbest-svc-bj.modelbest.co/beijing/job/${EVAL_DEPLOY_JOB}/expose/v1"
  export EVAL_LLM_MODEL=default
  export EVAL_OPENCODE_MODEL=openai/default
  export EVAL_LLM_API_KEY=EMPTY
  export KEEP_SANDBOX=0
  export ALLOW_INTERNET=1
  export OPENCODE_DISABLE_MODELS_FETCH=1

  # 在 E2B 沙箱内请求模型，120 秒是独立聊天探针的总超时。
  ../.venv/bin/python -u - <<'PY'
import json
import os
import shlex

from create_eval_sandbox import create_sandbox, run
from credential_redaction import redact_text

sbx = create_sandbox()
try:
    body = {
        "model": os.environ["EVAL_LLM_MODEL"],
        "messages": [{"role": "user", "content": "hello"}],
        "temperature": 0,
        "stream": False,
    }
    sbx.files.write("/tmp/direct_hello.json", json.dumps(body))
    url = os.environ["EVAL_LLM_BASE_URL"].rstrip("/") + "/chat/completions"
    command = (
        "curl -sS --connect-timeout 10 --max-time 120 -X POST "
        + shlex.quote(url)
        + " -H 'Content-Type: application/json' --data @/tmp/direct_hello.json"
        + " -w '\nHTTP=%{http_code} TOTAL_SECONDS=%{time_total}\n'"
    )
    result = run(sbx, command, timeout=140)
    print(redact_text(result.stdout))
    print(redact_text(result.stderr))
    assert result.exit_code == 0, "sandbox curl failed"
    assert "\nHTTP=200 " in result.stdout, "model HTTP status is not 200"
    response = json.loads(result.stdout.split("\nHTTP=")[0])
    assert response.get("choices"), "invalid chat response"
finally:
    sbx.kill()
PY

  # 完整冒烟会创建另一个沙箱，执行网络探测和真实工具调用。
  SMOKE_LEVEL=full ../.venv/bin/python -u create_eval_sandbox.py

  # 一题包含其全部轮次。新运行默认不覆盖之前的结果。
  EVAL_RUN_STAMP=$(TZ=Asia/Shanghai date +%Y%m%d_%H%M%S)
  EVAL_RUN_OUT="results/data14_minicpm5_job${EVAL_DEPLOY_JOB}_direct_${EVAL_RUN_STAMP}/MiniCPM5-0913-step32000-deepthink"
  ../.venv/bin/python -u run_task_eval.py \
    --tasks ../data/14_final/tasks.jsonl \
    --limit 1 \
    --turn-wait 300 \
    --out "$EVAL_RUN_OUT"
)
```

在子 shell 中先设置环境变量，是为了覆盖本机 `.env` 中的旧模型或代理设置。
这里把代理设为空值而非只做 `unset`，可避免 `load_dotenv()` 再填回旧值。
代理处理只针对当前宿主机进程；不需要修改模型服务、镜像或全局网络配置。

这个 job 的原始探活不要求 Authorization 头。现有 OpenCode 客户端和冒烟脚本
会携带 `Bearer EMPTY`，也已在此次验证中通过。其他服务如果要求真实凭证，
应从本地忽略的环境文件注入，不能照搬 `EMPTY`。

## 5. 为什么还要完整冒烟

HTTP 200 只证明接口能响应。`SMOKE_LEVEL=full` 还会验证镜像环境、
OpenCode 可执行、网络探测，以及通过 `opencode serve` 的 HTTP API
让模型读取 `m.py`、生成 `test_m.py`。查看日志中的工具调用和文件产出，
不能仅凭普通聊天响应判定 agent 可用。

现有独立 `hello` 请求允许 120 秒；完整冒烟内置的 `ping` 探针是 30 秒、
`max_tokens=8`，可能只得到被截断的思考内容。它与正式轨迹每轮 300 秒
不是同一个超时。若失败，先区分 DNS/TCP/TLS 错误、HTTP 错误和生成超时。
不要为了消除超时悄悄改变正式实验条件。

本次使用原有 `opencode_runtime_config.py` 注册 `default`，继承
`tool_call: true`、上下文和输出限制。未改动 LSP、工具权限、提示词或 MCP；
`mcp: {}` 表示没有额外 mock MCP 服务。

`arena/gen_trajectories.py` 默认设置 `E2B_MODEL_RELAY=1`；选择直连需要显式传入
`--connection-mode direct`。仅在外层设置 `E2B_MODEL_RELAY=0` 不会覆盖默认连接模式。
新模型完整接入入口见 [`arena/ADD_MODEL.md`](../arena/ADD_MODEL.md)。

## 6. 扩展到全量、续跑与结果检查

上面完整流程中的生成命令，把 `--limit 1` 改成 `--limit 0` 或删除该参数，
就会运行所选题库中的全部题目。本次题库当时为 138 题，后续应重新读取题库确认。
本指南只记录方法，没有执行全量启动。

若要接着同一次单题验证跑后续题目，沿用该次的 `--out` 路径；
同 task 已有 `*.trajectory.json` 时会跳过。失败题没有成功轨迹，会再次尝试。
不要添加 `--force`，除非明确需要重跑已成功的题目。

换 job、服务模式、镜像或其他实验条件时使用新目录，不把 10 月 10 日
job `1165461` 的 16 条旧轨迹混入新部署结果。

每题成功会保存 `*.trajectory.json`，失败保存 `*.failure.json`，
两者都有 `*.run.log`。每轮有文件变化才会保存 `.snapshots/`，
最终工作区产物保存在 `.artifacts/`。批次结束后才生成 `batch_summary_*.json`；
提前终止可能没有批次摘要，但已写出的完整轨迹不会因此丢失。

检查成功至少包括：JSON 可解析、`run_status=completed`、
`model_transport.type=direct`、`task.turns` 与 `turn_logs` 轮数一致，
并核对 `finishes` 中的模型错误、实际回复和工具状态。
`completed` 是运行完成状态，不等于题目答案正确或质量评分合格。

## 7. 本次结果与实验边界

第一题 `tooluse_daily_info_search_comparison_multiturn_002_zh`：

- 北京时间 2026-10-12 11:06:15 启动，11:09:04 完成最后一轮，11:09:05 写出轨迹并结束批次。
- 四轮全部完成，单次尝试，无整题重试；记录 `bash=6`、`read=1`。
- 完整轨迹的模型错误为空，JSON 完整性和凭证扫描通过。
- 冒烟及单题沙箱已清理，没有留下全量生成进程。

本地证据位于 `results/data14_minicpm5_job1195199_direct_20261012_110053/`：

- `validation_manifest.json`：job、实际模型 ID、端点、镜像 digest、代码哈希、网络及单题结果。
- `preflight.log`：沙箱内 HTTP 请求和完整冒烟输出。
- `run_one_task.sh`：这次单题运行的可复用命令；重跑默认跳过已成功题目。
- `MiniCPM5-0913-step32000-deepthink/`：完整轨迹、run log、批次摘要和工作区产物。

这些生成数据受 `.gitignore` 保护，本文不要求提交或强制添加它们。
当时 Git HEAD 为 `060ef0acedc50f0cb357f3156c994fcf6f58d350`，工作区非干净状态；
使用了已有的共享凭证脱敏改动。仅记录 HEAD 不足以复现，需结合清单中的代码哈希。

比较模型时，固定镜像 digest、harness、题库与附件、提示词、工具、
用户模拟器、公共上下文及超时策略。换部署/入口也需记录，不能只因是同名模型
就假定与旧轨迹完全可比。文档本身不改变任何评测运行条件。

本次公网探测 `https://models.dev/api.json` 返回 HTTP 200，
所以直连和工具调用成功不代表网络隔离合格。若实验要求严格隔离，设置
`REQUIRE_NETWORK_ISOLATION=1` 执行完整冒烟；失败时应先解决隔离前提，
不能关闭检查后仍把该次结果标为严格离线评测。
