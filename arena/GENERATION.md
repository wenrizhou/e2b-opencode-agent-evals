# 批量生成 Agent 轨迹

`gen_trajectories.py` 为每个“模型 × 任务”启动独立的 `sandbox-image/run_task_eval.py`
进程。继续使用已有 OpenCode 执行、脱敏、沙箱回收和超时重试逻辑，不下载运行时依赖。
适用于 Linux 集群；默认配置是 `models.agent4.json` 中的四个模型。

## 离线预览

从仓库根目录执行：

```bash
python3 arena/gen_trajectories.py --dry-run
python3 arena/gen_trajectories.py --models Qwen3.6-35B-A3B --limit 3 --dry-run
```

预览不读取凭证、不写文件、不导入 e2b SDK、不创建沙箱。网关 ID 可以留为 `null`。
`--limit` 是每个模型的题数上限，`--task-id` 可重复指定，`--offset` 在过滤题目后生效。
预览显示选中的完整任务矩阵；实际续跑会再扣除已完成及默认不重跑的失败记录。

## 配置与启动

部署后在 `models.agent4.json` 填入各模型的 `gateway_model_id`，或使用
`--gateway-model NAME=ID` 临时覆盖。`source_model` 和榜单名称不能替代实际网关 ID。
四个模型可以分批部署，通过 `--models` 选取已就绪的模型。

使用 `/opt/conda/envs/e2b-eval/bin/python`，需要现有的 e2b SDK 和 python-dotenv。
环境变量优先，其次依次读取 `--env-file`、`arena/.env`、`sandbox-image/.env`、根目录 `.env`，
已设置的环境变量不会被文件覆盖。沿用现有 e2b 配置，并提供：

- `EVAL_LLM_BASE_URL`、`EVAL_LLM_API_KEY`：参赛模型的网关和凭证。
- `E2B_API_KEY`：云管理凭证，仅保留在宿主机。
- `EVAL_IMAGE`：固定到 `registry/image@sha256:<64位摘要>`，不接受可变 tag。
- `REQUIRE_NETWORK_ISOLATION=1`：需要严格网络隔离时启用；探针失败则不会派发任务。

脚本统一启用 `E2B_MODEL_RELAY=1`、`E2B_VALIDATE_API_KEY=false`、`KEEP_SANDBOX=0`，
模型上游凭证留在宿主机，沙箱只使用本地中继占位凭证。
显式 `--connection-mode direct` 可选择直连，此时参赛模型凭证按 runner 原有规则注入沙箱。
默认仍是 relay。`--smoke-level full` 可执行模型工具调用准入冒烟，默认仍是 env 网络冒烟。
`thinking` 只作实验元数据，不控制服务的推理模式。

本宿主机启动冒烟或批量轨迹前，显式设置以下环境变量；在 tmux 中也应在
运行生成器的 pane 内设置。代理必须赋空值，不能只 `unset`，否则 dotenv
可能重新载入旧代理。该配置解决了宿主机连接沙箱控制通道时的
`tls handshake eof`：

```bash
export http_proxy= https_proxy= HTTP_PROXY= HTTPS_PROXY= ALL_PROXY= all_proxy=
export E2B_DEDICATED_LINE=1
```

### LFM 原生调用文本适配（显式启用）

模型条目可设置 `"tool_adapter_profile": "lfm25"`。当前
`models.lfm2_5_24b_a2b_think_sampling.json` 已启用；其他模型默认关闭。
同时检查实际 `gateway_model_id` 必须属于 LFM2/LFM2.5；不根据实验显示名称启用。
只支持 OpenCode、OpenAI-compatible 协议及 `--connection-mode relay`，
错误配置在创建沙箱前拒绝。批次会逐模型覆盖 `EVAL_TOOL_ADAPTER_PROFILE`，
避免 LFM 开关被 Qwen、MiniCPM 等模型继承。单独使用 runner 时可设置
`EVAL_TOOL_ADAPTER_PROFILE=lfm25`、`E2B_MODEL_RELAY=1` 和真实的 `EVAL_LLM_MODEL`。

适配器先保留原生 `tool_calls`；仅在没有原生调用时，解析可见正文中独立的
`<|tool_call_start|>...<|tool_call_end|>` 块，排除代码引用与 `<think>` 内容。
完整语法支持单调用或列表、字面量参数及请求实际提供的 read/write/bash 等工具，
按请求中的 JSON schema 验证，bash 别名 execute_bash/execute_shell 映射为 bash。
当前 schema 验证为明确支持的子集，不支持的断言拒绝转换，不忽略校验。
有限恢复仅接受完整外层包装、单 bash/单 command、字符串含真实换行且没有
内部同类引号或反斜杠的情况；保留命令正文，不补写截断命令。
`finish_reason=length`、残缺 sentinel、未知工具或参数错误均不转换。
失败时保留原响应并记录拒绝原因；不重采样、不添加格式提示、不执行命令。

JSON 与缓冲后的 SSE 均转换为标准 `tool_calls`，交由 OpenCode 的原工具流程执行。
已有原生调用不合并文本调用；跨轮相同命令仍允许正常执行。
轨迹 `model_transport.request_audit.tool_adapter` 记录配置版本，
`request_audit.requests[].tool_adapter` 记录来源、修复类型、调用 ID、原正文、
转换结果及前后响应哈希；审计副本沿用已有脱敏规则。
工具最终执行成功与否仍查看原始 `messages[].parts[]` 的工具结果。

此适配改变评测条件：必须使用新的 `--out`，保留旧实验。
profile、适配器源码和实现版本均参与实验记录或续跑身份校验。
无需修改 OpenCode、服务端、沙箱镜像或运行时下载依赖。先进行全工具冒烟和少量题验收：

```bash
python3 arena/gen_trajectories.py \
  --models-file arena/models.lfm2_5_24b_a2b_think_sampling.json \
  --models LFM2.5-24B-A2B-think-sampling \
  --connection-mode relay --smoke-level full --limit 1 \
  --out arena/out/lfm25_tool_adapter_v1/trajectories
```

命令会使用已配置的任务集、凭证、固定镜像及 Python 环境；可加 `--dry-run` 离线预览。

### 按模型配置思考模式

模型清单中的 `extra_body` 支持两类可选参数：

```json
{
  "name": "Qwen3.5-35B-A3B-NoThink",
  "gateway_model_id": "/user/linbiyuan/models/Qwen3.5-35B-A3B",
  "extra_body": {
    "chat_template_kwargs": {"enable_thinking": false}
  }
}
```

也可以为 OpenAI-compatible 请求配置顶层推理强度：

```json
{
  "name": "Qwen3.8-27B-XHigh",
  "gateway_model_id": "qwen3.8-27b",
  "extra_body": {"reasoning_effort": "xhigh"}
}
```

未填写、`null` 或 `{}` 表示不新增或覆盖这些参数，沿用基础配置和模型服务默认行为。
`chat_template_kwargs.enable_thinking` 只接受严格布尔值；`reasoning_effort` 只接受
`minimal`、`low`、`medium`、`high`、`xhigh`。两类参数可按模型单独配置，也可组合使用。
当前不接受其他 `extra_body` 字段，也不接受顶层 `enable_thinking` 或字符串 `"false"`。
参数会写入选中模型的 OpenCode 原生 `options.chat_template_kwargs` 或
`options.reasoningEffort`，覆盖首次推理、工具结果后的继续推理及后续用户轮。每个
runner 子进程都覆盖自己的参数环境，无配置的模型显式使用空对象，避免继承宿主机或其他模型的配置。

需要在发送前强制检查参数时，使用 relay 和 `--require-model-request-params`：

```bash
/opt/conda/envs/e2b-eval/bin/python arena/gen_trajectories.py \
  --models-file /path/to/models.no-think.json --models Qwen3.5-35B-A3B-NoThink \
  --connection-mode relay --require-model-request-params --smoke-level full \
  --limit 1 --out arena/out/qwen35-no-think-validation
```

该选项要求每个选中模型都有非空 `extra_body`。中继原样转发符合配置的请求，
缺参、类型错误或值冲突时拒绝发送，并在轨迹 `model_transport.request_audit` 中记录。
生成器会复核审计后再发布成功轨迹。直连模式保留 OpenCode 原生参数透传，
无法使用这一发送前阻断选项；需要通过独立抓取实际请求检查服务行为。
API 参数和响应可以确认服务的非思考模式，不能证明模型内部没有额外计算。

填好凭证和实际模型 ID 后，例如先运行一个模型的三道题：

```bash
/opt/conda/envs/e2b-eval/bin/python arena/gen_trajectories.py \
  --models Qwen3.6-35B-A3B \
  --limit 3 \
  --concurrency 1 \
  --out arena/out/agent4-v1/trajectories
```

确认小批量结果后，四个模型都已配置时可运行全量：

```bash
/opt/conda/envs/e2b-eval/bin/python arena/gen_trajectories.py \
  --concurrency 4 --per-model-concurrency 1 \
  --out arena/out/agent4-v1/trajectories
```

并发默认均为 1，需要按实际沙箱配额和模型服务负载调整。
每个有待运行任务的批次先顺序执行已有冒烟，再派发任务。默认 `SMOKE_LEVEL=env`
执行一次；选择 `--smoke-level full` 则逐模型使用各自参数执行，计入运行成本。
网络探针结果保存在批次 preflight 日志中；
平台未强制隔离时日志会保留警告，严格隔离模式则阻止运行。
该探针不替代各模型的 `SMOKE_LEVEL=full` 工具调用准入检查。

## 归档与续跑

```text
<out>/
  <model>/generation_manifest.json
  <model>/<task_id>__YYYYMMDD_HHMMSS.trajectory.json
  <model>/<task_id>__YYYYMMDD_HHMMSS.failure.json
  .generation/manifest.json
  .generation/preflight_<id>.log
  .generation/batch_<id>.json
  .generation/attempts/<model>/<task_id>/<attempt_id>/
    request.json / result.json / batch_summary_*.json
    原始 trajectory、failure、run.log、artifacts、snapshots
```

模型目录只发布已校验的最终成功或失败记录，文件内容保持 runner 原样，文件名适配
`run_arena.py` 的现有索引。即使成功来自 runner 的 `__retry1`，也能被正常索引。
产物和快照引用仍指向原始尝试目录；迁移时保留整个输出目录及原有引用根路径。
脱敏失败和输出身份不符的记录不会作为成功轨迹发布；结果摘要会报告其状态。

相同命令可续跑。成功默认跳过；已记录失败也默认跳过，避免反复运行改变采样口径。
明确需要重跑失败任务时增加 `--retry-failed`，旧记录和原始产物仍保留。
已有 runner 的首次超时整题重跑一次、重跑每轮 600 秒的策略保持不变；外层不自动追加重试。
`--turn-wait` 默认 300 秒，只设置首次运行的每轮超时，属于实验配置。

题集文件、附件内容、runner/中继/OpenCode 配置、镜像、超时、已登记模型映射、
每个模型的有效 `extra_body` 和严格检查开关会写入 manifest。
同一输出目录内如检测到变化，会拒绝续跑，应另开实验目录。可以改变本次选取的模型、
任务子集和并发，逐步补齐同一版本。未经生成器登记的旧轨迹不会被自动接纳，
默认目录已有手工试跑数据时，应使用上述新 `--out` 路径。

用户明确要求同一模型重新部署后续跑到原目录时，可显式登记端点变更：

```bash
EVAL_LLM_BASE_URL=https://new-deployment.example/v1 python3 arena/gen_trajectories.py \
  --models-file /path/to/models.json --models MODEL \
  --redeploy-from MODEL=https://previous-deployment.example/v1 \
  --out /path/to/existing/trajectories
```

`--redeploy-from` 必须匹配该模型当前登记的旧地址；模型 ID、思考参数、镜像、
题库、runner 和其他冻结配置仍须完全一致。原 manifest 和轨迹保持不变，地址变更追加到
`.generation/redeployments/<model>/`，新尝试的 `request.json` 同时记录实际端点。
重复执行同一命令可续跑，不会重复登记同一变更。仅允许已核对的旧生成器版本迁移到
本次增加部署登记能力的版本，并在 `.generation/coordinator_versions/` 留下记录；
这不会放宽 runner 或其他代码指纹检查。相同模型 ID 不足以证明新部署的权重和服务配置
与历史部署相同，比较结果时仍应说明部署变更。

每个输出目录有独占锁，避免两个调度器重复派发；子进程持有同一锁直到退出。
Ctrl+C/SIGTERM 停止派发并向在跑的 runner 发送 SIGINT，让其执行原有清理逻辑。
完成但尚未发布的子进程结果会在续跑时恢复。云端异常或强制终止导致的沙箱遗留，
仍需结合 e2b 平台状态检查，不能只根据本地进程退出推断回收成功。

退出码：全部成功（包括复用成功）为 `0`，存在失败为 `1`，配置或前置条件失败为 `2`，
正常响应中断为 `130`。控制台不转发原始子进程输出，诊断使用 runner 已脱敏的日志。
配置变更或显式重跑失败任务会影响与历史数据的可比性，应在实验说明中记录。
思考开关或连接模式变化属于新的实验条件，需要新的 `--out` 目录；
同一配置续跑和 runner 的 300/600 秒超时重试均保留原参数。

传给 Arena 时指定模型目录，例如：

```bash
/opt/conda/envs/e2b-arena/bin/python arena/run_arena.py \
  --models Qwen3.6-35B-A3B,Qwen3.5-35B-A3B \
  --trajectory-dir Qwen3.6-35B-A3B=arena/out/agent4-v1/trajectories/Qwen3.6-35B-A3B \
  --trajectory-dir Qwen3.5-35B-A3B=arena/out/agent4-v1/trajectories/Qwen3.5-35B-A3B \
  --dry-run --limit 3
```

138 条 rubric 已于 2026-09-20 按用户确认标记为已审核，上例只预览判分输入。
判分模板仍需按实验口径冻结。判分后的出榜命令见 [LEADERBOARD.md](LEADERBOARD.md)，
已有轨迹无需为了新增出榜脚本而重新生成。

## 离线验证

```bash
/opt/conda/envs/e2b-eval/bin/python -m unittest discover -s arena/tests -v
```

测试使用真实本地子进程模拟 runner 的输入输出，网络冒烟被替换为离线结果。
它们验证调度、失败保留、恢复、配置漂移、三态参数隔离和请求审计归档，
不代表已通过 e2b 在线集成验证。在线验收应经本入口对各模型运行真实多轮工具任务，
检查每次上游请求的嵌套布尔值、工具产物和原始响应；缺失 reasoning usage 应记录为未知。
