# 评测沙箱镜像（OpenCode harness）

把 OpenCode 烘进腾讯云 e2b 自定义镜像，创建沙箱即得到一个 harness 完全固定、只等注入模型端点的评测环境。

---

## 交接说明（执行者从这里开始）

**你的任务：**产出一个可用的评测沙箱镜像，验收标准是 `python create_eval_sandbox.py` 四级冒烟全绿。

**动手前需要先拿到的东西**（参考《腾讯云e2b沙箱使用简易教程》，本目录外）：

| 需要什么 | 从哪拿 |
|---|---|
| `E2B_API_KEY`、`E2B_DOMAIN` | 私信 @pyx 或 @ysy |
| 腾讯云沙箱控制台权限 | @冯自成、@杨随云 |
| 镜像仓库账号密码（`TCR_USERNAME`/`TCR_PASSWORD`） | 教程「编译镜像并推送」章节 |
| e2b `template` ID | 控制台，或复用 `0812-e2b-test/.env` 里已有的 |
| 内网模型网关地址与 key | 需向本项目负责人确认（`EVAL_LLM_BASE_URL` / `EVAL_LLM_API_KEY`） |
| pingce 开发机访问权限 | 做镜像预热用，见教程「镜像预热」 |

**环境要求：**一台联网的 Linux 构建机，装好 docker（要能 `--platform=linux/amd64` 构建）和 Python + `pip install e2b python-dotenv`。

**执行顺序：**

1. 去 [OpenCode Releases](https://github.com/anomalyco/opencode/releases) 核对当前版本号与 Linux 资产名，更新 `Dockerfile` 的 `ARG OPENCODE_VERSION`。当前默认使用兼容有/无 AVX2 宿主的 `opencode-linux-x64-baseline.tar.gz`；确认宿主支持 AVX2 后，可通过 `OPENCODE_ASSET=opencode-linux-x64.tar.gz` 改用优化版。
2. 填 `opencode.json` 里的 `limit.context`——取本轮所有参评模型的最小公共窗口。
3. `./build_and_push.sh 0.1.0`。脚本内含 `docker run --network none` 断网自检，**自检不过不要推送**。
4. 按教程做镜像预热（pingce 开发机，改 `config.toml` 的 namespace 为 `code-interpreter`）。**这步跳过的话首次创建沙箱必定超时**。
5. 配好 `.env` 后跑 `python create_eval_sandbox.py`。

**做完请回传三样东西：**镜像完整 digest（`image-digest-0.1.0.txt`，要写进评测的版本冻结清单）、冒烟脚本的完整输出、以及实测确认的 `opencode serve` 参数与端口（见文末「未验证项」）。

**遇到问题先看：**文末「三个必须知道的坑」和「未验证项」两节，绝大多数报错都能在里面找到对应。其中沙箱连不上内网模型网关是预期内的最大风险，**建议第一天就单独验证这一条**，不要和镜像构建混在一起排查。

---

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

`run_task_eval.py` 支持两种 `workspace_files` 内容：普通文本继续使用
`{"path":"说明.md","content":"..."}`；PDF、DOCX 等 sidecar 附件使用
`{"path":"附件.pdf","source_path":"task_assets/.../附件.pdf","sha256":"..."}`。
`source_path` 必须是相对于题库 JSON/JSONL 所在目录的安全相对路径。runner 会校验
SHA-256，并通过文件流直接上传到 e2b 工作区，不把二进制内容嵌入 JSONL。
如附件只属于特定轮次，可在对应 turn 增加 `"attachments":["附件.pdf"]`；
runner 会延迟到该轮开始前才把附件写入工作区，并在发送消息时补充附件路径；
原始 `user_message` 字段保持不变，后续轮次仍可继续访问已经注入的附件。

`build_and_push.sh` 里的 `docker run --network none` 自检是最值钱的一步——它在推送之前就把"镜像里还有没有残留外网依赖"这件事验证掉了，比推上去创建沙箱再试错省一个数量级的时间。

## 换模型 = 只改两个环境变量

这是整套设计的落点。镜像不动、`opencode.json` 不动，只改：

```bash
EVAL_LLM_BASE_URL=http://gateway/v1
EVAL_LLM_API_KEY=xxx
# 网关侧按 key 或 header 路由到 MiniCPM / GPT / Qwen
```

如果不同模型的上下文窗口差异大，`limit.context` 也要跟着调——但**要调就所有模型一起调成同一个值**，否则就不是"只换大脑"了。

## 待办

`services/` 目录下的离线搜索服务和 mock MCP 还没实现，`opencode.json` 当前将 `mcp` 置空。这块要等题库 schema v2 和搜索快照库定下来才能写。当前镜像可以先跑通"纯对话 + bash/文件工具"的链路。

## 未验证项

以下几点仍需在腾讯 e2b 环境实测确认：

`opencode serve --hostname 0.0.0.0 --port 39527` 的 CLI 参数已在本地 amd64 镜像中确认存在；仍需确认 e2b 是否按与 envd 相同的规则暴露 39527 端口。

`OPENCODE_MODELS_PATH`、空模型目录和自定义 provider 已通过 `--network none` 下的 `opencode debug config`；最终仍需在可访问模型网关的 e2b 沙箱里跑一次真实 `opencode run`。

沙箱到内网模型网关的连通性。教程提到沙箱访问 cybertron 服务需要专门配置（见「从e2b沙箱连接cybertron服务」），这是整条链路最可能卡住的地方，**建议第一天就单独验证**，不要和镜像构建混在一起排查。

Release 资产名与版本号。2026-08-12 已核对：当前为 `1.18.16`，Linux amd64 资产是 `.tar.gz`；镜像默认使用 `opencode-linux-x64-baseline.tar.gz` 以兼容不支持 AVX2 的宿主。
