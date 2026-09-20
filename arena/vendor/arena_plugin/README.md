# arena_plugin

会话化 (session-based) 的 Arena 评测 HTTP 插件。把原 `arena_scheduler` 的调度 + Bradley-Terry 榜单 + 题目分配能力封装成一组 REST 接口，并把每个会话的模型池、对战历史、榜单快照、稳定性轨迹持久化到本地 SQLite，专门给网页端开发对接使用。

- **稳定判据**：`listed == 全部活跃模型` AND (`max(CI/2) ≤ 18` OR `max(rank_spread) < 4`)。
- **生产默认参数**：`batch_size=32`、`cold_start_exposure_threshold=20`、`tau=60.0`、`dedup_recent_battles=3`，与 `tools/leaderboard_909.py` 一致。
- **典型流程**：网页端给 N 个初始模型 → 服务端推送一批对战 pair → 网页端回传裁判结果 → 服务端更新榜单 + 推下一批 → 榜单稳定后允许追加新模型 → 必要时软下架。

## 1. 安装

```bash
cd arena_plugin
python -m pip install -e .
```

主要依赖：`fastapi`、`uvicorn[standard]`、`pydantic>=2`、`arena-rank`、`numpy`、`pandas`。BT 榜单依赖 `arena-rank` 与 JAX；如果环境未装 JAX，调度仍可运行，但 `compute_leaderboard` 会返回空行。

## 2. 启动服务

```bash
# 默认监听 0.0.0.0:8000，DB 写到 ./arena_plugin_data.sqlite
python -m arena_plugin.server

# 自定义端口和 DB 路径
python -m arena_plugin.server --host 127.0.0.1 --port 8765 \
  --db /var/lib/arena/arena_plugin.sqlite
```

也可以使用环境变量：

| 变量 | 默认 | 用途 |
|---|---|---|
| `ARENA_PLUGIN_HOST` | `0.0.0.0` | 监听地址 |
| `ARENA_PLUGIN_PORT` | `8000` | 监听端口 |
| `ARENA_PLUGIN_DB` | `arena_plugin_data.sqlite` | SQLite 文件路径 |

启动后访问 `http://localhost:8000/docs` 即可看到 Swagger UI（自动生成的接口文档与在线试调）。

## 3. 接口一览

| 方法 | 路径 | 用途 |
|---|---|---|
| `POST` | `/sessions` | 创建会话（提交 N 个初始模型） |
| `GET` | `/sessions` | 列出所有会话 |
| `GET` | `/sessions/{sid}` | 查看会话当前状态 |
| `DELETE` | `/sessions/{sid}` | 删除会话与所有历史 |
| `POST` | `/sessions/{sid}/next_batch` | 推送下一批对战 pair |
| `POST` | `/sessions/{sid}/batches/{bid}/results` | 一次性回传该 batch 的全部裁判结果 |
| `POST` | `/sessions/{sid}/batches/{bid}/partial_results` | 增量上报部分结果；达到 `completion_rate_threshold` 后自动结算 |
| `GET` | `/sessions/{sid}/leaderboard` | 最新榜单 + 最新稳定 checkpoint |
| `GET` | `/sessions/{sid}/stability_trace` | 历次稳定性 checkpoint |
| `POST` | `/sessions/{sid}/models` | 追加新模型（默认稳定后；可显式允许未稳定扩池） |
| `POST` | `/sessions/{sid}/models/{name}/freeze` | 软下架某模型 |

错误状态码：`404` 找不到会话/batch；`409` batch 重复或上一 batch 未结算；`422` 业务约束未满足（例如未稳定且未显式 `allow_unstable` 就 add_models）。

## 4. 数据契约

### `POST /sessions`

```jsonc
{
  "session_id": "demo-2026-05-07",   // 可选，省略则服务端生成
  "model_names": ["m-A", "m-B", "m-C"],
  "config": {
    "batch_size": 32,
    "cold_start_exposure_threshold": 20,
    "tau": 60.0,
    "dedup_recent_battles": 3,
    "stability_ci_half_width": 18.0,
    "stability_rank_spread": 4,
    "significance_level": 0.05,
    "seed": 42,
    "use_rank_scores": true,
    "use_ipw": true,
    "completion_rate_threshold": 0.90,
    "listing_gates": {
      "min_votes": 30,
      "max_ci_width": 36.0,
      "max_rating_delta_last3": 25.0
    }
  }
}
```

返回：当前 `phase=cold_start`、模型池清单、空的稳定 checkpoint。

### `POST /sessions/{sid}/next_batch`

```jsonc
{
  "batch_size": 32,            // 可选，省略走 session 默认
  "questions": [               // 可选；提供后会按 model_tag3 做批内均衡分配
    {"question_id": "q001", "question": "...",
     "tags": {"model_tag1": "数学", "model_tag2": "代数", "model_tag3": "二次方程"}}
  ],
  "question_tag_level": "auto" // auto | model_tag1 | model_tag2 | model_tag3
}
```

返回：

```jsonc
{
  "session_id": "...",
  "batch_id": "8e1f...",
  "phase": "cold_start",        // 调度算法当次实际使用的 Phase
  "session_phase": "cold_start", // 服务端 session 状态机标签（cold_start/convergence/new_model_boost/stable）
  "batch_size": 32,
  "cold_start_complete": false,
  "pairs": [
    {
      "slot_index": 0,                      // 该 batch 内的稳定槽位号，0..batch_size-1
      "model_a": "m-A",
      "model_b": "m-B",
      "phase": "cold_start",
      "weight": 0.42,
      "sampling_probability": 0.018,
      "components": {"coverage": 0.7, "closeness": 0.3, "uncertainty": 1.0, "new_boost": 1.0},
      "pair_battles_before": 0,
      "exposure_a_before": 0,
      "exposure_b_before": 0,
      "reason": "cold_start_priority"
      // 如果传了 questions，则同行还会带 question_id / question / tags 等
    }
  ]
}
```

> 同一会话同一时刻只能有一个未结算 batch；上一批没 `submit_results` 或者 `partial_results` 还没达到 `completion_rate_threshold`，再调 `next_batch` 会返回 `409`。`slot_index` 是该 batch 的稳定槽位号，建议 `partial_results` 时带上以便服务端去重幂等。

### `POST /sessions/{sid}/batches/{bid}/results`

```jsonc
{
  "results": [
    {"model_a": "m-A", "model_b": "m-B", "outcome": "model_a"},
    {"model_a": "m-B", "model_b": "m-C", "outcome": "tie"}
  ]
}
```

`outcome` 可使用任一兼容写法：

| 输入 | 归一化 |
|---|---|
| `model_a` / `a` / `A` / `A比B好` | `A比B好` |
| `model_b` / `b` / `B` / `B比A好` | `B比A好` |
| `tie` / `draw` / `A和B都好` | `A和B都好` |
| `both_bad` / `A和B都不好` / `A、B都不好` | `A和B都不好` |
| `invalid_question` / `题目有问题` | `题目有问题` |

返回（关键字段）：

```jsonc
{
  "accepted": 32,
  "skipped": [],                  // 不匹配/缺字段的行
  "phase": "convergence",         // session 的下一阶段
  "stable": false,
  "stability_checkpoint": {
    "iteration": 7,
    "total_battles": 224,
    "listed_models": 10,
    "max_ci_half_width": 24.1,
    "median_ci_half_width": 12.7,
    "max_rank_spread": 3,
    "top_rank_spread": 1,
    "min_exposure": 32,
    "max_exposure": 58,
    "is_stable": false,
    "created_at": 1714980000.12
  },
  "leaderboard": {
    "iteration": 7,
    "rows_fit": [
      {"model": "m-A", "r_i": 1080.5, "r_lower_i": 1064.0, "r_upper_i": 1097.1,
       "CIWidth_i": 33.1, "rawRank_i": 1, "bestRank_i": 1, "worstRank_i": 2,
       "N_vote_i": 56, "status_i": "observing", ...}
    ],
    "rows_publication": null
  }
}
```

### `POST /sessions/{sid}/batches/{bid}/partial_results`

针对“24 道题里 23 道已经评完，剩下 1 道用户迟迟不交，下一批被卡住”的场景，新增的增量提交接口允许服务端按 `completion_rate_threshold`（默认 `0.90`）自动结算。请求体与 `/results` 类似，但每行强烈建议带上 `next_batch` 返回的 `slot_index` 以便幂等：

```jsonc
{
  "results": [
    {"slot_index": 0, "model_a": "m-A", "model_b": "m-B", "outcome": "model_a"},
    {"slot_index": 1, "model_a": "m-B", "model_b": "m-C", "outcome": "tie"}
  ]
}
```

返回（关键字段）：

```jsonc
{
  "accepted_slots": [0, 1],
  "skipped": [],                         // already_materialized / existing_outcome_preserved 等
  "completed": 22,                       // 当前 batch 已收集到的有效 outcome 数
  "total": 24,                           // batch_size
  "completion_rate": 0.9166666666666666,
  "completion_rate_threshold": 0.9,
  "required_completed_slots": 22,        // ceil(total * threshold)
  "finalized_now": true,                 // 本次调用是否触发了自动结算
  "batch_finalized": true,               // 当前 batch 是否已结算
  "late_battles_inserted": 0,            // 已结算后追加进来的迟到 battle 数
  "phase": "convergence",
  "stable": false,
  "stability_checkpoint": { /* 同 /results */ },
  "leaderboard": { /* 同 /results */ }
}
```

行为细节：

- `slot_index` 缺失时，服务端会按 `(model_a, model_b)` 自动匹配第一个未结算的同 pair 槽位；为了避免歧义，强烈建议前端直接透传。
- 同一个 slot 重复 upsert 会幂等更新 `outcome` / 原始 row（在该 slot 还没生成 battle 之前）；一旦该 slot 已经被写入 `battles`，再发同一个 `slot_index` 会进入 `skipped` 并打 `already_materialized`，绝不会重复计票。
- `outcome` 留空（或不可识别）会保留该槽位为“占位但未完成”，不计入 `completed`，也不会覆盖之前提交过的有效 outcome（`existing_outcome_preserved`）。
- 已经达到完成率自动结算的 batch，迟到的剩余结果仍然会被接受，作为追加的 battle 入库并刷新榜单（`late_battles_inserted++`）。这样“24 道题里 23 道完成、第 24 道很久后才返回”的最后一票不会被丢弃。

### `POST /sessions/{sid}/models`

```jsonc
{ "model_names": ["m-NEW1", "m-NEW2"], "allow_unstable": false }
```

默认仅在 `stable=true` 时允许。若业务需要在未稳定榜单中临时扩池，可传 `allow_unstable=true`；服务端会把新模型加入同一个 active pool，后续按全体活跃模型重新判断 cold start / convergence / stability，让旧模型与新模型一起收敛。稳定后追加新模型时仍会进入新模型加速路径；未稳定追加时若全池 cold start 尚未完成，会先继续补全低曝光与连通性。

### `POST /sessions/{sid}/models/{name}/freeze`

软下架：模型仍参与 BT joint fit（保留信号），但从发布榜单 (`rows_publication`) 中剔除，且后续不会再被调度。

## 5. 完整调用示例 (cURL)

```bash
# 1) 创建会话
curl -X POST http://localhost:8000/sessions \
  -H 'Content-Type: application/json' \
  -d '{"session_id":"demo","model_names":["M01","M02","M03","M04","M05","M06","M07","M08","M09","M10"]}'

# 2) 取下一批
curl -X POST http://localhost:8000/sessions/demo/next_batch \
  -H 'Content-Type: application/json' -d '{"batch_size":32}'

# 3) 提交结果（把 BATCH_ID 替换成上一步返回的 batch_id）
curl -X POST http://localhost:8000/sessions/demo/batches/BATCH_ID/results \
  -H 'Content-Type: application/json' \
  -d '{"results":[{"model_a":"M01","model_b":"M02","outcome":"model_a"}, ...]}'

# 4) 查最新榜单
curl http://localhost:8000/sessions/demo/leaderboard

# 5) 稳定后追加新模型
curl -X POST http://localhost:8000/sessions/demo/models \
  -H 'Content-Type: application/json' -d '{"model_names":["NEW01"]}'

# 6) 软下架
curl -X POST http://localhost:8000/sessions/demo/models/M10/freeze
```

更完整的 Python 端到端 demo 见 [`examples/client_demo.py`](examples/client_demo.py)。它会模拟一个网页端的全流程：建会话 → 反复推 batch / 提交合成结果 → 稳定后加入新模型 → 再次稳定 → 软下架 → 打印最终榜单与 stability trace 摘要。

## 6. 流程图

```mermaid
sequenceDiagram
  participant FE as 网页端
  participant API as arena_plugin (FastAPI)
  participant ENG as ArenaEngine
  participant DB as SQLite

  FE->>API: POST /sessions {model_names: N}
  API->>ENG: create()
  ENG->>DB: insert session+models
  API-->>FE: {session_id, phase: cold_start}

  loop 直至榜单稳定
    FE->>API: POST /sessions/{sid}/next_batch
    API->>ENG: next_batch()
    ENG->>DB: read history
    ENG->>DB: insert batch
    API-->>FE: {batch_id, pairs[]}
    FE->>API: POST /sessions/{sid}/batches/{bid}/results
    API->>ENG: submit_results()
    ENG->>DB: insert battles + snapshot + checkpoint
    API-->>FE: {leaderboard, phase, stable, stability_checkpoint}
  end

  Note over FE,API: stable 后追加新模型
  FE->>API: POST /sessions/{sid}/models
  API->>ENG: add_models() => phase=new_model_boost
  API-->>FE: {phase: new_model_boost}
  FE->>API: POST /sessions/{sid}/next_batch
  Note over API,DB: 优先排 new_model 与 anchors
```

## 7. 持久化与运维

- 默认 DB 文件 `arena_plugin_data.sqlite`，放到 `--db` 指定的位置；表结构详见 `arena_plugin/store.py`。
- 表清单：`sessions / models / batches / battles / leaderboard_snapshots / stability_trace / rating_history / partial_results`。
- 重启服务可恢复全部会话状态（包括尚未结算的 batch、stable 标记、rating history）。
- 想"重置一个会话"直接 `DELETE /sessions/{sid}`；想"重置整个服务"删除整个 sqlite 文件再重启。
- 由于 SQLite 是单文件 + WAL，**不要**用多 worker（`--workers > 1`）启动；如果要水平扩展，请把后端换成共享 DB（PostgreSQL 等）并复用 `arena_plugin/engine.py`、`schemas.py`，自行实现 `Store` 协议。

## 8. 与原 `arena_scheduler` 的关系

| 模块 | 来源 | 备注 |
|---|---|---|
| `arena_plugin/core/data.py` | 拷自 `arena_scheduler/data.py` | 仅修正 import 路径 |
| `arena_plugin/core/state.py` | 拷自 `arena_scheduler/state.py` | 同上 |
| `arena_plugin/core/scheduler.py` | 拷自 `arena_scheduler/scheduler.py` | 同上 |
| `arena_plugin/core/scoring.py` | 拷自 `arena_scheduler/scoring.py` | 同上 |
| `arena_plugin/core/leaderboard.py` | 拷自 `arena_scheduler/leaderboard.py` | 同上 |
| `arena_plugin/core/question_assignment.py` | 拷自 `arena_scheduler/question_assignment.py` | 同上 |
| `arena_plugin/engine.py` | 新增 | 会话状态机；稳定判据/anchor 选择移植自 `simulation.py` 与 `tools/leaderboard_909.py` |
| `arena_plugin/store.py` | 新增 | SQLite 持久化 |
| `arena_plugin/api.py`、`schemas.py`、`server.py` | 新增 | FastAPI HTTP 层 |

原项目的 `simulation.py`、`stability.py`、`cli.py`、`platform_api.py` 不在 `arena_plugin` 里：它们是**离线**入口（生命周期模拟、Monte Carlo 稳定性研究、命令行工具），保留在 `../arena_scheduler/`。

## 9. FAQ

**Q: 稳定判据具体怎么算？**

每次 `submit_results` 后，引擎会：
1. 用全部历史 + IPW 权重重算 BT；
2. 取 `listed = {r | r.model in 当前活跃模型}`；
3. 检查 `len(listed) == len(active)` AND (`max(CIWidth/2) ≤ stability_ci_half_width` OR `max(worstRank - bestRank) < stability_rank_spread`)。

**Q: 为什么需要保留 `sampling_probability`？**

调度器是按权重抽样 (importance sampling)，回写到 `battles.sampling_probability` 后，在 `submit_results` 内部会自动算出稳定化 IPW 权重 `ipw_stab = (1/p) / mean(1/p)`，让 BT 拟合不会被高信息对的过曝光带偏（详见 `arena_scheduler/scoring.py` 的 `ipw_weight_stabilized`）。

**Q: 题库怎么接？**

两种方式：
- **服务端不存题库**：网页端在 `next_batch` 时把候选题目（含 `model_tag1/2/3`）随请求传进来，服务端按批做 tag-balanced 分配，结果直接附在 `pairs[].question_id / question / tags`。
- **服务端存题库**：自己起一张外部题库表，在调用 `next_batch` 之前从 DB 取出来再传给本服务。本插件不强绑题库，保持轻量。

**Q: 稳定后我加了新模型，老模型的历史会丢吗？**

不会。`add_models` 只是往 `models` 表插新行 + 把 `is_new=1` + 清掉 `stable_at`。所有历史 battle 都还在 `battles` 表里参与 BT joint fit；稳定判据会自动覆盖**包含新模型在内**的全部活跃模型，需要继续推 batch 让新模型积累足够 exposure 才能再次稳定。若传 `allow_unstable=true`，同样会把当前未稳定榜单扩成更大的活跃池一起收敛。

**Q: 不同 batch 是否可以并行处理？**

当前实现强制"一次只能有一个未结算 batch"，主要是为了让稳定 checkpoint 与 batch 序列严格对应。如果业务一定要并行，可以在客户端把多个会话拆成不同 `session_id`（互相独立），或者修改 `engine.next_batch` 把 `pending` 检查放宽。

**Q: 24 道题里有用户迟迟不交，下一批会一直卡住吗？**

不会。`POST /sessions/{sid}/batches/{bid}/partial_results` 会按 session 配置的 `completion_rate_threshold`（默认 `0.90`）自动结算：当已完成槽位 ≥ `ceil(batch_size * threshold)`，比如 24 道题完成 22 道时，服务端会立刻把已完成的结果写入 `battles` 并把该 batch 标记为 submitted，让 `next_batch` 立即可以推下一批；之后即使第 24 个用户很久才返回，这条结果仍然会被作为迟到 battle 追加入库并刷新榜单，不会被丢弃。如果业务希望仍然要求 100% 完成，把 `completion_rate_threshold` 设为 `1.0` 即可恢复原行为。
