# 多轮 Agent 体感 Arena

当前功能与文件职责见 [FILE_GUIDE.md](FILE_GUIDE.md)，区分日常入口、内部模块、历史研究工具、
测试及运行产物。下方标注 2026-09 日期的进度、18 模型规划和“未编写”目录属于历史记录；
当前操作以文件导航及其链接的接入、榜单和报告手册为准。

新模型从已部署服务接入榜单的统一入口：[`add_model.py`](add_model.py)。支持预览、
轨迹生成、增量对战、全榜重算、现有详细指标及自动评测报告，见 [ADD_MODEL.md](ADD_MODEL.md)。

独立分类评测报告使用 [`export_category_report.py`](export_category_report.py)，见
[MODEL_REPORT.md](MODEL_REPORT.md)。配置二级分类后，报告先完成案例与赛道分析，再生成
综合解读；核心结论以整体概括开头，赛道观察融入结论，不另增维度文字章节。
已有案例按精确缓存复用，新增赛道分析及依赖它的综合解读需补充生成；省略
`--run-analysis` 只做离线导出，不会发起模型请求。

> **2026-09-20 小样本链路验证完成**：复用 Qwen3.6 与 DeepSeek 在 3 道相同题上的
> 6 条轨迹，完成真实裁判判分、三层归档和 BT 榜单导出，3 场均判 DeepSeek 获胜。
> 原始 BT 核心未修改；全胜结果的无效置信区间与排名区间已标为不可用，保留原始分数，
> 阻止正式挂牌。32 项 Arena 测试通过。详见
> [验证报告](out/qwen_deepseek_validation_20260920T061548Z/validation.md)和
> [试验榜单](out/qwen_deepseek_validation_20260920T061548Z/leaderboard/leaderboard.md)。
> 本次验证已有轨迹到出榜的流程；批量生成、正式可比性和裁判质量仍需各自验证。

> **2026-09-20 出榜更新**：`build_leaderboard.py` 已实现，复用文本体感 BT 引擎，
> 从已判分的 battles 导出 JSON、CSV 和 Markdown；用法与挂牌条件见
> [LEADERBOARD.md](LEADERBOARD.md)。用户已确认两个模型的部署和轨迹完成，
> 138 条 rubric 按用户确认标记为已审核；无需为出榜重新生成轨迹。

> **2026-09-20 批量生成更新**：`gen_trajectories.py` 已实现，默认读取
> `models.agent4.json` 中的 Qwen3.6-35B-A3B、Qwen3.5-35B-A3B、gemma-4-26B-A4B-it、
> Ling-3.0-tiny。网关 ID 待部署后填写，支持无凭证 `--dry-run`。
> 使用方法、并发、网络检查、归档和续跑规则见 [GENERATION.md](GENERATION.md)。
> 下文的 18 模型配置及“未编写”进度为初始化记录；渲染和判分脚本也已存在。
> 旧 7,200 场预算不能直接作为四模型实验预算。

> **2026-09-20 优先级确认**：先用现有 OpenCode 管线跑通真实轨迹、判分和试验榜。
> 可替换 harness 的方案已记录，暂缓实施；当前缺口、下一步及兼容要求见
> [ROADMAP.md](ROADMAP.md)。下方历史进度不代表当前完成状态。

把 `/beijing/user/guojianfeng/tigan-arena/` 的文本体感榜移植到本项目，**对战单元从「一道题 + 两段回答」
换成「一个 task + A 的整条轨迹 + B 的整条轨迹」**，仍输出四分类，仍用同一个 Bradley-Terry 引擎拟合排名。

- 题集：`data/14_final/tasks.jsonl`，**138 条 / 422 轮**（2026-09-18 两轮清理，148 → 138，
  详见 `out/unsolvable_tasks_A_B.md` + `out/unsolvable_tasks_C_D.md`）
- 参赛：tigan v0 榜上的全部 18 个模型（9 家族 × think/nothink，0.6B–4B）
- 裁判（验证阶段）：`deepseek-v4.1-flash`
- 目标场次：7,200

> **这套榜单和文本体感榜是两把尺子，名次不应该期待一致** —— 一个量「话说得好不好」，
> 一个量「活干得成不成」。这个差异本身就是做这件事的意义。

字段级数据流、全部 schema、三层归档格式见 [SCHEMA.md](SCHEMA.md)。

---

## 当前进度（2026-09-18）

### 已完成

| 项 | 状态 |
|---|---|
| `vendor/arena_plugin/` | ✅ 已从 tigan 逐字节复制，`diff -rq` 校验无差异。含 `LOCAL_CHANGES.patch` + `PROVENANCE.md` |
| `config.json` | ✅ 口径参数已定，含大量「已查清的事实」注释 |
| `models.json` | ⚠️ 18 个模型名已就位，但 `gateway_model_id` **全部为 null**，待用户填 |
| `prompts/` | ✅ 主路径 + no_criteria 两个模板已写，**sha256 尚未冻结** |
| `.env.example` | ✅ 两套凭证已分离 |
| conda 环境 `e2b-arena` | ✅ Python 3.11.15 + 45 个依赖已装完，BT 引擎实测可跑 |

### 未开始

`smoke_models.py` / `gen_trajectories.py` / `render_trajectory.py` / `run_arena.py` / `build_leaderboard.py`
全部尚未编写。

### 阻塞项

**1. rubric 尚未存在（用户表示后续自行补齐）**

`data/14_final/tasks.jsonl` 里**一条 rubric 都没有**。主路径 `criteria_mode: task_rubric` 在 rubric 到位前跑不了。
现存 `data/05_sidecar_multiturn/tasks_with_rubrics_gemini-3.8-flash.jsonl` 有 72 条 LLM 草稿（正好覆盖全部
`tooluse_*`），但是 draft，且合并 14_final 时被判定不用。
生成入口是 `scripts/generate_task_rubrics.py --tasks data/14_final/tasks.jsonl`。

**2. 三件需用户提供的信息**

1. `models.json` 的 18 个 `gateway_model_id`；以及 think/nothink 在网关上是两个 id，还是一个 id + 参数
2. 沙箱并发配额 —— Stage 1 要 115 沙箱·小时，决定墙钟时间
3. `ARENA_JUDGE_BASE_URL` 走哪个端点（tigan 用的是 `https://api.modelverse.cn/v1`）

---

## 目录

```
arena/
├── README.md                 本文件
├── SCHEMA.md                 字段级数据流与全部 schema
├── config.json               口径 + 环境的单一事实来源
├── models.json               18 个参赛模型 → 网关 model_id 映射
├── requirements-arena-full.txt  e2b-arena 环境依赖（45 包，当前装的就是这个）
├── requirements-arena.txt       同上的精简集（15 包，仅跑 BT 时用）
├── .env.example              两套凭证模板（参赛模型 / 裁判，严格分开）
├── vendor/arena_plugin/      打过补丁的 BT + 调度内核（勿改）
├── prompts/
│   ├── judge_traj_pair_v1_with_criteria.md   主路径
│   └── judge_traj_pair_v1_no_criteria.md     仅调试/消融
├── smoke_models.py           Stage 0 模型准入冒烟          [未写]
├── gen_trajectories.py       Stage 1 批量跑 18 × 138       [未写]
├── render_trajectory.py      Stage 2 轨迹 → 裁判可读文本   [未写]
├── run_arena.py              Stage 3 调度 → 裁判 → 提交    [未写]
├── build_leaderboard.py      Stage 4 BT 拟合 → 榜单        [未写]
└── out/                      产物根（gitignore）
    ├── trajectories/<model>/<task_id>.json
    ├── session.sqlite
    ├── raw/  battles/  leaderboards/
    ├── flip_audit.jsonl
    └── skipped.jsonl
```

## 两套解释器

| 用途 | 解释器 | Python | 装了什么 |
|---|---|---|---|
| BT 拟合、调度、裁判 | `/opt/conda/envs/e2b-arena/bin/python` | 3.11.15 | ✅ 45 包（`requirements-arena-full.txt`） |
| 沙箱轨迹生成 | `/opt/conda/envs/e2b-eval/bin/python` | — | e2b SDK 2.50.0 |

刻意分开：BT 那套依赖重，没必要塞进评测环境。

### e2b-arena 环境怎么复现

两份清单都在本目录，**已装的是完整集**（用户后续还要用到 `datasets` 这类包）：

| 文件 | 包数 | 落地体积 | 说明 |
|---|---|---|---|
| `requirements-arena-full.txt` | **45** | ~820MB | 当前环境装的就是这个，版本逐包对齐 tigan 源 venv |
| `requirements-arena.txt` | 15 | ~624MB | 纯跑 BT 的最小集，省掉 datasets 整条链（30 包 / 196MB） |

```bash
export http_proxy=http://whitelist-proxy.cybertron.svc.cluster.local:7891
export https_proxy=http://whitelist-proxy.cybertron.svc.cluster.local:7891
/opt/conda/envs/e2b-arena/bin/pip install \
  -i https://mirrors.tuna.tsinghua.edu.cn/pypi/web/simple \
  -r requirements-arena-full.txt
```

**网络**：集群要走白名单代理 `whitelist-proxy.cybertron.svc.cluster.local:7891`。
清华镜像实测可达（HTTP 200，~15MB/s）；腾讯云、中科大也可达。
**阿里云 / 华为云 / bfsu / `files.pythonhosted.org` 的 TLS 会被掐断**
（`SSL: UNEXPECTED_EOF_WHILE_READING`），别用。

若改用精简集，`arena-rank` 必须单独 `--no-deps` 装 —— 它的 metadata 声明依赖
`datasets`，但源码只 `import jax / jaxtyping / optax / pandas`，`datasets` 仅出现在
3 处 docstring 里；不加 `--no-deps` 会白装 30 个包（pyarrow 一个就 155MB）。

验收（**必须全绿**）：

```bash
cd /user/liuxinhang/projects/e2b-opencode-agent-evals/arena
PYTHONPATH=$PWD/vendor/arena_plugin /opt/conda/envs/e2b-arena/bin/python -c "
import jax, arena_rank
from arena_plugin.engine import ArenaEngine
from arena_plugin.core.scheduler import ScheduleConfig
from arena_plugin.core.scoring import fit_bradley_terry
print('OK | balance_slots =', ScheduleConfig().balance_slots)"
```

- `import arena_rank` **是最关键的一句** —— 缺它时 `fit_bradley_terry` 会**静默返回 None**，
  不报错，直接给出一张空榜。脚本里必须显式检查。
- `import jax` 会打一条 `CUDA-enabled jaxlib is not installed. Falling back to cpu` 的
  WARNING，**这是预期的**。BT 是小规模矩阵运算，CPU 够用，不要去换 CUDA 版 jaxlib。

**没装、也不需要装**：`fastapi` / `uvicorn`（只有 `api.py` / `server.py` 用，我们不起 HTTP
服务，tigan 自己的 venv 里也没装）、`pydantic` / `python-dotenv`（engine 路径不碰）、
`openai` SDK（调裁判用，由 `run_arena.py` 决定）、`sglang` / `torch` 等推理栈（体积大且挑
CUDA 版本，要用时单独装）。

## 两套凭证

| 用途 | 变量 | 是否进沙箱 |
|---|---|---|
| 参赛模型 | `EVAL_LLM_BASE_URL` / `EVAL_LLM_API_KEY` | **是**，注入沙箱 |
| 裁判 | `ARENA_JUDGE_BASE_URL` / `ARENA_JUDGE_API_KEY` | **否**，只在宿主机 |

这是 tigan 没有的区分（tigan 不跑沙箱）。混用等于把宿主机凭证交给被测模型。

---

## 移植边界

**搬了**

1. `vendor/arena_plugin/` 整个目录 —— 必须用打过本地补丁的版本，不能换干净上游
2. `battles_full.jsonl` 的三层归档约定（`raw/*.jsonl.gz` → `battles_full.jsonl` → `battles.jsonl`），`uid` 贯穿三层
3. `config.json` 的口径参数（`engine_config`、`listing_gates`）原样抄
4. 口径纪律：同题库 + 同裁判 + 同冻结 prompt 才可比；prompt sha256 落盘

**没搬**

tigan 的业务脚本（`common.py` 47KB、`run_arena_loop.py` 40KB、`add_model.py` 23KB、`build_report.py` 58KB）。
它们是为「往成熟基底里插新模型 + 版本谱系 + 退役标记 + rehydrate + 漂移对比」设计的；
我们是从零建一个 18 模型冷启动榜，场景不同。调度和 BT 都直接走 `ArenaEngine`。

`scheduling.mix` 那一节也没抄 —— 它描述的是内核默认值，不是运行时注入，抄了只会制造
「改了就生效」的错觉。详见 `config.json` 的 `_scheduling_note`。

---

## 实施顺序

1. ~~建目录 + vendor + config + 装环境~~ ✅ 已完成并验证：`from arena_plugin.engine import ArenaEngine`、
   `import arena_rank`、`fit_bradley_terry` 均可用，`balance_slots = True`
2. `models.json` 映射表填完 + Stage 0 冒烟（18 模型 × 10 task）—— **go/no-go 关口**，出结果后才决定烧不烧那 115 沙箱·小时
3. `render_trajectory.py` + 单测（确定性、A/B 对称截断）。拿 `data/09_eval_trajectories/trajectories_education_20260824_162127_5_with_rubrics.jsonl` 的真实轨迹渲染，人眼过一遍
4. 冻结 judge prompt，记 sha256。先用 3 组真实轨迹手工试判，确认裁判是在比整条轨迹（工具用得对不对、活干没干成），而不是只看最后一句话
5. `run_arena.py` 小跑：`--target 200 --limit-models 4`，验证调度、幂等、归档三层齐全、token 量符合预估
6. Stage 1 全量轨迹生成（最贵，放在脚本全部验证完之后）
7. 全量对战 7,200 场 → `build_leaderboard.py`

## 验证清单

**单元级**

- `render_trajectory.py`：同一轨迹渲染两次逐字节相同；截断规则对 A/B 对称
- 中文 key 映射：构造 3 条人工 battles（A 赢 / B 赢 / 平），`build_leaderboard_rows` 的 `N_vote_i` 与胜负方向符合预期
- rubric 合并：一个 4 轮 task 的 `turn_rubrics.v1` → 扁平 criteria 列表，条数 = 各轮 `checkpoints` 之和，且不含 `yes_when` 等字段

**通路级**

1. **公平合约**：所有模型目录的轨迹，`sandbox.image` 与 `sandbox.opencode_version` 全部一致（脚本断言，不靠人看）
2. `outcome` 全落在四分类；`judge.parse_error` 条数 = 0；重跑不新增记录（幂等）
3. **翻转率**（`out/flip_audit.jsonl`）：同一对战交换 A/B 后结论相反的比例。**最重要的健康指标** —— 显著偏高说明渲染丢了关键信息或 prompt 没锚住，得回 Stage 2/4 改，而不是继续加场次
4. **平局率**：tigan 实测 58% 是「A和B都不好」。统计我们的四分类分布；远超 58% 说明这批 agent 任务对这档小模型区分不开
5. **覆盖均衡**：每个模型 `N_vote_i ≥ 480`；每个 pair 的场次不超过 138（没有重复出题）
6. **rankSpread 收敛**：连续三轮 batch 后 rating 变动 < 25.0，`status` 从 `observing` 转 `listed`

**交叉校验**：拿 tigan v0 的 battles 喂给我们的 `build_leaderboard.py`（走同一条中文 key 映射），
若能复现 tigan 的 rating，说明引擎那层移植没走样。

## 不在本轮范围

- 人工标注接入 BT（映射表留好了，但人评机评不是一把尺子，合池单独设计）
- 版本谱系 / RETIRED 标记 / `rehydrate_battles.py` / `compare_versions.py` / HTML 报告
- 多 seed 重跑压 agent 轨迹方差（成本翻倍，等首版榜单出来再评估）
- 分维度（`tag1/2/3`）子榜单 —— 需要先给 138 个 task 补标签
