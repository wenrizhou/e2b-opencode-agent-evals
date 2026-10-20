# 单条 user 文本任务流水线

入口：`scripts/single_turn_text_pipeline.py`。本地运行，不调用模型、不下载依赖。

输入是 `data/12_minicpm2b_return_data/` 下原始的 `*.user_inputs.text_only.jsonl`，
按 `messages` 中 **恰好一条 user** 提取。当前源文件历史统计为 28,897 条；
脚本按实际输入计数，不把这个数字硬编码为通过条件。原请求带助手历史、工具历史或工具定义不会因此被排除。

## 全量执行

可从任意工作目录运行以下命令，默认输入路径相对脚本位置解析：

```bash
python3 /user/liuxinhang/projects/e2b-opencode-agent-evals/scripts/single_turn_text_pipeline.py run \
  --output-dir /user/liuxinhang/projects/e2b-opencode-agent-evals/data/12_minicpm2b_return_data/single_turn_text_pipeline_v1
```

输出目录必须不存在。脚本拒绝覆盖已有目录；重跑时换一个目录名。
更换源数据时指定 `--input /absolute/path/to/text_only.jsonl`。

可先用 `--limit 50` 运行前 50 条符合条件的候选，并使用另一个输出目录。
`--limit` 按提取后的候选计数，而非源文件行数；摘要会标注 `sample_run: true`。

运行期间会报告提取和近似去重进度。`summary.json` 的 `status: complete`
表示规则流水线已完成；`running` 表示尚未完成或运行曾中断。
中断后保留中间文件，当前版本不支持断点续跑。

## 四个阶段

1. **提取**：保留 system/developer/user 原始内容、角色、顺序、消息 name 和
   `response_format`；记录请求 ID、原始行号以及工具/助手历史存在标记。
   不提取助手回复或工具返回正文，不运行旧的会话前缀过滤。
   需要完整工具定义或被移除历史时，按 `request_id` 回查输入文件。
   不会自动把 Agent system 改写成通用任务要求。
2. **精确去重**：稳定序列化上述消息与 `response_format` 后计算 SHA256。
   文本保持原样；相同键保留第一条。请求时间、ID、模型名和模型回答不参与去重。
   复用 `filter_single_turn_quality.filter_file` 的新增可选参数；其旧默认行为不变。
3. **近似去重**：相同约束组内比较 user 文本。保留大小写和标点，仅在比较时合并空白。
   复用 `minhash_dedup.MinHashCalculator`，默认 6 字符 n-gram、512 维签名、seed=42。
   用每组 8 个签名值的 LSH 分桶寻找候选，再计算真实 n-gram 集合 Jaccard，默认阈值 0.90。
   原始文本不改写。优先保留较长文本，同长度按源顺序；每条删除记录必须直接达到代表的相似度阈值。
4. **规则筛选**：空输入、无额外约束的明确连接探针、重复测试噪声可以直接丢弃。
   缺上下文/附件、外部操作、Agent 协议等疑似问题进入 `review`，而非直接删除。
   短问题、选择题、JSON 输出、代码生成和不同语言均可保留；不使用旧的 benchmark/模板一刀切过滤。

LSH 属于近似检索，可能漏掉相似对；实际 Jaccard 核对消除了签名估计带来的误判，
但文本相似度本身不等于语义等价。相似文本中的阿拉伯数字发生变化时，自动保留双方并送入复核；
这种保护不能覆盖所有日期、中文数字、否定条件或代码语义变化，需要抽查近似删除项。

默认归一化后超过 50,000 字符的文本跳过近似比较，进入复核；仍参与精确去重。
可用 `--max-near-chars` 调整。可用 `--threshold`、`--num-perm`、`--seed` 调整参数，
其中签名维度必须为 8 的正整数倍。全部参数均写入摘要。
现有 MinHash 计算器可使用已安装的 NumPy；没有 NumPy 时使用纯 Python，长文本较多时会较慢。

## 输出

| 文件 | 含义 |
|---|---|
| `candidates.jsonl` | 提取候选，含原始消息、哈希和来源标记 |
| `exact_unique.jsonl` / `exact_removed.jsonl` | 精确去重保留/删除项 |
| `near_unique.jsonl` / `near_removed.jsonl` | 近似去重保留/删除项 |
| `dedup_mapping.jsonl` | 每阶段删除项 → 代表项；精确、近似阶段可能形成两级链 |
| `near_review_pairs.jsonl` | 因数字差异而没有自动删除的相似对 |
| `near_groups.jsonl` | 近似代表分组及直接相似度，包括单元素组 |
| `near_screening_records.jsonl` | 精确去重后全部记录及近似检查标记，供后续筛选/恢复使用 |
| `final.kept.jsonl` | 通过当前规则或人工复核的记录 |
| `final.dropped.jsonl` | 筛选排除项，附理由 |
| `final.review.jsonl` | 需要语义复核的记录，附疑点 |
| `final.dedup_mapping.jsonl` | 内容筛选后仍被代表覆盖的近似重复项 |
| `summary.json` / `screening.summary.json` | 输入指纹、运行配置、分阶段数量、筛选统计 |

**`final.kept` 是规则通过集，不表示已经逐条完成语义审查。**
每条记录的 `screening.method` 区分 `rules` 与 `review_decision`。
摘要中的 `semantic_review_complete` 保持 `false`，不自动宣称全部任务均可独立回答。
缺材料、工具依赖、聊天历史封装等问题仍应结合原始记录审查。

筛选从近似分组的全部成员出发：如果代表被判为 drop/review，会保留其他通过的成员，
这些成员之间未必相似，所以不强制只剩一条。显式人工判定也优先于自动近似删除。
因此 `final.kept` 条数不保证小于 `near_unique`；以 `final.dedup_mapping.jsonl` 为最终抑制关系。

## 填写复核结果并重新筛选

审查 `final.review.jsonl`、`near_review_pairs.jsonl` 和抽样的近似删除项。
把判定写到新的 JSONL 文件，例如 `review_decisions_v1.jsonl`：

```json
{"request_id":"替换为真实请求ID","verdict":"keep","reason":"材料全部内联，可以独立完成"}
{"request_id":"另一个真实请求ID","verdict":"drop","reason":"依赖未提供的图片"}
```

`verdict` 可为 `keep`、`drop`、`review`；必须填写非空 `reason`。
ID 必须出现在 `near_screening_records.jsonl`（即精确去重后的代表集合）中。
重复 ID、未知 ID 或非法判定会报错。每份决策文件使用新版本并保留历史；
重新筛选读取该文件中的完整决策，未填写的记录仍使用规则结果。

```bash
python3 /user/liuxinhang/projects/e2b-opencode-agent-evals/scripts/single_turn_text_pipeline.py screen \
  --run-dir /user/liuxinhang/projects/e2b-opencode-agent-evals/data/12_minicpm2b_return_data/single_turn_text_pipeline_v1 \
  --decisions /user/liuxinhang/projects/e2b-opencode-agent-evals/data/12_minicpm2b_return_data/review_decisions_v1.jsonl \
  --output-dir /user/liuxinhang/projects/e2b-opencode-agent-evals/data/12_minicpm2b_return_data/single_turn_text_reviewed_v1
```

这一步不重跑提取或去重。输出到新目录，原判定与原数据保持可追溯。

## 验证与可比性

```bash
cd /user/liuxinhang/projects/e2b-opencode-agent-evals
python3 -m unittest discover -s scripts -v
```

流水线核对提取、精确去重、近似去重以及最终筛选的数量守恒。
本流程使用新的数据选择、约束分组、近似检索和内容筛选口径，需作为新的数据版本记录。
它不改变沙箱或评测 harness，但新旧任务集上的得分不能直接当作同一测试集的结果比较。
所有生成结果写在被 Git 忽略的 `data/` 下。
