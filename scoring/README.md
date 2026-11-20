# scoring/ · Agent 轨迹评测方法 v2

二元断言 + Outcome 硬门槛 + 离线回放标注。方法说明见 `docs/`。

> **v1 只做单轨迹评分**（`mode=single`，一个 item 一条 trial）：先打磨断言集与人机一致率。Pairwise 偏好对战字段保留在 schema 中但 v1 不启用，待断言集稳定后再抽样用于榜单校验。

## 快速开始

```bash
# 1) 冷启动批跑（mock vs weak-mock，8 题 × 3 trial）
cd scoring
python3 batch_run.py --models mock,weak-mock --trials 3

# 2) 归一化已有 OpenCode 轨迹（示例）
python3 normalize.py ../sandbox-image/results/single_turn_trajectory_20260813_143743.json \
  -o data/transcripts/opencode_sample.transcript.v1.json

# 3a) 从批跑结果构建单条冷启动标注包（推荐）
python3 build_pack_coldstart.py            # -> data/annotation_tasks/pack_coldstart_v1.*

# 3b) 或手动打包任意一批轨迹（每条一 item，匿名化）
python3 pack.py data/batch_runs/<run>/transcripts/*.json --out data/annotation_tasks

# 4) 离线标注 UI
python3 render.py --pack data/annotation_tasks/pack_coldstart_v1.annotation_task.public.jsonl --port 8765

# 5) 规则 baseline / LLM judge
python3 judge.py --pack data/annotation_tasks/pack_coldstart_v1.annotation_task.jsonl --out data/results/machine_rule_baseline.jsonl
python3 judge.py --pack data/annotation_tasks/pack_coldstart_v1.annotation_task.jsonl --llm --out data/results/machine_llm_judge.jsonl

# 6) 一致率分析
python3 analyze.py --human ... --human-b ... --machine ... -o data/results/report.json
```

## 文本多轮题库（逐条 rubric）

`fixtures/题库扩充-文本agent多轮体感评测202608.xlsx` 是纯文本多轮题库：无工具、无交付物。这条链路**每条数据一套 rubric**，不共用全局断言集。

```bash
# 1) 导入题库（--only-complete 只取 4 轮齐全的题）
python3 taskbank_import.py --only-complete        # -> data/taskbank/

# 2) 真跑多轮对话（只把区块 A 的用户问题喂给模型）
python3 run_multiturn.py --workers 4 --out data/text_runs/run_v1

# 3) 逐条 rubric 起草（LLM 起草 + 自动 lint，产出人工审校用 markdown）
python3 rubric_gen.py --workers 4 --out data/rubrics
python3 rubric_gen.py --repair                    # 只补跑失败的轮次
#    人工审校：data/rubrics/review/*.md，确认后把 review_status 改成 approved

# 4) 打包 + 标注
python3 pack_text.py                              # -> pack_text_v1.*
python3 render.py --pack data/annotation_tasks/pack_text_v1.annotation_task.public.jsonl --port 8765

# 5) 机评（与人评共用同一份验收点）
python3 judge.py --pack data/annotation_tasks/pack_text_v1.annotation_task.jsonl --llm --out data/results/text_llm_judge.jsonl
```

冷启动现状：12 题 × 4 轮 × 1 trial，243 个验收点，其中 34 条被自动标记需人工确认。

## 模块

| 文件 | 作用 |
|---|---|
| `assertions_v0.json` | 断言目录（工具型题目，人机同表） |
| `taskbank_import.py` | xlsx 题库 → `taskbank.v1`，区块 A/B 分离 |
| `run_multiturn.py` | 文本多轮真跑 → `transcript.v1` |
| `rubric_gen.py` | 逐条 rubric 起草 + lint + 审校 markdown |
| `pack_text.py` | 文本模态标注包（`grading_mode=per_item_rubric`） |
| `normalize.py` | demo trace / OpenCode → `transcript.v1` |
| `graders.py` | Outcome 门禁 + 程序断言 |
| `pack.py` | 标注包 / 模拟器包隔离 + 匿名化（`pack_single` 为 v1 主路径） |
| `build_pack_coldstart.py` | 从批跑结果构建单条冷启动标注包 `pack_coldstart_v1` |
| `batch_run.py` | demo harness 批跑 |
| `render.py` + `web/` | 离线标注页 |
| `judge.py` | 规则 baseline / LLM judge |
| `analyze.py` | unknown / 人人 / 人机 一致率 |
