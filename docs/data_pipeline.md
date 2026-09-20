# 用户 API 请求数据 · 清洗去重流程

数据源 `data/12_minicpm2b_return_data/`
文件前缀 `minicpm5-2b-0822-all-since-20260823-0907.exclude-aa-AAdabang`
处理脚本 `scripts/`

**44,014 → 9,437（保留率 21.4%）**

---

## 一、完整流程图

```text
╔══════════════════════════════════════════════════════════════════════════════════════════════════╗
║ 原始 API 日志                                              44,014 条                             ║
║ 19 字段：request_id / user_id / public_model / status_code / latency_ms /                        ║
║          prompt_tokens … / request_content / response_content                                    ║
╚══════════════════════════════════════════════════════════════════════════════════════════════════╝
                                                  │
                                                  ▼
┌──────────────────────────────────────────────────────────────────────────────────────────────────┐
│ [1] extract_user_prompts.py                                                                      │
│     把 request_content（JSON 字符串）解析成对象                                                  │
│     只保留 messages / input / tools / tool_choice / response_format                              │
├──────────────────────────────────────────────────────────────────────────────────────────────────┤
│ schema:  19 字段  ──▶  request_id + request{}                                                    │
│ 行数:    44,014  ──▶  44,014   （不删行，只精简字段）                                            │
└──────────────────────────────────────────────────────────────────────────────────────────────────┘
                                                  │
                                                  ▼
╔══════════════════════════════════════════════════════════════════════════════════════════════════╗
║ user_inputs.jsonl                                          44,014 条                             ║
║ 2 字段：request_id / request                                                                     ║
╚══════════════════════════════════════════════════════════════════════════════════════════════════╝
                                                  │
                                                  ▼
┌──────────────────────────────────────────────────────────────────────────────────────────────────┐
│ [2] filter_multimodal.py                                                                         │
│     递归遍历 content：字符串查 data:image/… 前缀；                                               │
│     列表逐 block 查 type ∈ image / image_url / file / video / audio                              │
├──────────────────────────────────────────────────────────────────────────────────────────────────┤
│ schema:  不变                                                                                    │
│ 行数:    44,014  ──▶  43,490   （分流出 524 条）                                                 │
└──────────────────────────────────────────────────────────────────────────────────────────────────┘
                                                  │
                                                  ├──────▶ multimodal.jsonl              429 条
                                                  ├──────▶ unknown_or_invalid.jsonl       95 条
                                                  │
                                                  ▼
╔══════════════════════════════════════════════════════════════════════════════════════════════════╗
║ text_only.jsonl                                            43,490 条                             ║
╚══════════════════════════════════════════════════════════════════════════════════════════════════╝
                                                  │
                                                  ▼
┌──────────────────────────────────────────────────────────────────────────────────────────────────┐
│ [3] extract_user_turn_basics.py        ← 加 SHA256 的核心步骤                                    │
│     按 role 拆出 system_messages / user_questions（带 turn_index）                               │
│     统计 user_turn_count；计算 4 类哈希：                                                        │
│       · first_user_hash          = sha256(第 1 条 user)                                          │
│       · system_first_user_hash   = sha256(system + 第 1 条 user)   ← 单轮去重 key                │
│       · user_sequence_hash       = sha256(全部 user 序列)          ← 多轮去重 key                │
│       · 链式前缀哈希 hᵢ = sha256(hᵢ₋₁ ‖ msgᵢ)                      ← 供 [4] 建索引               │
│         → linkage.history_prefix_hashes[] + full_history_hash                                    │
├──────────────────────────────────────────────────────────────────────────────────────────────────┤
│ schema:  request{}  ──▶  system_messages / user_questions / user_turn_count                      │
│                          / first_user_hash / system_first_user_hash                              │
│                          / user_sequence_hash / linkage{}      共 8 字段                         │
│ 行数:    43,490  ──▶  43,490                                                                     │
└──────────────────────────────────────────────────────────────────────────────────────────────────┘
                                                  │
                                                  ▼
╔══════════════════════════════════════════════════════════════════════════════════════════════════╗
║ user_turn_basics.jsonl                                     43,490 条                             ║
║ 单轮 28,897 / 多轮 14,591 / 无 user 2                                                            ║
╚══════════════════════════════════════════════════════════════════════════════════════════════════╝
                                                  │
                                                  ▼
┌──────────────────────────────────────────────────────────────────────────────────────────────────┐
│ [4] label_multi_turn_prefixes.py       ← 识别「对话中途快照」                                    │
│     Pass 1  把所有 ≥2 轮记录的 history_prefix_hashes 注册进全局索引                              │
│     Pass 2  拿本条 full_history_hash 查表 → 命中即说明自己是                                     │
│             某条更长对话的前缀；再验 user_questions 确为前缀关系                                 │
│                                                                                                  │
│     unverified_single_turn  26,472   1 轮，且不是任何人的前缀                                    │
│     explicit_multi_turn      9,451   ≥2 轮且无更长父  ← 真正完整的多轮                           │
│     multi_turn_prefix        7,196   是前缀，强证据（≥2轮 或 共享会话 id）                       │
│     ambiguous_first_turn       369   是前缀，弱证据                                              │
├──────────────────────────────────────────────────────────────────────────────────────────────────┤
│ schema:  + snapshot_role                                                                         │
│          + prefix_of{} 或 ambiguous_prefix_of{}（仅前缀记录）                                    │
│ 行数:    43,490  ──▶  43,490                                                                     │
└──────────────────────────────────────────────────────────────────────────────────────────────────┘
                                                  │
                                                  ▼
╔══════════════════════════════════════════════════════════════════════════════════════════════════╗
║ with_prefix_labels.jsonl                                   43,490 条                             ║
╚══════════════════════════════════════════════════════════════════════════════════════════════════╝
                                                  │
                                                  ▼
┌──────────────────────────────────────────────────────────────────────────────────────────────────┐
│ [5] filter_snapshot_roles.py                                                                     │
│     剔除 multi_turn_prefix + ambiguous_first_turn                                                │
│     （内容已被某条 explicit_multi_turn 完整包含，属冗余快照）                                    │
├──────────────────────────────────────────────────────────────────────────────────────────────────┤
│ schema:  不变                                                                                    │
│ 行数:    43,490  ──▶  35,925                                                                     │
└──────────────────────────────────────────────────────────────────────────────────────────────────┘
                                                  │
                                                  ├──────▶ removed.jsonl               7,565 条
                                                  │
                                                  ▼
╔══════════════════════════════════════════════════════════════════════════════════════════════════╗
║ candidates.jsonl                                           35,925 条                             ║
║ unverified_single_turn 26,472 + explicit_multi_turn 9,451                                        ║
╚══════════════════════════════════════════════════════════════════════════════════════════════════╝
                                                  │
                                  ┌───────────────┴───────────────┐
                                  │      按 snapshot_role 分流    │
                                  └───────┬───────────────┬───────┘
          unverified_single_turn  26,472  │               │   explicit_multi_turn  9,451
                        ┌─────────────────┘               └─────────────────┐
                        │                                                   │
                        ▼                                                   ▼
┌──────────────────────────────────────────────┐    ┌──────────────────────────────────────────────┐
│ [6] filter_single_turn_quality.py            │    │ [6] 多轮精确去重   ⚠ 无已提交脚本            │
│     单轮精确去重                             │    │     key = user_sequence_hash                 │
│     key = system_first_user_hash             │    │     （完全相同的 user 问题序列）             │
│     （相同 system + 相同首个问题）           │    │     summary 另有 checkpoint_records:196      │
├──────────────────────────────────────────────┤    ├──────────────────────────────────────────────┤
│ 移除侧 + _dedup_type: exact                  │    │ 移除侧 + _dedup_type: exact_duplicate        │
└──────────────────────────────────────────────┘    └──────────────────────────────────────────────┘
                        │  −14,081  (-53.2%)                                │  −6,624  (-70.1%)
                        ▼                                                   ▼
╔══════════════════════════════════════════════╗    ╔══════════════════════════════════════════════╗
║ single_turn.exact_unique        12,391       ║    ║ multi_turn.exact_unique          2,827       ║
╚══════════════════════════════════════════════╝    ╚══════════════════════════════════════════════╝
                        │                                                   │
                        ▼                                                   ▼
┌──────────────────────────────────────────────┐    ┌──────────────────────────────────────────────┐
│ [7] minhash_dedup.py                         │    │ [7] minhash_dedup.py   同参数                │
│     文本归一化 → 6 字符 n-gram →             │    │     189 簇 / 最大 65 / 均值 5.39             │
│     SHA256 → 512 个 LCG 函数取最小值         │    │     exact 1 + near_duplicate 829             │
│     → 512 维签名 → Jaccard ≥ 0.85            │    │                                              │
│     → Union-Find 聚类，每簇留最长            │    │                                              │
├──────────────────────────────────────────────┤    ├──────────────────────────────────────────────┤
│ 移除侧 + _dedup_type: exact | near_duplicate │    │ 移除侧 + _dedup_type: exact | near_duplicate │
└──────────────────────────────────────────────┘    └──────────────────────────────────────────────┘
                        │  −4,408  (-35.6%)                                 │  −830  (-29.4%)
                        ▼                                                   ▼
╔══════════════════════════════════════════════╗    ╔══════════════════════════════════════════════╗
║ minhash_dedup                    7,983       ║    ║ minhash_dedup                    1,997       ║
╚══════════════════════════════════════════════╝    ╚══════════════════════════════════════════════╝
                        │                                                   │
                        ▼                                                   ▼
┌──────────────────────────────────────────────┐    ┌──────────────────────────────────────────────┐
│ [8] quality_filter.py                        │    │ [8] quality_filter.py                        │
│     按自身轮数选阈值（不看 snapshot_role）   │    │     阈值：首轮 5 / 总长 100 / 单轮 30,000    │
│     too_short  < 20 字符      256            │    │     system_leakage             82            │
│     too_long   > 50,000        76            │    │     too_short_total            59            │
│     system_leakage             49            │    │     first_turn_too_short       24            │
│     connection_probe / empty / bench 11      │    │     turn_too_long / bench / probe 11         │
├──────────────────────────────────────────────┤    ├──────────────────────────────────────────────┤
│ 移除侧 + _quality_filter_reasons[]           │    │ 移除侧 + _quality_filter_reasons[]           │
└──────────────────────────────────────────────┘    └──────────────────────────────────────────────┘
                        │  −384  (-4.8%)                                    │  −159  (-8.0%)
                        ▼                                                   ▼
╔══════════════════════════════════════════════╗    ╔══════════════════════════════════════════════╗
║ quality_kept                     7,599       ║    ║ quality_kept                     1,838       ║
╚══════════════════════════════════════════════╝    ╚══════════════════════════════════════════════╝
                        └─────────────────────────┬─────────────────────────┘
                                                  ▼
╔══════════════════════════════════════════════════════════════════════════════════════════════════╗
║ 最终产出                                                    9,437 条                             ║
║ 单轮 7,599 + 多轮 1,838       整体保留率 21.4%                                                   ║
╚══════════════════════════════════════════════════════════════════════════════════════════════════╝
```

---

## 二、Schema 演进总览

`✅` 存在　`🆕` 本步新增　`❌` 本步丢弃　`🔑` 本步的判定依据

| 字段 | [1] | [2] | [3] | [4] | [5] | [6] | [7] | [8] |
|---|:-:|:-:|:-:|:-:|:-:|:-:|:-:|:-:|
| `request_id` | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| `client_request_id` / `org_id` / `project_id` | ❌ | | | | | | | |
| `api_key_id` / `api_key_name` / `user_id` | ❌ | | | | | | | |
| `public_model` / `status_code` / `outcome` / `latency_ms` | ❌ | | | | | | | |
| `prompt_tokens` / `completion_tokens` / `cache_tokens` | ❌ | | | | | | | |
| `total_tokens` / `cost` / `created_at` | ❌ | | | | | | | |
| `response_content` | ❌ | | | | | | | |
| `request_content` (str) | →`request` | | | | | | | |
| `request` (dict) | 🆕 | ✅ | ❌ | | | | | |
| `system_messages` | | | 🆕 | ✅ | ✅ | ✅ | ✅ | ✅ |
| `user_questions` | | | 🆕 | ✅ | ✅ | ✅ | ✅ | 🔑 |
| `user_turn_count` | | | 🆕 | 🔑 | ✅ | ✅ | ✅ | ✅ |
| `first_user_hash` | | | 🆕 | ✅ | ✅ | ✅ | ✅ | ✅ |
| `system_first_user_hash` | | | 🆕 | ✅ | ✅ | 🔑单轮 | ✅ | ✅ |
| `user_sequence_hash` | | | 🆕 | ✅ | ✅ | 🔑多轮 | ✅ | ✅ |
| `linkage` | | | 🆕 | 🔑 | ✅ | ✅ | ✅ | ✅ |
| `snapshot_role` | | | | 🆕 | 🔑 | 🔑 | ✅ | ✅ |
| `prefix_of` / `ambiguous_prefix_of` | | | | 🆕条件 | ❌ | | | |
| `_dedup_type` | | | | | | 🆕移除侧 | 🆕移除侧 | |
| `_quality_filter_reasons` | | | | | | | | 🆕移除侧 |

**关键点**：schema 在 [3] 之后就稳定了。[4]–[8] 只做「加标签 + 删行」，不改动数据主体，
所以保留下来的记录从 [3] 到 [8] 内容完全一致，随时可回溯。

---

## 三、逐步 Schema 对比 + 真实示例

全程追踪一对真实记录（同一段对话的两次快照）：

```text
  req_6c92e427  1 轮  「帮我写一段关于环保主题的短视频文案，60 秒，语气活泼。」
       ╎ 是下面这条的前缀
       ▼
  req_2c233682  2 轮  「…短视频文案…」+「你是谁」
```

### [1] extract_user_prompts.py

```text
输入 (19 字段)                              输出 (2 字段)
┌────────────────────────────┐             ┌────────────────────────────┐
│ request_id                 │             │ request_id                 │
│ client_request_id          │             │ request                    │
│ org_id / project_id        │  ────────▶  │   ├ messages               │
│ api_key_id / api_key_name  │   白名单     │   ├ input                  │
│ user_id / public_model     │   筛选       │   ├ tools                  │
│ status_code / outcome      │             │   ├ tool_choice            │
│ latency_ms / *_tokens      │             │   └ response_format        │
│ cost / created_at          │             └────────────────────────────┘
│ request_content  (JSON字符串)│
│ response_content           │
└────────────────────────────┘
```

```jsonc
// 输入
{
  "request_id": "req_6c92e427d4074360a2d5451273a03665",
  "user_id": "b31eb90b-...", "public_model": "MiniCPM5-2B-0822",
  "status_code": 200, "latency_ms": 9668, "total_tokens": 1439,
  "request_content": "{\"model\":\"MiniCPM5-2B-0822\",\"messages\":[{\"role\":\"user\",\"content\":\"帮我写一段关于环保主题的短视频文案，60 秒，语气活泼。\"}],\"temperature\":0.7,\"stream\":true}",
  "response_content": "data: {\"id\":\"ea30c628...\",\"object\":\"chat.completion.chunk\",...}"
}

// 输出 —— temperature / top_p / stream 等采样参数一并丢弃
{
  "request_id": "req_6c92e427d4074360a2d5451273a03665",
  "request": {"messages": [{"role": "user", "content": "帮我写一段关于环保主题的短视频文案，60 秒，语气活泼。"}]}
}
```

> `request` 是按需出现的 dict —— 该条只有 `messages`，没有 `input`/`tools` 就不会有这些 key。

### [2] filter_multimodal.py

schema 不变，纯分流。

```text
                    content 是什么？
                          │
        ┌─────────────────┼─────────────────┐
        ▼                 ▼                 ▼
   字符串              列表              其它/缺失
        │                 │                 │
  含 data:image/…?   任一 block 的 type ∈    └──▶ unknown_or_invalid   95
        │            image/image_url/file/
        │            video/audio ?
   ┌────┴────┐        ┌────┴────┐
   否        是        否        是
   │         │         │         │
   ▼         ▼         ▼         ▼
text_only  multimodal  text_only  multimodal
 43,490      429
```

### [3] extract_user_turn_basics.py

```text
输入                        输出 (8 字段)
┌──────────────┐           ┌──────────────────────────────────────────┐
│ request_id   │           │ request_id                               │
│ request      │  ──────▶  │ system_messages       []                 │
└──────────────┘           │ user_questions        [{turn_index,       │
                           │                         content}]        │
                           │ user_turn_count       int                │
                           │ first_user_hash       str(64)            │
                           │ system_first_user_hash str(64)           │
                           │ user_sequence_hash    str(64)            │
                           │ linkage {                                │
                           │   full_message_count                     │
                           │   full_history_hash                      │
                           │   history_prefix_hashes[]                │
                           │   conversation_request_ids[]             │
                           │   message_ids[] / trace_ids[]            │
                           │   tool_call_ids[]  }                     │
                           └──────────────────────────────────────────┘
                           （request 被丢弃）
```

```jsonc
// req_6c92e427 —— 1 轮
{
  "request_id": "req_6c92e427d4074360a2d5451273a03665",
  "system_messages": [],
  "user_questions": [{"turn_index": 1, "content": "帮我写一段关于环保主题的短视频文案，60 秒，语气活泼。"}],
  "user_turn_count": 1,
  "first_user_hash":        "c9b0d548aad23feee9138056e1c5db057a4ee97bc91e867d73e4580bbc0b76d8",
  "system_first_user_hash": "78e295b1ac9245882a1d3603d58f8b5700617e11c6dc5235047902b1733db44e",
  "user_sequence_hash":     "2883c14429f418cfe27f56ea9a40080f440d9e1d9dd5b1171b4820a2501fedc3",
  "linkage": {
    "full_message_count": 1,
    "full_history_hash": "6cb3addc51050811a41aaf9dd96287a6c363a49b88b876f704072207cd543499",
    "history_prefix_hashes": ["6cb3addc51050811a41aaf9dd96287a6c363a49b88b876f704072207cd543499"],
    "conversation_request_ids": [], "message_ids": [], "trace_ids": [], "tool_call_ids": []
  }
}

// req_2c233682 —— 2 轮（父记录）
{
  "user_questions": [
    {"turn_index": 1, "content": "帮我写一段关于环保主题的短视频文案，60 秒，语气活泼。"},
    {"turn_index": 2, "content": "你是谁"}
  ],
  "user_turn_count": 2,
  "first_user_hash":    "c9b0d548aad23fee…",   // ← 与上面完全相同
  "user_sequence_hash": "353c9f2ffb5a46c1…"    // ← 不同（多了第 2 轮）
}
```

> 这就是要算 4 种哈希的原因：`first_user_hash` 相同说明是同一段对话，
> `user_sequence_hash` 不同说明推进到了不同轮次。

### [4] label_multi_turn_prefixes.py

API 日志的固有特性：**一段 5 轮对话会留下 5 条独立记录**，第 N 条的 messages 是第 N+1 条的前缀。

```text
Pass 1  建索引
  扫全量 → 取 user_turn_count ≥ 2 的记录
  → 把每条的 history_prefix_hashes[i] 注册进全局索引
     key = hash 值,  value = (request_id, 在历史中的位置 i)

Pass 2  逐条查表
  取本条 full_history_hash → 查索引
        │
   ┌────┴────┐
   未命中    命中且位置吻合
   │              │
   │         user_questions 确为前缀关系？
   │         ┌────┴────┐
   │         否        是
   │         │         │
   │         │    证据强度：自身 ≥2 轮 或 共享 conversation/message id？
   │         │         ┌────┴────┐
   │         │         强        弱
   ▼         ▼         ▼         ▼
 按轮数分类           multi_turn  ambiguous
 ┌────┴────┐          _prefix    _first_turn
 1 轮    ≥2 轮          7,196        369
 │         │          （+prefix_of）（+ambiguous_prefix_of）
 ▼         ▼
unverified explicit
_single    _multi
_turn      _turn
26,472     9,451
```

schema 变化：仅 `+snapshot_role`，以及条件性的 `+prefix_of` / `+ambiguous_prefix_of`

```jsonc
// req_6c92e427 —— 被判定为 req_2c233682 的前缀
{
  ...[3] 的 8 个字段原样不变...,
  "snapshot_role": "ambiguous_first_turn",
  "ambiguous_prefix_of": {
    "parent_request_ids": ["req_2c2336825d934931b39c05b95d7bdb38"],
    "primary_parent_request_id": "req_2c2336825d934931b39c05b95d7bdb38",
    "evidence": ["history_prefix", "user_prefix"]   // 缺 message_count_ge_2 → 弱证据
  }
}

// req_2c233682 —— 没有更长的父，是完整对话
{ ..., "snapshot_role": "explicit_multi_turn" }     // 无 prefix_of 字段
```

强证据的对照例子（`evidence` 三条齐全，父候选有 11 个）：

```jsonc
{
  "snapshot_role": "multi_turn_prefix",
  "prefix_of": {
    "parent_request_ids": ["req_231b86fd…", "req_8d40d39f…", "req_8c72435b…", … 共 11 个],
    "primary_parent_request_id": "req_231b86fd330d4348b8108f3405fd9fd7",
    "evidence": ["history_prefix", "user_prefix", "message_count_ge_2"]
  }
}
```

> 11 个 parent 意味着这段对话至少被记录了 12 次 —— 这正是 [6] 精确去重能砍掉 50–70% 的根源。

### [5] filter_snapshot_roles.py

schema 不变，按标签分流。**req_6c92e427 在这一步被淘汰**（内容已被父记录包含）。

```text
                      snapshot_role
                            │
   ┌────────────────────────┼────────────────────────┐
   ▼                        ▼                        ▼
explicit_multi_turn   unverified_single_turn   multi_turn_prefix   7,196
      9,451                 26,472             ambiguous_first_turn  369
   │                        │                  no_user                 2
   └───────────┬────────────┘                        │
               ▼                                     ▼
      candidates.jsonl  35,925              removed.jsonl  7,565
```

### [6] 精确去重

| 支线 | 脚本 | 去重 key | 语义 | 效果 |
|---|---|---|---|---|
| 单轮 | `filter_single_turn_quality.py` | `system_first_user_hash` | 相同 system + 相同首问 | 26,472 → 12,391（**-53.2%**）|
| 多轮 | ⚠ **无已提交脚本** | `user_sequence_hash` | 完全相同的 user 序列 | 9,451 → 2,827（**-70.1%**，1,038 组，最大簇 68）|

schema 变化：保留侧无变化；移除侧 `+_dedup_type`

```jsonc
// 多轮被移除的记录
{
  "request_id": "req_87c6a44d208b4e788feda27a2ea39fa9",
  "system_messages": [{"content": "..."}],
  "user_turn_count": 2,
  "user_sequence_hash": "e80454194eb09622…",   // 与保留的那条完全相同
  "snapshot_role": "explicit_multi_turn",
  "_dedup_type": "exact_duplicate"              // 🆕
}
```

> ⚠ **复现缺口**：`filter_single_turn_quality.py` 里 `SOURCE_ROLE = "unverified_single_turn"`
> 是硬编码的，`dedup_key()` 也固定取 `system_first_user_hash`。多轮那一半当时应是临时跑的。
> 要复现整条流程需补一个脚本，或把现有脚本参数化（`--source-role` + `--dedup-key-field`）。

### [7] minhash_dedup.py

```text
user_questions 按 turn_index 排序
        ▼
_flatten_content() 拍平为纯文本并拼接
        ▼
归一化：合并空白 + 转小写
        ▼
切 6 字符 n-gram
        ▼
每个 n-gram → SHA256 基础哈希
        ▼
512 个 LCG 线性函数变换，每个函数取最小值
        ▼
512 维 MinHash 签名
        ▼
两两比较 Jaccard 近似  ──  < 0.85 ──▶ 保留
        ▼ ≥ 0.85
Union-Find 并查集聚类
        ▼
每簇保留文本最长的一条  ──▶ 其余进 removed（+_dedup_type: exact | near_duplicate）
```

参数：`ngram_size=6` `num_perm=512` `threshold=0.85` `seed=42`
`remove_punctuation=false` `keep_strategy=longest` `feature=user`

| 支线 | 输入 → 输出 | 簇统计 |
|---|---|---|
| 单轮 | 12,391 → **7,983**（-35.6%）| — |
| 多轮 | 2,827 → **1,997**（-29.4%）| 189 簇，最大 65，均值 5.39；exact 1 / near 829 |

> 文件名里的 `feature_user` 就是 `--feature user` 留下的痕迹。目录里还有一组不带
> `feature_user` 的旧单轮产物，是早期跑的版本。

### [8] quality_filter.py

单双支线共用同一脚本 —— **按记录自身 `len(user_questions)` 判断走哪套阈值**，不看 `snapshot_role`。

```text
extract_turn_texts()  （_flatten_content + strip）
        ▼
   total_len == 0 ?  ──是──▶ empty_user_text  （直接返回，不再判其它）
        ▼ 否
   len(turns) > 1 ?
   ┌────┴────┐
  单轮       多轮
   │          │
   │          ├ 首轮 < 5        ──▶ first_turn_too_short
   │          ├ 总长 < 100      ──▶ too_short_multi_turn_total
   │          └ 某轮 > 30,000   ──▶ turn_too_long_multi_turn
   ├ len < 20      ──▶ too_short_single_turn
   └ len > 50,000  ──▶ too_long_single_turn
        ▼
   标记词类（任一轮命中即算）
        ├ 含 BENCHMARK RUN NONCE / PA-CORE-V1-              ──▶ benchmark_marker
        ├ 含 <system-reminder> / skill-doctor /
        │    the following skills are available             ──▶ system_leakage
        └ 整轮归一化后 == ping / say ok / 只回复：连接成功…   ──▶ connection_test_probe
        ▼
   reasons 为空？ ──是──▶ quality_kept
        ▼ 否
   quality_removed  (+_quality_filter_reasons[])
```

| 单轮（7,983 → 7,599，-4.8%）| 数量 | | 多轮（1,997 → 1,838，-8.0%）| 数量 |
|---|--:|:-:|---|--:|
| too_short_single_turn | 256 | | **system_leakage** | **82** |
| too_long_single_turn | 76 | | too_short_multi_turn_total | 59 |
| system_leakage | 49 | | first_turn_too_short | 24 |
| connection_test_probe | 5 | | turn_too_long_multi_turn | 8 |
| empty_user_text | 3 | | benchmark_marker | 2 |
| benchmark_marker | 3 | | connection_test_probe | 1 |

```jsonc
// req_2c233682 —— 我们追踪的父记录，在这里被淘汰
{
  "user_questions": [
    {"turn_index": 1, "content": "帮我写一段关于环保主题的短视频文案，60 秒，语气活泼。"},  // 28 字
    {"turn_index": 2, "content": "你是谁"}                                              //  3 字
  ],
  "_quality_filter_reasons": ["too_short_multi_turn_total"]    // 总长 31 < 100
}

// 多原因同时命中
{
  "request_id": "req_95e73d26d31f4652b4ceca1dc509ea6e",
  "_quality_filter_reasons": ["too_short_single_turn", "connection_test_probe"]
}
```

---

## 四、示例记录的完整命运轨迹

```text
req_6c92e427  （1 轮快照）              req_2c233682  （2 轮完整对话）
      │                                       │
 [1] 解析 → request.messages            [1] 同左
      │                                       │
 [2] text_only  ✓                       [2] text_only  ✓
      │                                       │
 [3] +4 类哈希, user_turn_count=1       [3] +4 类哈希, user_turn_count=2
      │                                       │
 [4] 查表命中 req_2c23…                 [4] 无更长的父
     evidence 缺 message_count_ge_2          → explicit_multi_turn
     → ambiguous_first_turn                   │
      │         ╌╌╌╌ 指向 ╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌▶│
      │                                       │
 [5] ✗ 淘汰                             [5] ✓ 进入 candidates
     （内容已被父记录包含）                    │
                                        [6] ✓ user_sequence_hash 唯一
                                              │
                                        [7] ✓ 无近似重复
                                              │
                                        [8] ✗ 淘汰（总长 31 < 100）
```

一段普通的「写文案 + 你是谁」闲聊，在原始日志里占 2 条记录，最终一条不留 ——
前者因为是冗余快照，后者因为内容太短。这就是 44,014 → 9,437 的典型缩减方式。

---

## 五、数据漏斗

```text
[1] 原始              ████████████████████████████████████████  44,014   100%
[2] 去多模态          ███████████████████████████████████████   43,490    98.8%   -1.2%
[5] 去中途快照        █████████████████████████████████         35,925    81.6%  -17.4%
[6] 精确去重          ██████████████                            15,218    34.6%  -57.6%
[7] MinHash 近似去重  █████████                                  9,980    22.7%  -34.4%
[8] 质量过滤          █████████                                  9,437    21.4%   -5.4%
```

| 阶段 | 剩余 | 本步降幅 | 累计保留 |
|---|--:|--:|--:|
| 原始 | 44,014 | — | 100% |
| [2] 去多模态 | 43,490 | -1.2% | 98.8% |
| [5] 去中途快照 | 35,925 | -17.4% | 81.6% |
| [6] 精确去重 | 15,218 | **-57.6%** | 34.6% |
| [7] MinHash | 9,980 | **-34.4%** | 22.7% |
| [8] 质量过滤 | **9,437** | -5.4% | **21.4%** |

降幅集中在 [6][7] 两步（合计砍掉 72%），说明原始 API 日志中**重复调用是绝对主导的噪声来源**
—— 同一问题发给不同模型、不同参数、失败重试，每次都留下独立记录。
相比之下 [8] 的规则过滤只清掉 5.4%，说明去重之后剩下的数据本身质量已经不错。

---

## 六、两处值得留意

1. **[6] 多轮支线没有已提交脚本** —— 复现整条流程时会断在这里。
2. **[3] 与 [4] 是强耦合的** —— [3] 计算 `linkage.history_prefix_hashes` 的唯一用途
   就是喂给 [4] 建索引。脱开 [4] 看 [3]，会不明白为什么要算链式哈希。
