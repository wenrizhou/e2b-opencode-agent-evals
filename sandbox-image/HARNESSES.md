# 切换 harness 生成 Agent 轨迹

`run_task_eval.py --harness` 支持 `opencode`（默认）、`claude-code`、
`codex`、`openhands`、`dsh`。输入仍为 `sandbox_task.v1`，输出仍为
`sandbox_trajectory.v1`。只需要合成轨迹时，到 runner 完成即可，不需要测试脚本、
reward 或 Harbor Task 目录。后续可继续使用本项目的 scoring 和 trajectory_viewer。

## 运行结构

宿主的公共 runner 负责创建 E2B 沙箱、逐轮注入附件、采集工作区快照和脱敏。
每道题使用一个新沙箱；同一道题的所有轮次共享工作区和原生会话。
新 harness 的进程可以逐轮退出，下一轮从持久化会话续接；不会把未来轮次或评分标准
放入当前提示词。不同题目、不同重试之间不共享会话。

四种新 harness 在沙箱内执行，启动前只检查版本。依赖和协议适配器在构建期安装；
缺包或版本不符直接失败，不会在跑题时下载。

Harbor 只作为固定版本的协议转换、DSH provider 配置和轨迹解析依赖，
这里不启动 Harbor Job/Trial、不创建第二层沙箱，也不修改 Harbor 或 UltraEval2。
复用源码固定为 Harbor UE2 分支提交
`3d97c44949bace6fe4add0ea3a980e69d866ee5d`。

固定版本：OpenCode `1.18.16`、Claude Code `2.1.187`、Codex `0.142.1`、
OpenHands `0.56.0`、DSH SDK/runtime `0.1.5rc1`。

## 构建和选择镜像

已有 OpenCode 镜像仍可运行默认 harness。其他四种需要构建扩展镜像。
宿主构建脚本需要 Python 3.12+、Docker，以及含上述提交的本地 Harbor 仓库。

```bash
cd sandbox-image
python3 build_harness_image.py \
  --harbor-repo /path/to/harbor \
  --base-image 'your-registry/opencode@sha256:YOUR_BASE_DIGEST' \
  --tag 'your-registry/agent-eval-harnesses:0.1.0'
```

脚本从指定 commit 导出独立临时构建上下文，不切换或改写 Harbor 工作区。
它只构建和做断网版本检查，不执行镜像推送或云平台注册。
将新镜像按原项目流程推送到 E2B 可访问的 registry 后，用 digest 固定本次实验：

```bash
export EVAL_IMAGE='your-registry/agent-eval-harnesses@sha256:YOUR_DIGEST'
```

镜像保存 `/opt/eval/harness-manifest.json`，包含 harness 版本、Harbor commit、
Python 依赖实际版本和 OpenHands 工具配置。重新构建时传递依赖可能重新解析，
所以实验复现以镜像 digest 和 manifest 为准，不以可变 tag 为准。

## 模型 API 与命令

继续使用现有 `EVAL_LLM_BASE_URL`、`EVAL_LLM_API_KEY`、`EVAL_LLM_MODEL`。
模型名称完整传递，包括组织名或 checkpoint 路径中的斜杠。
Base URL 统一填写以 `/v1` 结尾的 API 地址。

```bash
export EVAL_LLM_BASE_URL='https://your-router.example/v1'
export EVAL_LLM_MODEL='your-model-id'
# EVAL_LLM_API_KEY 从现有未纳入版本管理的环境配置加载。
export EVAL_LLM_PROTOCOL=openai
export E2B_MODEL_RELAY=1

python run_task_eval.py --tasks ../tasks.jsonl \
  --harness codex --limit 1 --turn-wait 600
```

更换 `--harness` 即可切换；也可设置 `EVAL_HARNESS`。
同一输出目录中，只有任务内容、附件内容、模型、端点、镜像和 harness 配置相同
才会跳过已完成结果。旧轨迹没有新的 `run_identity`，首次使用新 runner 时会重跑。

- `EVAL_LLM_PROTOCOL=openai`：上游为 OpenAI Chat Completions。
  Claude Code 经 Harbor 的 Messages → Chat 转换器；Codex 经 Responses → Chat
  转换器；OpenHands 用 LiteLLM 的 openai provider；DSH 用 openai-completions。
- `EVAL_LLM_PROTOCOL=anthropic`：上游为 Anthropic Messages。
  Claude Code 原生调用；Codex 经 Responses → Messages 转换器；OpenHands 用
  LiteLLM 的 anthropic provider；DSH 用 anthropic-messages。
  当前 OpenCode 配置仍只支持 `openai`。
- relay 模式下，真实上游 key 只在宿主使用。沙箱看到占位 key，宿主替换
  Authorization 和 Anthropic 的 x-api-key。协议代理只监听沙箱内回环地址。

新 harness 可用 `EVAL_CONTEXT_LIMIT`（默认 131072）和
`EVAL_MAX_OUTPUT_TOKENS`（默认 32768）配置请求预算。
Codex/OpenHands/DSH 的适配器声明相应窗口；Claude Code 的上下文管理由自身决定，
这里仅设置输出预算，不宣称其窗口被强制改成相同值。
OpenCode 保持原有 `opencode.json` 配置。

## 轨迹与评测

每题输出普通的 `*.trajectory.json`、`*.run.log`、工作区产物和逐轮快照。
失败输出 `*.failure.json`，不会因为有工作区文件就当作执行成功。
新 harness 还输出 `*.harness.json`，保存逐轮原始日志、ATIF、安装 manifest；
这些日志经过公共脱敏器后才写到宿主。

公共消息结构保留助手文本、思考、工具名称、参数、结果、错误和用量。
累计 session 日志只提取当前轮新增部分，避免重复计数。
DSH 的工具事件由本项目补充转换，因为固定 Harbor 分支的转换器仅保存助手文本。
无法解析、没有 Agent 步骤或 Harbor 只生成诊断占位轨迹时，整轮会被标记失败。

使用现有评分入口，无需复制 Harbor verifier：

```bash
python ../scoring/normalize.py results/trajectories/YOUR_RUN.trajectory.json \
  -o results/YOUR_RUN.transcript.v1.json
```

后续打包、rubric 和 judge 操作见 `../scoring/README.md`。
Viewer 继续读取普通 trajectory，原有逐轮快照和标注追加行为保持不变。

切换 harness 会改变提示词、工具和会话压缩策略，应作为独立实验条件记录。
此适配保留现有 E2B 文档/表格工具链；OpenHands 使用 LocalRuntime，
关闭 browsing、Jupyter、MCP、prompt extensions 和 LLM editor。
这不等同于复现 NL2RepoBench 的环境或官方分数，也不能把不同 harness 的成绩
直接归因于模型差异。

## 验证

本地回归测试不创建云资源：

```bash
python3 -m unittest discover -s sandbox-image -p 'test_*.py' -v
python3 -m unittest discover -s trajectory_viewer/tests -v
```

上述命令从项目根目录运行。真实镜像验收从 `sandbox-image` 运行：

```bash
# 保留原有网络隔离和环境探测；严格隔离实验应加 REQUIRE_NETWORK_ISOLATION=1。
SMOKE_LEVEL=env python create_eval_sandbox.py

# 单轮工具调用。
python run_single_turn_eval.py --harness codex --turn-wait 600

# 双轮：工具调用、工作区连续修改、第二轮附件和原生会话记忆。
python smoke_harness.py --harness codex --turn-wait 600
```

对四种新 harness 分别执行双轮冒烟后再跑批。环境探测成功或版本检查成功
不能替代实际模型调用；本地单元测试也不能证明镜像安装、网关协议和原生会话
在目标 E2B 环境中可用。双轮冒烟会真实创建沙箱并调用模型。
