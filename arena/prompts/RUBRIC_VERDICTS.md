# 逐轮 Rubric 机评 Prompt

新版模板为 `judge_traj_pair_v2_rubric_verdicts.md`，用于分别输出 A、B 在
每轮每条 rubric 上的“是 / 否 / 无法判断”及证据，再综合比较关键差异，
直接给出整场四分类，并在 `reason` 中引用对应轮次和 rubric 编号说明理由。
`result` 保留现有取值：`A比B好`、`B比A好`、`A和B都好`、`A和B都不好`。

## 输入与输出

- 仍使用既有六个占位符，`criteria` 在前后各出现一次。
- 当前 `render_criteria()` 提供轮次和 `checkpoints[].question`；本模板用
  `turn_index + rubric_index` 定位条目，不依赖当前未提供的 checkpoint ID。
- 输出仅使用 `turn_index + rubric_index` 定位 rubric，不重复输出原始 `question`，
  以控制逐条结果的长度。
- `yes_when / no_when / unknown_when / critical` 等字段目前不会自动传入。
  模板允许使用这些说明，但仅替换模板不会让渲染器提供它们。
- `rubric_judgments` 覆盖每轮每条 rubric，双方各有 `judgment` 和 `evidence`，
  不包含重复的 `question` 字段。
- `result / reason` 直接根据逐条判断和证据给出结论及对比理由，
  不单独输出任务完成状态或其他中间结论。
- `evidence_sufficient`、`confidence` 标明最终结论的证据边界。
  证据不足时的四分类值只是待复核记录，不代表已证实双方都不好。

与旧版相比，文本交付不再一律要求生成文件；仅在用户要求或 rubric 要求时
检查文件交付。文件清单不能证明正文质量。后轮修复不追认前轮已完成，
整体评价可以有依据地考虑修复结果；未知条目不按失败计数。

## 使用边界

新版属于新的实验条件，必须使用独立输出目录，不能混入旧 prompt 的判分池。
运行时保留当前主流程配置、旧模板、冻结重评包和历史结果。

独立入口 `rejudge_pairs.py --rubric-prompt-template` 已支持本模板：先核对冻结包
和旧 prompt 校验和，再用新模板渲染相同输入，校验逐条输出的覆盖范围、顺序、
字段和枚举，并结构化保存判断、证据及四分类。新模板和完整输入归档到新输出
目录，不覆盖冻结包，详见 `arena/REJUDGE_PAIRS.md`。

`evidence_sufficient=false` 的记录单独标为 `review_required=true`，并列入
`coverage.json` 的 `review_required_uids`，不能视为已确认的“双方都不好”。
结构校验不能验证证据真实性或自然语言引用的语义准确性，仍需内容复核。
`run_arena.py` 未接入逐条校验；仅在该入口替换模板不等于支持本输出结构。
