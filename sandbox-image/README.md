# 评测沙箱镜像（OpenCode harness）

把 OpenCode 烘进腾讯云 e2b 自定义镜像，创建沙箱即得到一个 harness 完全固定、只等注入模型端点的评测环境。

______________________________________________________________________

## 交接说明（执行者从这里开始）

\*\*你的任务：\*\*产出一个可用的评测沙箱镜像，验收标准是 `python create_eval_sandbox.py` 四级冒烟全绿。

**动手前需要先拿到的东西**（参考 `docs/腾讯云e2b沙箱使用简易教程.md`）：

| 需要什么 | 从哪拿 |
|---|---|
| `E2B_API_KEY`、`E2B_DOMAIN` | 私信 @pyx 或 @ysy |
| 腾讯云沙箱控制台权限 | @冯自成、@杨随云 |
| 镜像仓库账号密码（`TCR_USERNAME`/`TCR_PASSWORD`） | 教程「编译镜像并推送」章节 |
| e2b `template` ID | 控制台，或复用 `0812-e2b-test/.env` 里已有的 |
| 内网模型网关地址与 key | 需向本项目负责人确认（`EVAL_LLM_BASE_URL` / `EVAL_LLM_API_KEY`） |
| pingce 开发机访问权限 | 做镜像预热用，见教程「镜像预热」 |

\*\*环境要求：\*\*一台联网的 Linux 构建机，装好 docker（要能 `--platform=linux/amd64` 构建）和 Python + `pip install e2b python-dotenv`。

**执行顺序：**

1. 去 [OpenCode Releases](https://github.com/anomalyco/opencode/releases) 核对当前版本号与 Linux 资产名，更新 `Dockerfile` 的 `ARG OPENCODE_VERSION`。当前默认使用兼容有/无 AVX2 宿主的 `opencode-linux-x64-baseline.tar.gz`；确认宿主支持 AVX2 后，可通过 `OPENCODE_ASSET=opencode-linux-x64.tar.gz` 改用优化版。
2. 填 `opencode.json` 里的 `limit.context`——取本轮所有参评模型的最小公共窗口。
3. `./build_and_push.sh 0.1.0`。脚本内含 `docker run --network none` 断网自检，**自检不过不要推送**。
4. 按教程做镜像预热（pingce 开发机，改 `config.toml` 的 namespace 为 `code-interpreter`）。**这步跳过的话首次创建沙箱必定超时**。
5. 配好 `.env` 后跑 `python create_eval_sandbox.py`。

\*\*做完请回传三样东西：\*\*镜像完整 digest（`image-digest-0.1.0.txt`，要写进评测的版本冻结清单）、冒烟脚本的完整输出、以及实测确认的 `opencode serve` 参数与端口（见文末「未验证项」）。

\*\*遇到问题先看：\*\*文末「三个必须知道的坑」和「未验证项」两节，绝大多数报错都能在里面找到对应。其中沙箱连不上内网模型网关是预期内的最大风险，**建议第一天就单独验证这一条**，不要和镜像构建混在一起排查。

______________________________________________________________________

## 为什么是烘镜像而不是装服务器

harness 必须和 agent 跑在同一个隔离环境里——它要用沙箱的文件系统、要执行沙箱里的命令。装在调度服务器上再想办法送进沙箱，等于把冻结对象拆成两半，版本管理会失控。烘进镜像后，**镜像 digest 就是 harness 版本的唯一标识**，天然满足方案里的冻结要求。

另一个好处：**docker build 机器是联网的**。原先"硬盘搬运"方案里最麻烦的离线预下载，现在全部变成 build 阶段的 `RUN wget`。真正断网的只是沙箱运行时，而那时该下的东西已经在镜像层里了。

## 文件说明

```
sandbox-image/
├── .dockerignore           排除本地密钥与构建产物
├── .env.example            冒烟验证所需环境变量模板
├── Dockerfile              镜像定义，OpenCode 版本在 ARG 里冻结
├── requirements.txt        沙箱内 Python 依赖
├── opencode.json           harness 配置：模型端点 / 工具集 / MCP
├── start-services.sh       启动脚本：后台起服务 → 前台 exec envd
├── build_and_push.sh       构建 + 断网自检 + 推送 + 记录 digest
├── create_eval_sandbox.py  创建沙箱并做四级冒烟验证
└── services/               离线搜索与 mock MCP（待实现，当前不复制进镜像）
```

## 三个必须知道的坑

**坑 1 · models.dev。** OpenCode 默认会去公网拉模型元数据。沙箱断网时可能报 `Failed to fetch models.dev`。本镜像只使用显式定义的内部 provider，因此固化一个有效的空模型目录，并同时设置 `OPENCODE_MODELS_PATH` 与 `OPENCODE_DISABLE_MODELS_FETCH=1`，构建和运行都不再依赖 models.dev。

**坑 2 · `tool_call: true` 必须手写。** 自定义 provider 的模型不在 models.dev 目录里，OpenCode 无从知道它支不支持工具调用。不写这一项，**agent 循环会静默退化成纯聊天**——现象是"模型明明会用工具就是不调"，日志里也没有报错，极难排查。`limit.context` 同理，建议取本轮所有参评模型的最小公共窗口，让各模型面对相同的上下文压缩压力。

**坑 3 · ripgrep 和 LSP 是"用到才下载"。** 所以镜像里 `opencode --version` 跑通不代表没问题。Dockerfile 用 apt 预装 ripgrep；LSP 因为我们的题目以写作/分析为主、非编码，在 `opencode.json` 里设为 `false` 关掉。

## 启动命令的关键约束

e2b 普通沙箱靠 `/mnt/envd` 提供控制通道，**它必须作为前台常驻进程存活**。所以我们的后台服务不能抢占前台，`start-services.sh` 的写法是先 `nohup ... &` 起服务，最后 `exec /mnt/envd -port 49983`。

对应 `x-custom-config` 里：

```json
"command": ["/bin/sh", "-c"],
"args": ["/opt/eval/start-services.sh"]
```

注意这替换了教程里原本的 `["/mnt/envd -port 49983"]`——envd 的启动被挪进脚本末尾了，不是省略了。

## 使用流程

```bash
# 1. 构建、断网自检、推送（联网构建机上）
export TCR_USERNAME=... TCR_PASSWORD=...
./build_and_push.sh 0.1.0

# 2. 预热（必做，否则首次创建沙箱会超时）
#    在 pingce 开发机上，按教程改 config.toml 的 namespace 后：
#    cd /root/tencent_e2b/ags-cookbook/goscripts && go run cmd/precache/main.go

# 3. 冒烟验证（需在能解析 E2B_DOMAIN 的内网机上跑，本机 Mac 通常不通）
export EVAL_IMAGE=modelbest.tencentcloudcr.com/code-interpreter/tigan-agent-eval-opencode:0.1.0
export EVAL_LLM_BASE_URL=http://<内网模型网关>/v1
export EVAL_LLM_API_KEY=<key>
# 若暂时没有模型网关，可先：
# export SMOKE_LEVEL=env
python create_eval_sandbox.py
```

每题及整题超时重试都会创建新沙箱。自 2026-10-23 起，`run_task_eval.py` 初始化
`/workspace/tasks/<task_id>` 时只创建目录、上传题目文件，不再清空目录中的已有内容；
上传仍会覆盖指定的同名文件。任务结束后的沙箱销毁逻辑不变。
这是一次 harness 初始化行为变更，应在后续实验中记录当前代码版本；任务目录原本
为空时预期行为等效，若模板或挂载中已有文件，则与此前清空目录的运行条件不同。
此前已生成的轨迹不受这次代码修改影响。

`run_task_eval.py` 支持两种 `workspace_files` 内容：普通文本继续使用
`{"path":"说明.md","content":"..."}`；PDF、DOCX 等 sidecar 附件使用
`{"path":"附件.pdf","source_path":"task_assets/.../附件.pdf","sha256":"..."}`。
`source_path` 必须是相对于题库 JSON/JSONL 所在目录的安全相对路径。runner 会校验
SHA-256，并通过文件流直接上传到 e2b 工作区，不把二进制内容嵌入 JSONL。
如附件只属于特定轮次，可在对应 turn 增加 `"attachments":["附件.pdf"]`；
runner 会延迟到该轮开始前才把附件写入工作区，并在发送消息时补充附件路径；
原始 `user_message` 字段保持不变，后续轮次仍可继续访问已经注入的附件。

每轮 assistant 完成后，runner 都会扫描工作区并在 `turn_logs[]` 写入该轮的
`workspace_diff`。只有检测到文件新增、修改或删除时，才会保存该轮结束状态的
完整普通文件快照，并在 `workspace_snapshot` 中记录路径、字节数、SHA-256 和
宿主侧副本路径；没有变化时该字段为 `null`，也不会创建对应的快照目录。快照按
`<task_id>__<timestamp>.snapshots/turn_<idx>/` 保存，并排除 `.git` 和非普通文件。
本轮附件会在建立 diff 基线前注入，因此不会被误记为模型创建的文件。

`build_and_push.sh` 里的 `docker run --network none` 自检是最值钱的一步——它在推送之前就把"镜像里还有没有残留外网依赖"这件事验证掉了，比推上去创建沙箱再试错省一个数量级的时间。

## 换模型：默认 DeepSeek，运行时切换任意 OpenAI 兼容模型

北京 job expose 入口的沙箱直连方法、代理/TLS 排障和可复用命令见
[E2B 沙箱直连模型生成轨迹](DIRECT_MODEL_RUNBOOK.md)。该指南记录了
2026-10-12 job `1195199` 的聊天、工具调用与单题四轮成功验证，
并说明如何扩展到全量及记录实验条件；服务是否仍在线需重新探活。

`opencode.json` 始终保留默认的 `deepseek-v4-flash-0731` 配置。冒烟脚本和轨迹
生成器会读取 `EVAL_LLM_MODEL`，将选中的模型自动注册到沙箱内的运行时 OpenCode
配置，同时继承默认模型的 `tool_call` 和上下文限制。整个过程不会修改仓库里的
`opencode.json`，也不需要重新构建镜像。

沿用现有 DeepSeek 网关时，继续使用 `.env` 里的默认配置即可：

```bash
cd sandbox-image
python run_task_eval.py --tasks ../data/05_sidecar_multiturn/tasks.jsonl --limit 1
```

切换到北京 Router 上已部署的模型时，只覆盖本次运行的 API 地址、密钥和模型 ID：

```bash
cd sandbox-image

export EVAL_LLM_BASE_URL=https://beijing-router.modelbest.co/v1
export EVAL_LLM_API_KEY=EMPTY
export EVAL_LLM_MODEL=/user/lvhongya/sft_minicpm5_2.6b_0709_exp_model/minicpm5_2.6b_model.job_771115_sft_think_step_660

# 先确认沙箱能访问 Router，且 OpenCode 能实际调用文件工具。
SMOKE_LEVEL=full python create_eval_sandbox.py

# 再生成一条多轮轨迹。
python run_task_eval.py \
  --tasks ../data/03_workspace_tasks/tool_use_data_personal_education_workspace_tasks_zh.jsonl \
  --limit 1 \
  --turn-wait 900 \
  --out results/job_771115_step_660
```

Router 根据 `EVAL_LLM_MODEL` 的完整字符串定位 worker，因此 `/user/...` 和
`/beijing_ceph/user/...` 不能互换；使用探活返回 HTTP 200 的那个路径。thinking
模型可能需要更大的 `--turn-wait`。普通聊天返回 200 只能证明接口可达，必须通过
完整冒烟确认沙箱到 Router 的网络连通性以及模型自主工具调用能力。

如果不同模型的上下文窗口差异大，应统一调整 `opencode.json` 中默认模型的
`limit.context`；运行时注册的模型会继承这一限制，保证所有参评模型使用相同的
上下文窗口。

### E2B 控制通道模型中继（sandbox 无法直连模型网关时）

当开发机可以访问模型网关，但 E2B sandbox 无法访问时，可启用实验性的控制通道
中继：OpenCode 请求 sandbox 内 `127.0.0.1` 代理；代理将请求写入临时队列；运行
runner 的开发机进程通过 E2B 文件 API 取出请求、调用真实模型网关，再把原始响应
写回 sandbox。上游 API Key 只保留在开发机进程中，不写入 sandbox。

```text
OpenCode → sandbox 本地代理 → E2B 文件控制通道
         → 开发机 runner → beijing-router
```

不启用时仍使用原来的直连模式。启用中继：

```bash
export EVAL_LLM_BASE_URL=https://beijing-router.modelbest.co/v1
export EVAL_LLM_API_KEY=EMPTY
export EVAL_LLM_MODEL=/user/lvhongya/sft_minicpm5_2.6b_0709_exp_model/minicpm5_2.6b_model.job_771115_sft_think_step_660
export E2B_MODEL_RELAY=1

# 中继会缓冲一整次 SSE 响应，thinking 模型需留足上游及单轮超时。
export E2B_MODEL_RELAY_UPSTREAM_TIMEOUT=1800

KEEP_SANDBOX=1 SMOKE_LEVEL=full python create_eval_sandbox.py
```

冒烟通过后生成一条轨迹：

```bash
python run_task_eval.py \
  --tasks ../data/03_workspace_tasks/tool_use_data_personal_education_workspace_tasks_zh.jsonl \
  --limit 1 \
  --turn-wait 2400 \
  --out results/job_771115_step_660_relay
```

中继保留 Router 的 HTTP 状态、响应体以及 `text/event-stream` 数据，OpenAI
`tool_calls` 不经过二次解析。为了适配 E2B 文件控制通道，SSE 会在开发机完整收取后
一次性写回，因此首个 token 延迟会增加。runner 进程必须在整个任务期间持续运行；
runner 退出，中继也随之停止。默认中继只解决网络连通性，不修复工具调用。
LFM2/LFM2.5 可显式启用 `EVAL_TOOL_ADAPTER_PROFILE=lfm25`，在宿主 relay
中把显式 sentinel 调用文本转换成标准 `tool_calls`，再交给 OpenCode 执行。
该开关必须配合真实 LFM 模型 ID、relay 模式、OpenAI-compatible 协议及 OpenCode；
其他模型不能启用。完整范围、有限恢复规则、审计与新实验命令见
[生成文档的 LFM 适配说明](../arena/GENERATION.md#lfm-原生调用文本适配显式启用)。

## 待办

`services/` 目录下的离线搜索服务和 mock MCP 还没实现，`opencode.json` 当前将 `mcp` 置空。这块要等题库 schema v2 和搜索快照库定下来才能写。当前镜像可以先跑通"纯对话 + bash/文件工具"的链路。

## 未验证项

以下几点仍需在腾讯 e2b 环境实测确认：

`opencode serve --hostname 0.0.0.0 --port 39527` 的 CLI 参数已在本地 amd64 镜像中确认存在；仍需确认 e2b 是否按与 envd 相同的规则暴露 39527 端口。

`OPENCODE_MODELS_PATH`、空模型目录和自定义 provider 已通过 `--network none` 下的 `opencode debug config`；最终仍需在可访问模型网关的 e2b 沙箱里跑一次真实 `opencode run`。

沙箱到内网模型网关的连通性。教程提到沙箱访问 cybertron 服务需要专门配置（见「从e2b沙箱连接cybertron服务」），这是整条链路最可能卡住的地方，**建议第一天就单独验证**，不要和镜像构建混在一起排查。

Release 资产名与版本号。2026-08-12 已核对：当前为 `1.18.16`，Linux amd64 资产是 `.tar.gz`；镜像默认使用 `opencode-linux-x64-baseline.tar.gz` 以兼容不支持 AVX2 的宿主。

## 多 harness 入口

轨迹 runner 现支持 `--harness opencode|claude-code|codex|openhands|dsh`，
默认仍为 OpenCode。新镜像构建、模型 API 和双轮验收说明见
[HARNESSES.md](HARNESSES.md)。
