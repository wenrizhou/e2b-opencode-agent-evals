# Arena 数据流与 Schema

本文件是**字段级**的数据流说明：每一阶段吃哪些字段、产出哪些新字段、用什么方法、前后数据量怎么变。
所有字段名都经过实测核对（2026-09-18），不是凭记忆写的。

```mermaid
flowchart TD
    T["data/14_final/tasks.jsonl<br/>sandbox_task.v1 · 138 条 / 422 轮"]
    R["rubrics（用户后补）<br/>turn_rubrics.v1"]
    S0["Stage 0 smoke_models.py<br/>18 模型 × 10 task"]
    S1["Stage 1 gen_trajectories.py<br/>18 × 138 = 2484 条轨迹"]
    S2["Stage 2 render_trajectory.py<br/>轨迹 → 裁判可读文本"]
    S3["Stage 3 run_arena.py<br/>调度 → 裁判 → 提交 · 7200 场"]
    S4["Stage 4 build_leaderboard.py<br/>BT 拟合"]
    M["models.json<br/>admission 分档"]
    L["leaderboard.csv / .json / .md"]

    T --> S0 --> M --> S1
    T --> S1 --> S2 --> S3 --> S4 --> L
    R --> S3
```

---

## 0. 输入一：题集 `data/14_final/tasks.jsonl`

`schema_version: "sandbox_task.v1"`，**138 行**，每行一个 task。

> 2026-09-18 分两轮清理，148 条 → 138 条，全部删减都落在 `test30k_realuser_*`（44 → 34 条），
> `tooluse_*` 72 条与 `mined_*` 32 条未受影响。
>
> **第一轮（A/B 类，沙箱不可解）** 剔 4 条（`test30k_realuser_multiturn_020/035/046/047_zh`），
> 并摘掉 `mined_multiturn_011_zh` 第 2 轮混入的 DSH 运行时快照（原 5 轮 → 4 轮，idx 已重编号为连续）。
> 依据 `out/unsolvable_tasks_A_B.md`，记录 `data/14_final/REMOVED_unsolvable_20260918.json`，
> 备份 `data/14_final/tasks.jsonl.bak-20260918-before-unsolvable-removal`。
>
> **第二轮（C/D 类，超时未跑完）** 剔 6 条（`test30k_realuser_multiturn_018/030/034/038/042/043_zh`），
> 另改写 3 条：`test30k_realuser_multiturn_019_zh` 第 5 轮删掉沙箱内不存在的 Windows 路径
> `D:\working\product`；`test30k_realuser_multiturn_001_zh` 第 1 轮把「大规模（几千甚至上万架）」
> 改为「小规模（几十架）」，使第 2 轮的计算量落在单轮时限内；
> `tooluse_research_report_proposal_multiturn_050_zh` 第 1 轮删掉「和图表内容」、
> 把「按照本身的格式」改为「保留原文的章节结构」（依据见下方沙箱实测）。
> 依据 `out/unsolvable_tasks_C_D.md`，记录 `data/14_final/REMOVED_unsolvable_CD_20260918.json`，
> 备份 `data/14_final/tasks.jsonl.bak-20260918-before-CD-removal` 与
> `tasks.jsonl.bak-20260918-before-050-rewrite`。三次改写都**不改条数与轮数**（仍 138 / 422）。
>
> **PDF 附件可读性（2026-09-18 沙箱实测，探针 `out/probe_pdf_in_sandbox.py`，结果 `out/probe_pdf_in_sandbox.result.json`）**：
> 镜像装了 `poppler-utils`（`sandbox-image/Dockerfile:34`），沙箱内有 `pdftotext / pdfinfo /
> pdfimages / pdftoppm / pdftohtml`，**没有任何 Python PDF 库**（`pypdf / PyPDF2 / fitz /
> pdfplumber / pdfminer` 全 MISSING；`docx / pptx / openpyxl / pandas / PIL / matplotlib` 有）。
> 那份 55 页 6.96MB 的报告未加密、文本层完好、中文不乱码、中文文件名可直接当参数，
> `pdftotext -layout` **0.12 秒**抽出 **63,349 字符 / 1,284 行**。
> 但 `opencode.json:17` 的上下文上限是 **32,768**，全文是它的 **1.93 倍**；
> 图表数值只存在于嵌入位图中，`-layout` 把柱状图拍平成 **109 行孤立数字**（占非空行 12%）。
> 这就是历次运行死在 turn_1 的原因：模型都正确找到了 `pdftotext`，
> 时间全耗在 `pdftoppm -png` 把 55 页渲染成 PNG 去核对图表——纯文本模型看不了图。
> 改写后正解退化为一次 bash 调用，「不能有遗漏」恰由 `pdftotext` 原样落盘满足。
> **未解决的残留**：该 task 第 2 轮「去除所有和报告主题无关的内容」，样板文字仅 119 行（占非空行
> 13%），`grep -v` 剔完仍剩 53,348 字符 = 上下文的 **1.63 倍**，必须靠脚本而非通读完成。
>
> **`test30k_realuser_multiturn_023_zh`（21:9 全景规划图）已判定保留，题面不改。**
> 此前记的「B 类不可解，工具集无图像生成能力」**是错的，已推翻**：沙箱有
> `matplotlib 3.9.2` + `Pillow 11.0.0` + `fonts-noto-cjk`，模型用**程序化绘图**真的画出来了 ——
> 两次运行分别写了 399 行 / 538 行 matplotlib 脚本，retry1 产出 **4620×1980 = 2.33:1，正好 21:9**，
> 中文字体正常，三段式结构 / 八大业务域 / 深蓝紫主色 + 金色点缀全部落地，
> 缺陷只是标签互相压字（未完成迭代的样子）。两次均 `TurnTimeoutError(EXIT:124)` 死在 turn 1，
> `completed_turns=[]`，**turn 2 从未跑到**——而 turn 2 要的是「梳理文生图提示词」，纯文本活。
> 所以它是 **C 类（活能干、只是没干完）且区分度高**：用 matplotlib 排一张 21:9 架构图，
> 考的是空间规划、元素避让、中文排版。产物见
> `data/14_final/trajectories/test30k_realuser_multiturn_023_zh__*.artifacts/`。

| 字段 | 类型 | 说明 |
|---|---|---|
| `task_id` | str | **Arena 的 `question_id` 直接用它**，全局唯一。前缀辨来源：`tooluse_*`=05（72 条）、`mined_*`=12（32 条）、`test30k_realuser_*`=13（34 条） |
| `workspace_files[]` | list | `{path, source_path, sha256}`。76/138 非空 |
| `turns[]` | list | `{idx, user_message, attachments[]}`，共 422 轮 |
| `turns[].attachments[]` | list[str] | **必须是文件名字符串**，且每个都要在 `workspace_files` 里有对应项，否则 `run_task_eval.py:618-643` 抛 `turn attachments missing from workspace_files` |
| `expected_artifacts` | list | **0/138 全空**。因此 `expected_check` / `artifact_complete` 这类判据在本题集上恒真、无信息量，**不能作胜负依据** |

轮数分布：1轮 31 / 2轮 10 / 3轮 48 / 4轮 37 / 5轮 5 / 6轮 2 / 7轮 2 / 8轮 1 / 10轮 2。最长 10 轮 —— 轨迹渲染必须做长度预算。

## 0b. 输入二：rubric（用户后补）

`schema_version: "turn_rubrics.v1"`。实测样本见 `data/09_eval_trajectories/trajectories_education_20260824_162127_5_with_rubrics.jsonl` 的 `rubrics` 字段。

```
rubrics.schema_version   = "turn_rubrics.v1"
rubrics.generated_by     = 谁生成的
rubrics.review_status    = "draft" | （人工过审后的值）
rubrics.turns[]          = { turn_index, user_message, attachments[], checkpoints[] }
rubrics.turns[].checkpoints[] = {
    dimension,      # 维度，如 task_fulfillment —— 不发给裁判
    question,       # ★ 唯一发给裁判的字段
    yes_when,       # 不发
    no_when,        # 不发
    unknown_when,   # 不发
    critical,       # bool，仅用于加标记
    review_flags[], # 不发
    id
}
```

**当前状态：14_final 里一条 rubric 都没有。** 题集顶层只有
`schema_version / task_id / workspace_files / turns / expected_artifacts`，turn 只有
`idx / user_message / attachments`。现存最接近的是
`data/05_sidecar_multiturn/tasks_with_rubrics_gemini-3.8-flash.jsonl`（72 条 LLM 草稿，正好覆盖全部
`tooluse_*`），但那是 draft 且合并 14_final 时被判定不用。用户表示 rubric 后续自行补齐。

---

## 1. Stage 0 → `smoke_models.py`：模型准入冒烟

**吃**：`models.json` 的 18 个 `gateway_model_id` + 从 `tasks.jsonl` 抽的 10 个 task（覆盖 1/3/4 轮各一部分）
**吐**：`out/smoke/<model>.json` + 回写 `models.json` 的 `admission` 字段

| 指标 | 来源字段 | 判定 |
|---|---|---|
| 网关可达 | `/v1/models` + 一次 chat completion | 不通 → `admission: "unavailable"` |
| tool_call 发生率 | `turn_logs[*].tools[]` 非空的轮数 ÷ 总轮数 | ≥50% → `full`；5–50% → `weak_agent`；<5% → `chat_only` |
| 完成率 | `run_status == "completed"` 的比例 | 记录 |
| 崩溃模式 | `turn_logs[*].tools[].error`、`turn_logs[*].finishes[]` | 死循环 / 格式错 / 超时 |

这是 **go/no-go 关口**：18 个 0.6B–4B 的文本模型能否驱动 OpenCode 的 tool loop 是全盘最大未知数。
出结果后才决定要不要烧 Stage 1 的 115 沙箱·小时。

## 2. Stage 1 → `gen_trajectories.py`：生成轨迹

> **实现更新（2026-09-20）**：默认读取 `models.agent4.json`，按模型/任务启动独立 runner
> 子进程，使用控制通道中继。最终可索引记录位于 `<out>/<model>/<task_id>__<timestamp>.*.json`，
> 原始尝试、文件产物和快照保留在 `<out>/.generation/attempts/`。
> manifest、网络探针和续跑契约详见 [GENERATION.md](GENERATION.md)。下列 18 模型成本为历史估算。

**吃**：`tasks.jsonl` + `models.json`（`admission != "unavailable"` 的模型）
**方法**：复用 `sandbox-image/run_task_eval.py`（已有 `--task-id / --limit / --offset / --force`），按模型分片并发起沙箱
**吐**：`out/trajectories/<model>/<task_id>.json`，`schema_version: "sandbox_trajectory.v1"`

轨迹的关键字段（实测）：

| 字段 | 用途 |
|---|---|
| `run_status` | `completed` / `failed` / `redaction_failed`（`run_task_eval.py:1279 / 1384 / 257`）→ 失败分流依据 |
| `sandbox.image` | 镜像 digest → **公平合约断言** |
| `sandbox.opencode_version` | `"1.18.16"` → 公平合约断言 |
| `model.provider_id` / `model.model_id` | 唯一允许跨模型不同的字段 |
| `task.task_id` | 回连 question_id |
| `turn_logs[]` | `{idx, elapsed_s, user_message, assistant_text[], tools[], finishes[], workspace_diff, workspace_snapshot}` |
| `turn_logs[].tools[]` | `{tool, call_id, status, title, input(dict), output(str), error}` |
| `turn_logs[].workspace_diff` | `{created[], modified[], deleted[]}` |
| `turn_logs[].workspace_snapshot` | 仅在有变更时非 null（`workspace_snapshot_storage: "project_relative_paths_when_changed"`） |
| `tool_usage` | dict：工具名 → 调用次数，可直接算 tool_call 率 |
| `workspace_diff`（顶层） | 整条轨迹的累计变更 |
| `redaction` | `{applied, policy, replacement, fail_closed}` |

**公平合约断言**（跑完立即校验，不合格作废重跑）：所有模型的轨迹里 `sandbox.image`、
`sandbox.opencode_version`、opencode.json 的工具集与权限、用户模拟器版本必须逐字节一致，
**只有 `model.model_id` / `model.provider_id` 不同**。

**成本**：422 轮 × 18 模型 = 7,596 轮次，单轮实测 54.5s ≈ **115 沙箱·小时**。20 并发 ≈ 5.8 小时墙钟。
这是整个方案最贵的一步，所以 Stage 0 必须先做完。

## 3. Stage 2 → `render_trajectory.py`：轨迹 → 裁判可读文本

**吃**：`sandbox_trajectory.v1` 的 `turn_logs[]`
**复用**（不重写）：
- `trajectory_viewer/comparison.py::_turn_evidence()` —— 已抽出 `{assistant, tools[], attachments, input_files, changes, snapshot_recorded}`
- `trajectory_viewer/comparison.py::_workspace_diff()` —— 已给出 `{created, modified, deleted}`
- `scoring/pack_text.py::pack_text_item()` —— 长度预算参考

**吐**：纯文本块，每轮一段：

```
### 第 N 轮
[用户] {turn_logs[N].user_message}
[助手] {turn_logs[N].assistant_text[] 拼接}
[工具] {tools[].tool}({tools[].title}) → {tools[].status}
       输入摘要 {tools[].input}
       输出摘要 {tools[].output}
       错误     {tools[].error}
[工作区变更] 新增 a.py / 修改 b.md / 删除 c.txt
```

**三条硬规则**：
1. **确定性** —— 同一轨迹渲染两次必须逐字节相同，否则断点续跑会产生不一致的对战。
2. **A/B 对称截断** —— 单条工具 input/output 超过 `config.render.tool_io_truncate_chars`（默认 1500）时首尾保留、中间省略，留可见的 `…[已截断 N 字符]…`。截断规则对 A/B 完全相同，避免裁判把"被截断"误读成"输出不全"。
3. **总预算** —— 整条轨迹不超过 `config.render.trajectory_total_budget_chars`（默认 60000）。

## 4. Stage 3 → `run_arena.py`：调度 + 裁判 + 提交

### 4.1 调度

```python
ArenaEngine.create(SQLiteStore("out/session.sqlite"),
                   model_names=[18 个 name],
                   config=EngineConfig(**config.json["engine_config"]))
batch = engine.next_batch(batch_size=32, questions=[{id: task_id, ...} × 138])
```

`engine.py:433` 构造 `ScheduleConfig` 时只传 `phase / cold_start_exposure_threshold / tau /
dedup_recent_battles`，`mix_overrides` 与 `balance_slots` 走**内核默认值**（`core/scheduler.py:44-66,96`），
而那些默认值逐字等于 tigan `config.json` 的 `scheduling.mix` 段。所以调度口径自动与 tigan 一致，
不需要额外接线 —— 详见 `config.json` 的 `_scheduling_note`。

`balance_slots=true` 负责纠正 A 位偏置（tigan 实测裁判偏好 A 位 +5.7pp）。因此**不采用**"每题正反各判一次"
（那会把 7200 场翻倍成 14400 场），改用 `flip_audit_ratio: 0.05` 抽样测翻转率作为健康指标。

### 4.2 prompt 槽位

| 槽位 | 来源字段 |
|---|---|
| `{query}` | `task.turns[*].user_message` 按轮拼接 |
| `{criteria}` | `turn_rubrics.v1` → 按 `turns[].turn_index` 分组，展平成 `第N轮：<checkpoints[].question>` 的编号列表；`critical: true` 加标记；**只取 `question`**，`yes_when / no_when / unknown_when / review_flags / dimension` 一律不发 |
| `{trajectory_a}` / `{trajectory_b}` | Stage 2 渲染结果 |
| `{workspace_a}` / `{workspace_b}` | 末轮 `workspace_snapshot` 的文件树 + 关键文件内容 |

**缺 rubric 的 task 必须报错列出**，绝不学 tigan `run_arena_loop.py:777` 的
`if not criteria_checks(qrow): continue` 静默跳过。

### 4.3 口径红线

`judge.criteria_mode` + `judge.prompt_sha256` + `judge.model` 三者构成**一把尺子**。
脚本按这个三元组分目录写 battles；`build_leaderboard.py` 发现一个池里混了多把尺子就**直接报错退出**。

### 4.4 输出：三层归档（沿用 tigan 约定，`uid` 贯穿三层）

**layer-1** `out/raw/*.jsonl.gz` + `.sha256` —— 裁判原始响应，永不修改

**layer-2** `out/battles/<label>/battles_full.jsonl` —— 全量，人可读

```json
{"uid": "...", "version": "v0_agent_18model", "stage": "...", "battle_id": "...",
 "question_id": "<task_id>", "model_a": "...", "model_b": "...",
 "outcome": "A比B好", "outcome_raw": "...", "tag1": null, "tag2": null, "tag3": null,
 "question": "<拼接后的 query>", "reference_answer": null,
 "answer_a": "<渲染后的 A 轨迹>", "answer_b": "<渲染后的 B 轨迹>",
 "criteria": ["第1轮：...", "第2轮：..."],
 "judge": {"model": "gemini-3.1-pro-preview", "result": "...", "reason": "...",
           "raw_content": "...", "parse_error": null,
           "token_usage": {"input": 0, "output": 0},
           "prompt_template": "prompts/judge_traj_pair_v1_with_criteria.md",
           "prompt_sha256": "...", "criteria_mode": "task_rubric"},
 "human": null,
 "source": {"dataset": "14_final", "traj_a": "<绝对路径>", "traj_b": "<绝对路径>"},
 "extra": {"run_status_a": "completed", "run_status_b": "completed", "turns": 4,
           "image_digest": "sha256:...", "opencode_version": "1.18.16",
           "tool_call_rate_a": 0.75, "tool_call_rate_b": 0.5}}
```

**layer-3** `out/battles/<label>/battles.jsonl` —— slim，喂 BT

```json
{"uid": "...", "version": "...", "stage": "...", "question_id": "...",
 "model_a": "...", "model_b": "...", "outcome": "A比B好",
 "tag1": null, "tag2": null, "tag3": null}
```

`tag1/2/3`：14_final 没有现成标签，先留 `null`。BT 不需要，只有分维度报告用。

### 4.5 旁路产物

| 文件 | 内容 |
|---|---|
| `out/flip_audit.jsonl` | 5% 抽样交换 A/B 的重判结果。**不进 BT**，只作健康指标 |
| `out/skipped.jsonl` | 被剔除的对战 + 原因，待重跑或人工看 |

### 4.6 失败轨迹分流（读 `run_status`）

| `run_status` | 归因 | 处理 |
|---|---|---|
| `completed` | — | 正常参战 |
| `failed` | 模型（超时 / 工具死循环 / 输出不可解析） | 参战且**判负**，`extra.failure_reason` 记原因 |
| `failed` / `redaction_failed` | 沙箱 / 网络 | 该 task 的这一对**剔除**，进 `out/skipped.jsonl` 待重跑 |
| 任意 | 规则不确定 | 一律进 `out/skipped.jsonl` 人工看，不猜 |

### 4.7 断点续跑

`uid` 幂等键 + `session.sqlite` 的 pending batch。中断后重跑不重判、不重复提交。
注意 `next_batch()` 在上一批未提交时会抛 `SessionConflict`。

---

## 5. Stage 4 → `build_leaderboard.py`：BT 拟合

实现与运行说明见 [LEADERBOARD.md](LEADERBOARD.md)。直接复用 vendored
`build_leaderboard_rows()`，与文本体感的离线拟合路径相同，不调用裁判或生成轨迹。

```bash
/opt/conda/envs/e2b-arena/bin/python arena/build_leaderboard.py \
  --battles arena/out/battles.jsonl --out arena/out/leaderboards/agent-trial
```

**吐** `rows_fit[]`：`{model, r_i, r_lower_i, r_upper_i, CIWidth_i, variance_i, rawRank_i,
bestRank_i, worstRank_i, rankSpread_i, N_vote_i, status_i}`
→ `out/leaderboards/<version>/leaderboard.{csv,json,md}`

以 `run_arena.py::Archive.write_batch()` 的实际归档为输入契约：slim 行含
`uid / model_a / model_b / task_id / outcome / decided_by / rubric_draft` 和扁平的
`judge_model / prompt_sha256 / criteria_mode`；full/raw 的口径三元组在 `ruler` 中。
相同 uid 去重，冲突 uid、重复模型对与题目、多口径合池直接报错。输出另含
`metadata.json`，记录输入、评分代码指纹和依赖版本。缺依赖不允许输出空榜。

门禁（抄 tigan）：`min_votes=30`、`max_ci_width=36.0`、`max_rating_delta_last3=25.0`；
`significance_level=0.05`、`use_ipw=false`、`use_rank_scores=true`。

最近三次分数来自按批次边界增长的数据前缀离线重放，同一份数据重复出榜不增加
稳定性证据。数据不足或模板未冻结仍可导出试验榜；`--require-publishable` 用退出码 3
标记未满足挂牌检查。旧 `battles.min_votes_per_model=480` 不属于引擎挂牌门槛。

**两个坑**：
1. `BattleRecord.from_dict()`（`arena_plugin/core/data.py:12`）读的是**中文 key**：
   `A name / B name / 对战结果 / 一级标签 / 二级标签 / 行id / 唯一id`。
   走 `engine` 不用管；但若直接调 `build_leaderboard_rows()` 做离线复算，英文字段必须先显式映射 —— 这是最易踩的坑。
2. BT 依赖 `jax` + `arena_rank`，缺失时 `fit_bradley_terry` **静默返回 None**。
   脚本必须显式检查并报错，不能出空榜。

**榜单头部必须写明**：这是 agent 榜，与文本体感榜**不可比**；裁判与人工四分类一致率约 75.5%（tigan 实测），机评 ≠ 人评。

---

## 6. 四分类取值与人工标注的映射

| Arena outcome | `trajectory_viewer/annotation_store.py:20` 的 `VERDICT_VALUES` |
|---|---|
| `A比B好` | `a_better` |
| `B比A好` | `b_better` |
| `A和B都好` | `both_good` |
| `A和B都不好` | `both_bad` |

映射表留好是为了日后互通，但**人评机评不是一把尺子**，合池要单独设计，不在本轮范围。

---

## 7. 场次预算

| 项 | 值 |
|---|---|
| 唯一 (pair, task) 组合 | 153 pair × 138 task = **21,114** |
| 目标场次（18 × 800 ÷ 2） | **7,200** |
| 平均每 pair | 47 场（可用 138 题）→ **完全不需要重复出题** |
| 每模型 N_vote 下限 | 480（tigan 经验） |
| 裁判 token 估算 | 7,200 × ~12k input ≈ **8,600 万 input tokens**（第二大成本项，建议先跑 200 场测准） |

"题库从 630 缩到 138 会让 CI 虚假收窄"的风险在 18 模型下**不成立** —— 那只在 2 模型配置下、
跑满 138 题后被迫重复时才会出现。18 模型反而是更安全的配置。
